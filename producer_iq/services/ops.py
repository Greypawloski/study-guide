"""Domain operations with side effects (history, tasks, activity counts, audit).
Views call these so business rules live in one place."""
import json
from datetime import date, datetime, timedelta

from ..extensions import db
from ..models import (STAGE_ORDER, Application, Appointment, Client, Close, CommissionSchedule, ContactAttempt,
                      DailyActivity, Lead, LeadStageHistory, Lookup, Policy, PolicyStatusHistory, Presentation,
                      PremiumPayment, Task, UserSettings, utcnow)
from ..money import D, ZERO
from . import audit
from . import finance as F
from . import tasks as T
from .csvio import norm_email, norm_phone
from .funnel import RANK

DEFAULT_LOOKUPS = {
    "lead_category": ["Final expense", "Mortgage protection", "Term life", "Whole life", "Indexed universal life",
                      "Universal life", "Veterans", "General life insurance", "Referrals", "Other"],
    "acq_method": ["Direct mail", "Handwritten response card", "Facebook advertisement", "Google advertisement",
                   "Internet form", "Live transfer", "Inbound phone call", "Aged digital lead",
                   "Aged direct-mail lead", "Community event", "Educational seminar", "Organic referral",
                   "Agency-provided lead", "Self-generated lead", "Other"],
    "lead_channel": ["First-response mortgage protection mailer", "Second-chance mortgage protection mailer",
                     "Third or subsequent mortgage protection mailer", "Aged mortgage protection mailer",
                     "Recycled mortgage protection lead", "Digital mortgage protection lead",
                     "Traditional analog final expense lead", "Digital final expense lead",
                     "Aged final expense lead", "Agency-provided lead", "Organic referral", "Self-generated lead",
                     "Other"],
    "sales_method": ["In-person (kitchen table)", "Telesales", "Video call", "Hybrid"],
    "product_category": ["Final expense", "Mortgage protection", "Term life", "Whole life",
                         "Indexed universal life", "Universal life", "Other"],
    "lost_reason": ["Price / budget", "Already covered", "Spouse/family decision", "Could not reach",
                    "Chose another agent", "Not a fit", "Other"],
    "decline_reason": ["Health underwriting", "Prescription history", "Build (height/weight)",
                       "MIB / prior application", "Incomplete application", "Other"],
    "cancel_reason": ["Could not afford", "Replaced by another policy", "Bank draft failed",
                      "Buyer's remorse / free look", "Family objection", "Unknown", "Other"],
    "appt_cancel_reason": ["Client cancelled", "No-show", "Rescheduled", "Illness", "Agent conflict", "Other"],
    "expense_category": ["Lead purchases", "Direct-mail campaigns", "Advertising", "CRM subscriptions",
                         "Dialer subscriptions", "Licensing", "Fingerprinting", "Continuing education",
                         "Errors and omissions insurance", "Mileage", "Fuel", "Office expenses",
                         "Phone and internet", "Training", "Agency fees", "Other"],
}
# Expense categories whose dollars are already recorded on leads (batches / mailing rounds / lead
# cost). They stay in the expense register but analytics skip them to avoid double-counting.
ACQ_MIRROR = {"Lead purchases", "Direct-mail campaigns"}
TRAVEL_CATEGORIES = {"Mileage", "Fuel"}

MAIL_METHODS = {"Direct mail", "Handwritten response card", "Aged direct-mail lead"}
DIGITAL_METHODS = {"Facebook advertisement", "Google advertisement", "Internet form", "Aged digital lead",
                   "Live transfer"}


def seed_defaults(user_id):
    for kind, names in DEFAULT_LOOKUPS.items():
        existing = {l.name for l in Lookup.query.filter_by(user_id=user_id, kind=kind)}
        for i, n in enumerate(names):
            if n not in existing:
                db.session.add(Lookup(user_id=user_id, kind=kind, name=n, sort=i,
                                      meta="acq_mirror" if (kind == "expense_category" and n in ACQ_MIRROR) else None))
    if not db.session.get(UserSettings, user_id):
        db.session.add(UserSettings(user_id=user_id))


def lookups(user_id, kind, active_only=True):
    q = Lookup.query.filter_by(user_id=user_id, kind=kind)
    if active_only:
        q = q.filter_by(active=True)
    return q.order_by(Lookup.sort, Lookup.name).all()


