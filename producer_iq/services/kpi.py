"""Event-level sales KPIs (dials -> pickups -> appointments / immediate presentations ->
presentations -> closes -> applications -> issued -> paid).

Two reporting bases, never mixed inside one ratio:
  * activity-period counts: events whose own timestamp falls in the period;
  * linked conversion ratios: a population of events in the period and whether *those same events*
    led to the next stage (at any time). E.g. pickup conversion = pickups in the period that produced
    an appointment or an immediate presentation ÷ pickups in the period.
Aggregate daily entries (activity not logged as events) are added to activity counts only; they carry
no attribution and are never used in linked ratios.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy.orm import selectinload

from ..models import (Application, Appointment, Close, ContactAttempt, DailyActivity, Lead, Policy, Presentation,
                      SessionSegment, WorkSession)
from ..money import D, ZERO, q2
from . import dialing as DL
from . import ledger as L
from .funnel import wilson


# ---------------------------------------------------------------- data loading
@dataclass
class Data:
    attempts: list
    appts: list
    presentations: list
    closes: list
    apps: list
    segments: list
    aggregates: list
    tz: object
    windows: list
    now: datetime
    appt_by_origin: dict = field(default_factory=dict)
    pres_by_attempt: dict = field(default_factory=dict)
    pres_by_appt: dict = field(default_factory=dict)
    closes_by_pres: dict = field(default_factory=dict)
    apps_by_close: dict = field(default_factory=dict)


def load(user_id, tz, windows, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    attempts = (ContactAttempt.query.filter_by(user_id=user_id)
                .options(selectinload(ContactAttempt.lead).selectinload(Lead.sales_method)).all())
    appts = Appointment.query.filter_by(user_id=user_id).options(selectinload(Appointment.lead)).all()
    pres = Presentation.query.filter_by(user_id=user_id).options(selectinload(Presentation.lead)).all()
    closes = Close.query.filter_by(user_id=user_id).options(selectinload(Close.lead)).all()
    apps = (Application.query.filter_by(user_id=user_id)
            .options(selectinload(Application.policy).selectinload(Policy.payments),
                     selectinload(Application.policy).selectinload(Policy.history),
                     selectinload(Application.policy).selectinload(Policy.commissions),
                     selectinload(Application.policy).selectinload(Policy.chargebacks),
                     selectinload(Application.lead)).all())
    segs = (SessionSegment.query.join(WorkSession).filter(WorkSession.user_id == user_id).all())
    aggs = DailyActivity.query.filter_by(user_id=user_id).all()
    d = Data(attempts, appts, pres, closes, apps, segs, aggs, tz, windows, now)
    for a in appts:
        if a.origin_attempt_id:
            d.appt_by_origin.setdefault(a.origin_attempt_id, []).append(a)
    for p in pres:
        if p.attempt_id:
            d.pres_by_attempt.setdefault(p.attempt_id, []).append(p)
        if p.appointment_id:
            d.pres_by_appt.setdefault(p.appointment_id, []).append(p)
    for c in closes:
        if c.presentation_id:
            d.closes_by_pres.setdefault(c.presentation_id, []).append(c)
    for a in apps:
        if a.close_id:
            d.apps_by_close.setdefault(a.close_id, []).append(a)
    d.attempt_by_id = {a.id: a for a in attempts}
    d.appt_by_id = {a.id: a for a in appts}
    d.pres_by_id = {p.id: p for p in pres}
    d.close_by_id = {c.id: c for c in closes}
    return d


# ---------------------------------------------------------------- attribution chain
def origin_attempt(d, obj):
    """The dial that ultimately produced an appointment / presentation / close / application."""
    if isinstance(obj, ContactAttempt):
        return obj
    if isinstance(obj, Appointment):
        return d.attempt_by_id.get(obj.origin_attempt_id)
    if isinstance(obj, Presentation):
        if obj.attempt_id:
            return d.attempt_by_id.get(obj.attempt_id)
        if obj.appointment_id and obj.appointment_id in d.appt_by_id:
            return origin_attempt(d, d.appt_by_id[obj.appointment_id])
        return None
    if isinstance(obj, Close):
        p = d.pres_by_id.get(obj.presentation_id)
        return origin_attempt(d, p) if p else None
    if isinstance(obj, Application):
        c = d.close_by_id.get(obj.close_id)
        return origin_attempt(d, c) if c else None
    return None


@dataclass
class Filters:
    start: date | None = None
    end: date | None = None
    session_id: int | None = None
    channel_id: int | None = None
    vendor_id: int | None = None
    batch_id: int | None = None
    campaign_id: int | None = None
    window: str | None = None
    hour: int | None = None
    dow: int | None = None
    sales_method_id: int | None = None

    @property
    def attributed(self):
        return any(v is not None for v in (self.session_id, self.channel_id, self.vendor_id, self.batch_id,
                                           self.campaign_id, self.window, self.hour, self.dow, self.sales_method_id))

    @property
    def timeslot(self):
        return any(v is not None for v in (self.window, self.hour, self.dow, self.session_id))


def _local_date(d, dt):
    return dt.replace(tzinfo=timezone.utc).astimezone(d.tz).date()


def _in_range(day, f):
    return (f.start is None or day >= f.start) and (f.end is None or day <= f.end)


def _match(d, obj, f, lead):
    """Attribution filter: uses the originating dial's snapshot when there is one, else the lead."""
    if not f.attributed:
        return True
    a = origin_attempt(d, obj)
    if f.timeslot:
        if a is None:
            return False
        if f.session_id is not None and a.session_id != f.session_id:
            return False
        if f.window is not None and a.window != f.window:
            return False
        if f.hour is not None and a.local_hour != f.hour:
            return False
        if f.dow is not None and a.local_dow != f.dow:
            return False
    src = a if a is not None else lead
    if src is None:
        return False
    for attr, want in (("channel_id", f.channel_id), ("vendor_id", f.vendor_id), ("batch_id", f.batch_id),
                       ("campaign_id", f.campaign_id)):
        if want is not None and getattr(src, attr, None) != want:
            return False
    if f.sales_method_id is not None and (lead is None or lead.sales_method_id != f.sales_method_id):
        return False
    return True