def lookup_by_name(user_id, kind, name, create=False):
    if not name:
        return None
    l = Lookup.query.filter(Lookup.user_id == user_id, Lookup.kind == kind,
                            db.func.lower(Lookup.name) == name.strip().lower()).first()
    if not l and create:
        l = Lookup(user_id=user_id, kind=kind, name=name.strip()[:80], sort=99)
        db.session.add(l)
        db.session.flush()
    return l


# ---------------------------------------------------------------- classification
def suggest_channel(category, method, medium=None, solicitation_round=None, freshness=None):
    """Suggest a lead classification from its separate dimensions. Returns a default
    classification name or None when the data is insufficient (never guesses a round)."""
    cat = (category or "").lower()
    m = method or ""
    is_mail = m in MAIL_METHODS or medium == "analog"
    is_digital = m in DIGITAL_METHODS or medium == "digital"
    if m == "Agency-provided lead" or medium == "agency":
        return "Agency-provided lead"
    if m == "Organic referral" or cat == "referrals" or medium == "referral":
        return "Organic referral"
    if m == "Self-generated lead" or medium == "self":
        return "Self-generated lead"
    if "mortgage" in cat:
        if freshness == "recycled":
            return "Recycled mortgage protection lead"
        if freshness == "aged" or m == "Aged direct-mail lead":
            return "Aged mortgage protection mailer" if is_mail else "Digital mortgage protection lead"
        if is_digital:
            return "Digital mortgage protection lead"
        if is_mail:
            if not solicitation_round:
                return None
            r = int(solicitation_round)
            return {1: "First-response mortgage protection mailer",
                    2: "Second-chance mortgage protection mailer"}.get(r, "Third or subsequent mortgage protection mailer")
        return None
    if "final expense" in cat:
        if freshness in ("aged", "recycled") or m in ("Aged digital lead", "Aged direct-mail lead"):
            return "Aged final expense lead"
        if is_digital:
            return "Digital final expense lead"
        if is_mail:
            return "Traditional analog final expense lead"
    return None


def auto_classify(lead):
    if lead.channel_id:
        return
    name = suggest_channel(lead.category.name if lead.category else None,
                           lead.method.name if lead.method else None,
                           lead.source.channel if lead.source else None,
                           lead.solicitation_round, lead.freshness)
    if name:
        lk = lookup_by_name(lead.user_id, "lead_channel", name)
        if lk:
            lead.channel_id = lk.id


# ---------------------------------------------------------------- leads
def next_code(user_id):
    last = db.session.query(db.func.max(Lead.id)).filter(Lead.user_id == user_id).scalar() or 0
    n = last + 1
    while Lead.query.filter_by(user_id=user_id, code=f"L-{n:05d}").first():
        n += 1
    return f"L-{n:05d}"


def normalize_contact(lead):
    lead.phone_norm = norm_phone(lead.phone)
    lead.email_norm = norm_email(lead.email)
    if lead.state:
        lead.state = lead.state.strip().upper()[:2]


def find_duplicates(user_id, phone=None, email=None, exclude_id=None):
    pn, em = norm_phone(phone), norm_email(email)
    if not pn and not em:
        return []
    conds = []
    if pn:
        conds.append(Lead.phone_norm == pn)
    if em:
        conds.append(Lead.email_norm == em)
    q = Lead.query.filter(Lead.user_id == user_id, db.or_(*conds))
    if exclude_id:
        q = q.filter(Lead.id != exclude_id)
    return q.all()


def assign_territory(lead, territories):
    if lead.territory_id or not lead.zip:
        return
    for t in territories:
        if t.matches(lead.zip):
            lead.territory_id = t.id
            return


def move_stage(lead, to_stage, reason_id=None, at=None):
    if to_stage not in STAGE_ORDER or lead.status == to_stage:
        return False
    at = at or utcnow()
    db.session.add(LeadStageHistory(lead=lead, from_stage=lead.status, to_stage=to_stage, at=at,
                                    reason_id=reason_id))
    lead.status = to_stage
    lead.stage_changed_at = at
    if reason_id and to_stage in ("lost", "not_interested", "unqualified"):
        lead.lost_reason_id = reason_id
    return True


def advance_stage(lead, to_stage, at=None):
    """Move forward only (never backwards from a later forward stage)."""
    cur = RANK.get(lead.status, -1)
    if RANK.get(to_stage, -1) > cur:
        return move_stage(lead, to_stage, at=at)
    return False