def ratio(k, n):
    return {"k": k, "n": n, "rate": (Decimal(k) * 100 / n) if n else None, "ci": wilson(k, n)}


def _avg(total, n):
    return q2(D(total) / n) if n else None


def _per(x, hours):
    """Per-hour rate; None until at least 6 minutes are timed (tiny denominators mislead)."""
    return (D(x) / hours) if hours and hours >= D("0.1") else None


# ---------------------------------------------------------------- hours
def hours(d, f):
    """Dialing / presentation / admin / break hours from session segments (window-aware)."""
    out = defaultdict(float)
    for s in d.segments:
        if f.session_id is not None and s.session_id != f.session_id:
            continue
        for attr, want in (("channel_id", f.channel_id), ("vendor_id", f.vendor_id), ("batch_id", f.batch_id),
                           ("campaign_id", f.campaign_id)):
            if want is not None and getattr(s, attr) != want:
                break
        else:
            end = s.end or d.now
            if f.start or f.end:
                lo = datetime.combine(f.start, time(0), tzinfo=d.tz).astimezone(timezone.utc).replace(tzinfo=None) if f.start else s.start
                hi = datetime.combine(f.end + timedelta(days=1), time(0), tzinfo=d.tz).astimezone(timezone.utc).replace(tzinfo=None) if f.end else end
                st, en = max(s.start, lo), min(end, hi)
            else:
                st, en = s.start, end
            if en <= st:
                continue
            if f.window is not None or f.hour is not None or f.dow is not None:
                if f.window is not None:
                    secs = DL.split_by_window(st, en, d.tz, d.windows).get(f.window, 0)
                else:
                    cells = DL.split_by_hour(st, en, d.tz)
                    secs = sum(v for (dw, hr), v in cells.items()
                               if (f.hour is None or hr == f.hour) and (f.dow is None or dw == f.dow))
            else:
                secs = (en - st).total_seconds()
            out[s.activity] += secs
    return {k: Decimal(str(round(v / 3600, 4))) for k, v in out.items()}


# ---------------------------------------------------------------- the KPI set
def compute(d, f: Filters):
    dials = [a for a in d.attempts if a.is_dial and a.outcome != "voided" and _in_range(_local_date(d, a.at), f)
             and _match(d, a, f, a.lead)]
    picks = [a for a in dials if a.pickup]
    reached = [a for a in picks if a.reached_prospect]
    appts = [a for a in d.appts if _in_range(_local_date(d, a.booked_at), f) and _match(d, a, f, a.lead)]
    appts_sched = [a for a in d.appts if _in_range(_local_date(d, a.scheduled_at), f) and _match(d, a, f, a.lead)]
    pres = [p for p in d.presentations if _in_range(_local_date(d, p.at), f) and _match(d, p, f, p.lead)]
    closes = [c for c in d.closes if _in_range(c.close_date, f) and _match(d, c, f, c.lead)]
    written = [a for a in d.apps if a.written_date and _in_range(a.written_date, f) and _match(d, a, f, a.lead)]
    submitted = [a for a in d.apps if a.submitted_date and _in_range(a.submitted_date, f) and _match(d, a, f, a.lead)]

    agg = {}
    if not f.attributed:
        aggs = [x for x in d.aggregates if _in_range(x.date, f)]
        agg = {k: sum(getattr(x, k) for x in aggs) for k in ("calls", "contacts", "appts_booked", "appts_completed",
                                                             "presentations", "closes", "apps_submitted")}
        agg["hours"] = sum((D(x.hours_worked) for x in aggs), ZERO)
        agg["days"] = len(aggs)
    a_ = lambda k: agg.get(k, 0)

    # linked conversions -------------------------------------------------------
    pick_appt = [p for p in picks if p.id in d.appt_by_origin]
    pick_pres = [p for p in picks if p.id in d.pres_by_attempt]
    pick_one_call = [p for p in picks if any(x.kind == "one_call" for x in d.pres_by_attempt.get(p.id, []))]
    pick_opportunity = [p for p in picks if p.id in d.appt_by_origin or p.id in d.pres_by_attempt]
    pres_closed = [p for p in pres if p.id in d.closes_by_pres]
    one_call = [p for p in pres if p.kind == "one_call"]
    one_call_closed = [p for p in one_call if p.id in d.closes_by_pres]
    one_call_to_appt = [p for p in one_call if p.outcome == "appointment" or
                        (p.attempt_id and p.attempt_id in d.appt_by_origin)]
    one_call_follow = [p for p in one_call if p.outcome == "followup"]
    eligible_appts = [a for a in appts if a.scheduled_at <= d.now]

    def appt_closed(a):
        return any(px.id in d.closes_by_pres for px in d.pres_by_appt.get(a.id, []))
    appts_closed = [a for a in eligible_appts if appt_closed(a)]
    sched_done = [a for a in appts_sched if a.status == "completed"]
    sched_resolved = [a for a in appts_sched if a.status in ("completed", "no_show", "cancelled")]
    closes_with_app = [c for c in closes if c.id in d.apps_by_close]

    # applications & AP ---------------------------------------------------------
    def pol(a):
        return a.policy
    sub_ap = sum((D(a.annual_premium) for a in submitted), ZERO)
    wr_ap = sum((D(a.annual_premium) for a in written), ZERO)
    exp_ap = sum((D(c.expected_ap or 0) for c in closes), ZERO)
    approved = [a for a in submitted if pol(a) and (pol(a).approval_date or pol(a).issue_date)
                and pol(a).status not in ("declined", "withdrawn")]
    decided = [a for a in submitted if pol(a) and pol(a).status not in ("pending",)]
    issued = [a for a in submitted if pol(a) and pol(a).issue_date and pol(a).status not in ("declined", "withdrawn", "pending", "approved")]
    paid = [a for a in issued if pol(a).first_payment_date]
    active = [a for a in issued if pol(a).status in ("active", "reinstated", "overdue", "pending_lapse", "issued_unpaid")]
    lapsed = [a for a in issued if pol(a).status == "lapsed"]
    cancelled = [a for a in issued if pol(a).status == "cancelled"]
    ap = lambda xs: sum((D(a.annual_premium) for a in xs), ZERO)
    close_apps = [x for c in closes for x in d.apps_by_close.get(c.id, []) if x.submitted_date]

    h = hours(d, f)
    dial_h = h.get("dialing", ZERO)
    work_h = sum((v for k, v in h.items() if k != "break"), ZERO) + agg.get("hours", ZERO)

    n_dials = len(dials) + a_("calls")
    n_picks = len(picks) + a_("contacts")
    n_appts = len(appts) + a_("appts_booked")
    n_pres = len(pres) + a_("presentations")
    n_closes = len(closes) + a_("closes")
    n_sub = len(submitted) + a_("apps_submitted")
    uniq_dialed = len({a.lead_id for a in dials if a.lead_id})
    uniq_reached = len({a.lead_id for a in reached if a.lead_id})

    k = {
        "dials": n_dials, "event_dials": len(dials), "unique_dialed": uniq_dialed,
        "pickups": n_picks, "event_pickups": len(picks), "unique_reached": uniq_reached,
        "wrong_party": len(picks) - len(reached),
        "appointments": n_appts, "rescheduled": sum(a.reschedule_count or 0 for a in appts),
        "cancelled_appts": sum(1 for a in appts_sched if a.status == "cancelled"),
        "no_shows": sum(1 for a in appts_sched if a.status == "no_show"),
        "completed_appts": len(sched_done) + a_("appts_completed"),
        "presentations": n_pres, "immediate_presentations": sum(1 for p in pres if p.kind in ("one_call", "immediate")),
        "one_call_attempts": len(one_call), "one_call_closes": len(one_call_closed),
        "one_call_unsuccessful": len(one_call) - len(one_call_closed), "one_call_to_appt": len(one_call_to_appt),
        "one_call_to_followup": len(one_call_follow),
        "closes": n_closes, "applications_written": len(written), "applications": n_sub,
        "issued": len(issued), "paid": len(paid),
        "expected_ap": q2(exp_ap), "written_ap": q2(wr_ap), "submitted_ap": q2(sub_ap), "approved_ap": q2(ap(approved)),
        "issued_ap": q2(ap(issued)), "paid_ap": q2(ap(paid)), "active_ap": q2(ap(active)), "lapsed_ap": q2(ap(lapsed)),
        "cancelled_ap": q2(ap(cancelled)),
        "dial_hours": dial_h, "work_hours": work_h, "presentation_hours": h.get("presentation", ZERO),
        "admin_hours": h.get("admin", ZERO), "break_hours": h.get("break", ZERO),
        "aggregate_days": agg.get("days", 0),
        # ratios -----------------------------------------------------------------
        "pickup_ratio": ratio(n_picks, n_dials),
        "unique_contact_rate": ratio(uniq_reached, uniq_dialed),
        "pickup_conversion": ratio(len(pick_opportunity), len(picks)),
        "appt_booking_ratio": ratio(len(pick_appt), len(picks)),
        "immediate_presentation_ratio": ratio(len(pick_pres), len(picks)),
        "one_call_ratio": ratio(len(pick_one_call), len(picks)),
        "closing_ratio": ratio(len(pres_closed), len(pres)),
        "appt_to_close": ratio(len(appts_closed), len(eligible_appts)),
        "one_call_closing": ratio(len(one_call_closed), len(one_call)),
        "show_rate": ratio(len(sched_done), len(sched_resolved)),
        "close_to_app": ratio(len(closes_with_app), len(closes)),
        "approval_rate": ratio(len(approved), len(decided)),
        "placement_rate": ratio(len(paid), len(submitted)),
        "issued_to_paid": ratio(len(paid), len(issued)),
        "dials_to_appt": ratio(len(appts), len(dials)),
        "dials_to_presentation": ratio(len(pres), len(dials)),
        "dials_to_close": ratio(len(closes), len(dials)),
        "dials_to_app": ratio(len(submitted), len(dials)),
        "pickup_to_close": ratio(len(closes), len(picks)),
        "pickup_to_app": ratio(len(submitted), len(picks)),
        # averages ---------------------------------------------------------------
        "avg_written_ap": _avg(wr_ap, len(written)), "avg_submitted_ap": _avg(sub_ap, len(submitted)),
        "avg_issued_ap": _avg(ap(issued), len(issued)), "avg_paid_ap": _avg(ap(paid), len(paid)),
        "ap_per_close": _avg(ap(close_apps), len(closes)),
        "apps_per_close": (Decimal(len(close_apps)) / len(closes)) if closes else None,
        "ap_per_dial": _avg(sub_ap, len(dials)), "ap_per_pickup": _avg(sub_ap, len(picks)),
        "ap_per_presentation": _avg(sub_ap, len(pres)),
        # per hour ---------------------------------------------------------------
        "dials_per_hour": _per(len(dials), dial_h), "pickups_per_hour": _per(len(picks), dial_h),
        "appts_per_hour": _per(len(appts), dial_h), "presentations_per_hour": _per(len(pres), dial_h),
        "closes_per_hour": _per(len(closes), dial_h), "apps_per_hour": _per(len(submitted), dial_h),
        "ap_per_dial_hour": q2(_per(sub_ap, dial_h)) if _per(sub_ap, dial_h) is not None else None,
        "ap_per_work_hour": q2(_per(sub_ap, work_h)) if _per(sub_ap, work_h) is not None else None,
    }
    k["_records"] = {"dials": dials, "pickups": picks, "opportunities": pick_opportunity, "appointments": appts,
                     "presentations": pres, "closes": closes, "applications": submitted, "issued": issued, "paid": paid}
    return k