def activity_day(user_id, d: date, demo=False):
    a = DailyActivity.query.filter_by(user_id=user_id, date=d).first()
    if not a:
        a = DailyActivity(user_id=user_id, date=d, is_demo=demo)
        db.session.add(a)
        db.session.flush()
    return a


def bump(user_id, d, field, n=1, demo=False):
    a = activity_day(user_id, d, demo)
    setattr(a, field, (getattr(a, field) or 0) + n)


from . import dialing as DL

OUTCOMES = [("no_answer", "No answer"), ("voicemail", "Voicemail"), ("busy", "Busy"),
            ("disconnected", "Disconnected"), ("pickup", "Live pickup — talked"), ("callback", "Callback requested"),
            ("appt_set", "Appointment booked"), ("one_call", "One-call close attempt"),
            ("not_interested", "Not interested"), ("rejection", "Hung up / rejected"),
            ("wrong_number", "Wrong number (live)"), ("household", "Household member answered"),
            ("dnc_request", "Do not contact")]
NONCALL_OUTCOMES = [("contacted", "Talked"), ("no_response", "No response")]
CONTACT_OUTCOMES = (set(DL.PICKUP) - DL.NOT_REACHED) | {"contacted"}


def _apply_effects(lead, outcome, when, day, rules, followup):
    if outcome in CONTACT_OUTCOMES:
        lead.first_contact_date = lead.first_contact_date or day
    lead.last_contact_date = day
    if outcome in DL.NON_PICKUP or outcome in ("wrong_number", "household", "pending"):
        advance_stage(lead, "attempted", at=when)
        if outcome in ("no_answer", "voicemail", "busy"):
            T.on_no_answer(lead, rules, day, lead.contact_attempts)
    elif outcome in ("pickup", "callback", "contacted", "rejection"):
        advance_stage(lead, "contacted", at=when)
    elif outcome == "one_call":
        advance_stage(lead, "qualified", at=when)
    elif outcome == "appt_set":
        advance_stage(lead, "appt_set", at=when)
    elif outcome == "not_interested":
        move_stage(lead, "not_interested", at=when)
    elif outcome == "dnc_request":
        lead.dnc = True
        lead.contact_permission = "revoked"
        move_stage(lead, "lost", at=when)
    if followup:
        lead.next_followup = followup


def record_outcome(lead, outcome, rules, tz, windows, channel="call", notes=None, when=None, followup=None,
                   session=None, attrs=None, local_today=None, user_id=None):
    """Record a contact outcome. Returns (event, created, previous_outcome).

    For calls, an outcome updates a pending dial, and refinements (appointment booked, one-call
    attempt, not interested...) update the live pickup they belong to, so a dial is never counted
    twice. Anything else creates a new dial."""
    when = when or utcnow()
    day = local_today or when.date()
    uid_ = user_id or lead.user_id
    is_call = channel == "call"
    target = None
    if is_call and outcome != "pending":
        last = DL.find_refinable(uid_, lead.id if lead else None, session.id if session else None, when)
        if last and last.outcome == outcome and when - last.at < timedelta(minutes=10):
            return last, False, outcome  # accidental double press: no new dial, no duplicate conversion
        if last and (last.outcome == "pending" or (outcome in DL.REFINEMENTS and last.outcome in ("pickup", "callback"))):
            target = last
    prev = target.outcome if target else None
    pickup, reached = DL.classify(outcome)
    if target:
        target.outcome = outcome
        target.pickup, target.reached_prospect = pickup, reached
        if notes:
            target.notes = ((target.notes + " | ") if target.notes else "") + notes
        att, created = target, False
    else:
        att = ContactAttempt(user_id=uid_, lead=lead, at=when, channel=channel, outcome=outcome, notes=notes,
                             is_dial=is_call, pickup=pickup if is_call else False, reached_prospect=reached,
                             session_id=session.id if session else None, is_demo=lead.is_demo if lead else False,
                             attempt_no=DL.next_attempt_no(lead.id) if (is_call and lead) else None)
        DL.stamp(att, lead, tz, windows, attrs or (DL.current_attrs(session) if session else None))
        db.session.add(att)
        if lead:
            lead.contact_attempts = (lead.contact_attempts or 0) + 1
        created = True
    if lead:
        _apply_effects(lead, outcome, when, day, rules, followup)
    db.session.flush()
    if outcome == "one_call" and lead:
        record_presentation(lead, "one_call", attempt=att, session=session, at=when)
    return att, created, prev