def window_hours(d, f):
    """Dialing hours in each window and prime-hour utilisation."""
    out = defaultdict(float)
    for s in d.segments:
        if s.activity != "dialing":
            continue
        end = s.end or d.now
        if f.start and _local_date(d, end) < f.start:
            continue
        if f.end and _local_date(d, s.start) > f.end:
            continue
        if f.channel_id is not None and s.channel_id != f.channel_id:
            continue
        for kk, v in DL.split_by_window(s.start, end, d.tz, d.windows).items():
            out[kk] += v
    return {kk: Decimal(str(round(v / 3600, 3))) for kk, v in out.items()}


# ---------------------------------------------------------------- catalogue & benchmarks
# key, label, fmt, higher_better, formula/tooltip, sample key (denominator count)
KPIS = [
    ("dials", "Total dials", "int", True, "Every outbound call attempt, repeated calls included.", None),
    ("pickups", "Total pickups", "int", True, "Live person answered (any outcome). Voicemail/no answer/busy/disconnected/automated excluded.", None),
    ("pickup_ratio", "Pickup ratio", "ratio", True, "Live pickup events ÷ total outbound dials × 100. Repeated calls stay in the denominator.", "dials"),
    ("unique_contact_rate", "Unique prospect contact rate", "ratio", True, "Unique intended prospects reached ÷ unique prospects dialed × 100.", "unique_dialed"),
    ("pickup_conversion", "Pickup → appt/presentation", "ratio", True, "Pickups that produced an appointment or an immediate presentation (each pickup counted once) ÷ pickups × 100.", "pickups"),
    ("appt_booking_ratio", "Appointment booking ratio", "ratio", True, "Pickups resulting in an appointment ÷ pickups × 100.", "pickups"),
    ("immediate_presentation_ratio", "Immediate presentation ratio", "ratio", True, "Pickups resulting in a presentation on the same call ÷ pickups × 100.", "pickups"),
    ("one_call_ratio", "One-call close attempt ratio", "ratio", True, "Pickups resulting in a one-call close attempt ÷ pickups × 100.", "pickups"),
    ("show_rate", "Appointment show rate", "ratio", True, "Completed ÷ (completed + no-show + cancelled) appointments scheduled in the period.", None),
    ("closing_ratio", "Closing ratio", "ratio", True, "Completed presentations resulting in a close ÷ completed presentations × 100. Booked-but-not-held appointments excluded.", "presentations"),
    ("appt_to_close", "Booked appointment → close", "ratio", True, "Booked appointments (already due) that ultimately produced a close ÷ eligible booked appointments × 100.", None),
    ("one_call_closing", "One-call closing ratio", "ratio", True, "Successful one-call closes ÷ one-call close attempts × 100.", "one_call_attempts"),
    ("close_to_app", "Close → application", "ratio", True, "Closes with at least one completed application ÷ closes × 100.", "closes"),
    ("approval_rate", "Application approval rate", "ratio", True, "Submitted applications approved or issued ÷ submitted applications with a decision.", None),
    ("placement_rate", "Placement rate", "ratio", True, "Submitted applications issued and paid ÷ submitted applications.", "applications"),
    ("issued_to_paid", "Issued → paid", "ratio", True, "Issued policies with first premium collected ÷ issued policies.", "issued"),
    ("avg_submitted_ap", "Average submitted AP", "money", True, "Submitted annualized premium ÷ submitted applications.", "applications"),
    ("avg_written_ap", "Average written AP", "money", True, "Written AP ÷ applications written.", "applications_written"),
    ("avg_issued_ap", "Average issued AP", "money", True, "Issued AP ÷ issued policies.", "issued"),
    ("avg_paid_ap", "Average paid AP", "money", True, "Paid AP ÷ paid policies.", "paid"),
    ("ap_per_close", "AP per close", "money", True, "Submitted AP on applications from the period’s closes ÷ closes (a close may yield several applications).", "closes"),
    ("dials_to_appt", "Dials → appointment", "ratio", True, "Appointments booked ÷ dials (activity period).", "dials"),
    ("dials_to_presentation", "Dials → presentation", "ratio", True, "Presentations ÷ dials (activity period).", "dials"),
    ("dials_to_close", "Dials → close", "ratio", True, "Closes ÷ dials (activity period).", "dials"),
    ("dials_to_app", "Dials → application", "ratio", True, "Submitted applications ÷ dials (activity period).", "dials"),
    ("pickup_to_close", "Pickup → close", "ratio", True, "Closes ÷ pickups (activity period).", "pickups"),
    ("pickup_to_app", "Pickup → application", "ratio", True, "Submitted applications ÷ pickups (activity period).", "pickups"),
    ("ap_per_dial", "AP per dial", "money2", True, "Submitted AP ÷ dials.", "dials"),
    ("ap_per_pickup", "AP per pickup", "money2", True, "Submitted AP ÷ pickups.", "pickups"),
    ("ap_per_presentation", "AP per presentation", "money", True, "Submitted AP ÷ presentations.", "presentations"),
    ("dials_per_hour", "Dials per dialing hour", "num1", True, "Dials ÷ dialing hours (timed sessions).", None),
    ("pickups_per_hour", "Pickups per dialing hour", "num2", True, "Pickups ÷ dialing hours.", None),
    ("appts_per_hour", "Appointments per dialing hour", "num2", True, "Appointments booked ÷ dialing hours.", None),
    ("presentations_per_hour", "Presentations per dialing hour", "num2", True, "Presentations ÷ dialing hours.", None),
    ("closes_per_hour", "Closes per dialing hour", "num2", True, "Closes ÷ dialing hours.", None),
    ("apps_per_hour", "Applications per dialing hour", "num2", True, "Submitted applications ÷ dialing hours.", None),
    ("ap_per_dial_hour", "AP per dialing hour", "money", True, "Submitted AP ÷ dialing hours.", None),
    ("ap_per_work_hour", "AP per working hour", "money", True, "Submitted AP ÷ all working hours (sessions excl. breaks + aggregate hours).", None),
]
KPI_INDEX = {k[0]: k for k in KPIS}
MIN_SAMPLE = 20

DEFAULT_BENCHMARKS = [
    # kpi, scope, channel name (None = general), min, low, high, stretch, notes
    ("closing_ratio", "general", None, 30, 30, 45, 50, "General closing benchmark supplied by the producer."),
    ("avg_submitted_ap", "general", None, 1000, 1200, None, 1500, "General average submitted AP benchmark supplied by the producer."),
    ("pickup_ratio", "channel", "Second-chance mortgage protection mailer", 10, 10, 15, 18,
     "Second-chance mortgage pickup benchmark (producer-supplied). Not applied to other lead types."),
    ("pickup_conversion", "channel", "Second-chance mortgage protection mailer", 12, 12, 18, 22,
     "Second-chance mortgage combined appointment/presentation conversion (producer-supplied)."),
]


def value_of(k, key):
    v = k.get(key)
    if isinstance(v, dict):
        return v.get("rate")
    return v


def sample_of(k, key):
    v = k.get(key)
    if isinstance(v, dict):
        return v.get("n")
    sk = KPI_INDEX.get(key, (None,) * 6)[5]
    return k.get(sk) if sk else None


def resolve_benchmark(benchmarks, kpi, channel_id=None, vendor_id=None, method_id=None):
    """Most specific benchmark wins: lead type, then vendor, then acquisition method, then general."""
    by = {(b.kpi, b.scope, b.scope_id): b for b in benchmarks}
    for scope, sid in (("channel", channel_id), ("vendor", vendor_id), ("method", method_id)):
        if sid is not None and (kpi, scope, sid) in by:
            return by[(kpi, scope, sid)]
    return by.get((kpi, "general", 0))