def log_attempt(lead, outcome, rules, channel="call", notes=None, when=None, followup=None, local_today=None,
                session=None, tz=None, windows=None):
    """Backward-compatible wrapper used by forms and the quick-log modal."""
    from zoneinfo import ZoneInfo
    s = db.session.get(UserSettings, lead.user_id)
    tz = tz or ZoneInfo(s.timezone if s else "America/Phoenix")
    windows = windows or (s.windows if s else DL.DEFAULT_WINDOWS)
    att, _, _ = record_outcome(lead, outcome, rules, tz, windows, channel=channel, notes=notes, when=when,
                               followup=followup, session=session, local_today=local_today)
    return att


def schedule_appointment(lead, when: datetime, kind, rules, notes=None, origin_attempt=None, session=None):
    """Book an appointment. Links it to the pickup that produced it (if known)."""
    if origin_attempt is None:
        origin_attempt = (ContactAttempt.query.filter(ContactAttempt.lead_id == lead.id, ContactAttempt.pickup.is_(True))
                          .order_by(ContactAttempt.at.desc()).first())
        if origin_attempt and origin_attempt.at < utcnow() - timedelta(days=2):
            origin_attempt = None
    a = Appointment(user_id=lead.user_id, lead=lead, scheduled_at=when, kind=kind, notes=notes, is_demo=lead.is_demo,
                    origin_attempt_id=origin_attempt.id if origin_attempt else None,
                    session_id=session.id if session else None)
    db.session.add(a)
    db.session.flush()
    advance_stage(lead, "appt_set")
    lead.appointment_at = when
    T.on_appointment(a, rules)
    return a


def reschedule_appointment(appt, when):
    """Moving an appointment is not a new appointment."""
    appt.scheduled_at = when
    appt.status = "scheduled"
    appt.reschedule_count = (appt.reschedule_count or 0) + 1
    appt.lead.appointment_at = when


def complete_appointment(appt, status, reason_id=None, local_today=None):
    appt.status = status
    if status == "completed":
        advance_stage(appt.lead, "appt_done")
        if not Presentation.query.filter_by(appointment_id=appt.id).first():
            record_presentation(appt.lead, "appointment", appointment=appt, at=appt.scheduled_at)
    elif status in ("cancelled", "no_show"):
        appt.cancel_reason_id = reason_id


def record_presentation(lead, kind, attempt=None, appointment=None, session=None, at=None):
    at = at or utcnow()
    if kind == "one_call" and attempt is not None:
        existing = Presentation.query.filter_by(attempt_id=attempt.id).first()
        if existing:
            return existing
    p = Presentation(user_id=lead.user_id, lead=lead, kind=kind, at=at, is_demo=lead.is_demo,
                     attempt_id=attempt.id if attempt else None, appointment_id=appointment.id if appointment else None,
                     session_id=session.id if session else None)
    db.session.add(p)
    db.session.flush()
    advance_stage(lead, "appt_done" if kind == "appointment" else "qualified", at=at)
    return p


def latest_open_presentation(lead):
    return (Presentation.query.filter(Presentation.lead_id == lead.id, Presentation.outcome.in_(("pending", "followup", "appointment")))
            .order_by(Presentation.at.desc()).first())


def record_close(lead, day, presentation=None, session=None, expected_ap=None, product_category_id=None, at=None,
                 tz=None, windows=None):
    """A close always hangs off a presentation (one is recorded if none exists yet)."""
    at = at or utcnow()
    if presentation is None:
        presentation = latest_open_presentation(lead)
    if presentation is None:
        last_pick = (ContactAttempt.query.filter(ContactAttempt.lead_id == lead.id, ContactAttempt.pickup.is_(True))
                     .order_by(ContactAttempt.at.desc()).first())
        recent = last_pick and last_pick.at >= at - timedelta(hours=3)
        presentation = record_presentation(lead, "one_call" if recent else "followup",
                                           attempt=last_pick if recent else None, session=session, at=at)
    c = Close(user_id=lead.user_id, lead=lead, presentation=presentation, close_date=day, at=at,
              session_id=session.id if session else None, expected_ap=expected_ap,
              product_category_id=product_category_id, sales_method_id=lead.sales_method_id, is_demo=lead.is_demo)
    db.session.add(c)
    presentation.outcome = "closed"
    advance_stage(lead, "app_started", at=at)
    db.session.flush()
    return c