def status(value, bench, sample, higher_better=True, min_sample=MIN_SAMPLE):
    """(key, label): below / approaching / within / above / insufficient / none."""
    if value is None or (sample is not None and sample < min_sample):
        return ("insufficient", "Insufficient data")
    if bench is None or (bench.target_low is None and bench.min_value is None):
        return ("none", "No benchmark")
    v = D(value)
    lo = D(bench.target_low) if bench.target_low is not None else None
    hi = D(bench.target_high) if bench.target_high is not None else None
    mn = D(bench.min_value) if bench.min_value is not None else (lo * D("0.9") if lo is not None else None)
    if hi is not None and v > hi:
        return ("above", "Above benchmark")
    if lo is not None and v >= lo:
        if hi is None and v > lo:
            return ("above", "Above benchmark")
        return ("within", "Within benchmark")
    if mn is not None and v >= mn and (lo is None or v < lo):
        return ("approaching", "Approaching benchmark")
    return ("below", "Below benchmark")


def bench_text(b, fmt):
    if b is None:
        return "—"
    f = (lambda x: f"${float(x):,.0f}") if fmt.startswith("money") else (lambda x: f"{float(x):g}%")
    if b.target_low is not None and b.target_high is not None:
        return f"{f(b.target_low)}–{f(b.target_high)}"
    if b.target_low is not None:
        return f"{f(b.target_low)}+"
    return "—"


# ---------------------------------------------------------------- diagnostics
def diagnose(k, statuses):
    """Rule-based bottleneck hints. Always phrased as possibilities, never conclusions."""
    st = lambda key: statuses.get(key, ("none",))[0]
    good = {"within", "above"}
    out = []
    if st("pickup_ratio") == "below" and st("closing_ratio") in good:
        out.append(("Lead contactability", "Pickup ratio is below benchmark while closing is healthy.",
                    "Investigate lead freshness, dialing windows, vendor quality and contact strategy (within calling rules)."))
    if st("pickup_ratio") in good and st("pickup_conversion") in ("below", "approaching"):
        out.append(("Opening conversation / appointment setting", "People answer, but few pickups turn into appointments or presentations.",
                    "Review opening scripts, qualification and initial objection handling."))
    sr = value_of(k, "show_rate")
    if st("appt_booking_ratio") in good | {"none"} and sr is not None and sr < 60 and (sample_of(k, "show_rate") or 0) >= 10:
        out.append(("Appointment retention", f"Show rate is {float(sr):.0f}%.",
                    "Look at appointment timing, confirmation steps and prospect commitment at booking."))
    if (k.get("presentations") or 0) >= MIN_SAMPLE and st("closing_ratio") in ("below", "approaching"):
        out.append(("Presentation / closing process", "Presentation volume is solid but the closing ratio trails the benchmark.",
                    "Revisit needs analysis, product positioning, objection handling and affordability."))
    if st("closing_ratio") in good and st("avg_submitted_ap") in ("below", "approaching"):
        out.append(("Average premium", "Closing is strong but average AP is under benchmark.",
                    "Review product mix and whether coverage fits client needs. Never raise premiums just to lift production metrics."))
    pr = value_of(k, "placement_rate")
    if (k.get("applications") or 0) >= 10 and pr is not None and pr < 70:
        out.append(("Application quality / placement", f"Only {float(pr):.0f}% of submitted applications are issued and paid.",
                    "Check application accuracy, underwriting fit, first-payment collection and client affordability."))
    return out