def presentation_result(pres, result):
    if result in ("appointment", "followup", "no_sale"):
        pres.outcome = result


# ---------------------------------------------------------------- policies
def find_schedule(user_id, carrier_id, product_id, on: date):
    q = CommissionSchedule.query.filter_by(user_id=user_id, active=True)
    cands = []
    for s in q.all():
        if s.effective_from and on and s.effective_from > on:
            continue
        if s.effective_to and on and s.effective_to < on:
            continue
        if s.product_id and s.product_id == product_id:
            cands.append((0, s))
        elif not s.product_id and s.carrier_id == carrier_id:
            cands.append((1, s))
    cands.sort(key=lambda x: (x[0], -(x[1].effective_from.toordinal() if x[1].effective_from else 0)))
    return cands[0][1] if cands else None


TERM_FIELDS = ("fy_rate", "advance_pct", "advance_months", "earning_months", "renewal_rate", "renewal_years",
               "chargeback_months", "chargeback_method", "chargeback_table", "deduction_pct", "payment_delay_days")


def apply_terms(policy, schedule):
    """Snapshot commission terms onto the policy (history is never rewritten later)."""
    if schedule is None:
        return
    for f in TERM_FIELDS:
        setattr(policy, f, getattr(schedule, f))
    policy.schedule_id = schedule.id


def recompute_premium(policy, custom_ppy=None):
    ppy = F.payments_per_year(policy.frequency, custom_ppy or policy.payments_per_year)
    policy.payments_per_year = ppy
    policy.annual_premium = F.annualize(policy.modal_premium, policy.frequency, ppy)
    if not policy.commissionable_override:
        pct = policy.product.commissionable_pct if policy.product else 100
        policy.commissionable_premium = F.commissionable_premium(policy.annual_premium, pct)


def add_history(policy, status, when: date, note=None):
    db.session.add(PolicyStatusHistory(policy=policy, status=status, effective_date=when, note=note))


def ensure_client(lead, since: date):
    c = Client.query.filter_by(lead_id=lead.id).first()
    if not c:
        c = Client(user_id=lead.user_id, lead_id=lead.id, client_since=since, is_demo=lead.is_demo)
        db.session.add(c)
        db.session.flush()
    return c


def submit_application(lead, data, rules, count_activity=True, close=None, submitted=True, day=None):
    """Create an application (snapshot) + live policy case in one transaction.

    ``submitted=False`` records a written (completed) application not yet sent to the carrier.
    Every application is attached to a close; one is recorded if none is open for the lead."""
    day = day or data["app_date"]
    if close is None:
        close = (Close.query.filter(Close.lead_id == lead.id, Close.close_date >= day - timedelta(days=14))
                 .order_by(Close.at.desc()).first())
    if close is None:
        close = record_close(lead, day)
    client = ensure_client(lead, day)
    pol = Policy(user_id=lead.user_id, lead=lead, client=client, carrier_id=data["carrier_id"],
                 product_id=data["product_id"], app_date=day if submitted else None,
                 face_amount=data.get("face_amount") or 0, modal_premium=data["modal_premium"],
                 frequency=data["frequency"], payments_per_year=data.get("payments_per_year") or 12, status="pending",
                 is_demo=lead.is_demo, policy_number_last4=data.get("policy_number_last4"))
    db.session.add(pol)
    db.session.flush()
    recompute_premium(pol, data.get("payments_per_year"))
    if data.get("commissionable_premium"):
        pol.commissionable_override = True
        pol.commissionable_premium = D(data["commissionable_premium"])
    apply_terms(pol, find_schedule(lead.user_id, pol.carrier_id, pol.product_id, day))
    app = Application(user_id=lead.user_id, lead=lead, carrier_id=pol.carrier_id, product_id=pol.product_id,
                      close_id=close.id, started_date=data.get("started_date") or day, written_date=day,
                      submitted_date=day if submitted else None, annual_premium=pol.annual_premium,
                      status="submitted" if submitted else "written", is_demo=lead.is_demo)
    db.session.add(app)
    db.session.flush()
    pol.application_id = app.id
    if submitted:
        add_history(pol, "pending", day, "Application submitted")
        advance_stage(lead, "app_submitted")
        T.on_application(pol, rules)
    else:
        advance_stage(lead, "app_started")
    return pol


def mark_submitted(app, day, rules):
    if app.submitted_date:
        return False
    app.submitted_date = day
    app.status = "submitted"
    pol = app.policy
    if pol:
        pol.app_date = day
        add_history(pol, "pending", day, "Application submitted")
        T.on_application(pol, rules)
    advance_stage(app.lead, "app_submitted")
    return True


STATUS_TO_STAGE = {"pending": "underwriting", "approved": "approved", "issued_unpaid": "issued",
                   "active": "active", "reinstated": "active", "declined": "declined", "withdrawn": "withdrawn"}
STATUS_TO_APP = {"approved": "approved", "issued_unpaid": "issued", "active": "issued", "declined": "declined",
                 "withdrawn": "withdrawn", "pending": "underwriting"}


def set_status(policy, status, when: date, rules, note=None, reason_id=None):
    if status == policy.status:
        return False
    add_history(policy, status, when, note)
    policy.status = status
    if status == "approved":
        policy.approval_date = policy.approval_date or when
    if status in ("issued_unpaid", "active") and not policy.issue_date:
        policy.issue_date = when
        policy.effective_date = policy.effective_date or when
        if not policy.schedule_id:
            apply_terms(policy, find_schedule(policy.user_id, policy.carrier_id, policy.product_id, when))
        T.on_issued(policy, rules)
    if status == "lapsed":
        policy.lapse_date = when
    if status == "cancelled":
        policy.cancel_date = when
        policy.cancel_reason_id = reason_id or policy.cancel_reason_id
    if status == "reinstated":
        policy.reinstate_date = when
    if status in ("lapsed", "cancelled") and reason_id:
        policy.cancel_reason_id = reason_id
    if policy.application and status in STATUS_TO_APP:
        policy.application.status = STATUS_TO_APP[status]
        if status in ("approved", "declined", "withdrawn", "issued_unpaid", "active"):
            policy.application.decided_date = policy.application.decided_date or when
        if status == "declined" and reason_id:
            policy.application.decline_reason_id = reason_id
    if policy.lead:
        stg = STATUS_TO_STAGE.get(status)
        if stg in ("declined", "withdrawn"):
            others_alive = any(p.id != policy.id and p.status not in ("declined", "withdrawn")
                               for p in policy.lead.policies)
            if not others_alive:
                move_stage(policy.lead, stg)
        elif stg:
            advance_stage(policy.lead, stg)
    T.on_status(policy, status, when, rules)
    return True


def record_payment(policy, paid_date, amount, rules, status="paid", due_date=None, months=None, note=None):
    months = D(months) if months else F.months_per_payment(policy.frequency, policy.payments_per_year)
    pay = PremiumPayment(policy=policy, due_date=due_date or paid_date, paid_date=paid_date if status == "paid" else None,
                         amount=amount, months_covered=months, status=status, note=note)
    db.session.add(pay)
    db.session.flush()
    if status == "paid":
        if not policy.first_payment_date:
            policy.first_payment_date = paid_date
            if policy.status in ("issued_unpaid", "approved", "pending"):
                if not policy.issue_date:
                    set_status(policy, "issued_unpaid", paid_date, rules)
                set_status(policy, "active", paid_date, rules, "First premium collected")
            T.close_auto(Task.policy_id == policy.id, ["first_premium"])
            if policy.lead:
                advance_stage(policy.lead, "first_premium")
        elif policy.status in ("overdue", "pending_lapse"):
            set_status(policy, "active", paid_date, rules, "Payment received")
        policy.last_paid_date = max(filter(None, [policy.last_paid_date, paid_date]))
        policy.payment_status = "current"
        total = sum((D(p.months_covered) for p in policy.payments if p.status == "paid"), ZERO)
        start = policy.effective_date or policy.issue_date
        if start:
            policy.next_premium_date = F.add_months(start, int(total))
    elif status == "failed":
        policy.payment_status = "failed"
        T.on_failed_payment(policy, pay, rules)
    return pay


def custom_fields_save(lead, defs, form):
    vals = {}
    for d in defs:
        key = d.get("key")
        if key:
            vals[key] = (form.get(f"cf_{key}") or "").strip()[:200]
    lead.custom_json = json.dumps(vals)
