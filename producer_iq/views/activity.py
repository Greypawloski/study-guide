"""Activity Tracker: live dialing sessions, event-level logging, scorecard, funnel, time-of-day
intelligence, benchmarks, the dial-based planner and aggregate (non-event) daily entry."""
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_now, local_today, to_utc_naive, user_tz
from ..extensions import db
from ..forms import ApplicationForm
from ..models import (ACTIVITY_FIELDS, HOUR_FIELDS, STAGE_LABELS, Application, Appointment, Benchmark, Campaign,
                      Close, ContactAttempt, DailyActivity, Lead, LeadBatch, LeadVendor, Lookup, Presentation,
                      Product, SessionSegment, WorkSession, utcnow)
from ..money import D, ZERO, q2
from ..services import audit, ops
from ..services import dialing as DL
from ..services import kpi as K
from ..services import planner as PL
from ..services.periods import PRESETS, resolve
from . import private_bp
from .common import carrier_product_choices, choices, lookup_choices, owned, uid

bp = private_bp("activity", url_prefix="/activity")
ACTIVITIES = [("dialing", "Dialing"), ("presentation", "Presentation"), ("admin", "Admin")]
CONSENT_OK = {"express_written", "verbal", "inbound", "existing_client"}


def _tabs():
    return [("activity.index", "Dialer", "index"), ("activity.scorecard", "Scorecard", "scorecard"),
            ("activity.funnel", "Funnel", "funnel"), ("activity.intelligence", "Time & lead-type intelligence", "intel"),
            ("activity.planner", "Production planner", "planner"), ("activity.sessions", "Sessions", "sessions"),
            ("activity.daily", "Daily entry", "daily"), ("activity.benchmarks", "Benchmarks & windows", "bench")]


def _settings():
    return current_user.settings


def _data():
    return K.load(uid(), user_tz(), _settings().windows)


def _int(name, src=None):
    v = (src or request.args).get(name)
    return int(v) if v and str(v).lstrip("-").isdigit() else None


def _filters(default="this_month"):
    preset = request.args.get("period", default)
    s = e = None
    try:
        s = date.fromisoformat(request.args["start"]) if request.args.get("start") else None
        e = date.fromisoformat(request.args["end"]) if request.args.get("end") else None
    except ValueError:
        pass
    try:
        start, end = resolve(preset, local_today(), s, e)
    except ValueError:
        preset, (start, end) = default, resolve(default, local_today())
    w = request.args.get("window")
    f = K.Filters(start=start, end=end, session_id=_int("session"), channel_id=_int("channel"), vendor_id=_int("vendor"),
                  batch_id=_int("batch"), campaign_id=_int("campaign"),
                  window=w if w in {x["key"] for x in _settings().windows} | {"other"} else None,
                  hour=_int("hour"), dow=_int("dow"), sales_method_id=_int("sales_method"))
    return preset, f


def _filter_opts():
    sess = WorkSession.query.filter_by(user_id=uid()).order_by(WorkSession.started_at.desc()).limit(40).all()
    from .. import filters as FL
    return {
        "channel": lookup_choices("lead_channel", "All lead types"), "vendor": choices(LeadVendor, blank="All vendors"),
        "batch": choices(LeadBatch, blank="All batches", order=LeadBatch.purchase_date.desc()),
        "campaign": choices(Campaign, blank="All campaigns"),
        "window": [("", "All hours")] + [(w["key"], w["label"]) for w in _settings().windows] + [("other", "Other hours")],
        "hour": [("", "Any hour")] + [(h, f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}") for h in range(24)],
        "dow": [("", "Any day")] + list(enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])),
        "sales_method": lookup_choices("sales_method", "All sales methods"),
        "session": [("", "All sessions")] + [(s.id, FL.localdt(s.started_at, "%b %d %I:%M %p")) for s in sess],
    }


def _benchmarks():
    return Benchmark.query.filter_by(user_id=uid()).all()


def seed_benchmarks(user_id):
    existing = {(b.kpi, b.scope, b.scope_id) for b in Benchmark.query.filter_by(user_id=user_id)}
    for kpi, scope, chan, mn, lo, hi, st, notes in K.DEFAULT_BENCHMARKS:
        sid = 0
        if chan:
            lk = ops.lookup_by_name(user_id, "lead_channel", chan)
            if not lk:
                continue
            sid = lk.id
        if (kpi, scope, sid) in existing:
            continue
        db.session.add(Benchmark(user_id=user_id, kpi=kpi, scope=scope, scope_id=sid, min_value=mn, target_low=lo,
                                 target_high=hi, stretch=st, source="Producer-supplied reference (not verified industry data)",
                                 established=date.today(), notes=notes))


# ================================================================ dialer
@bp.route("/")
def index():
    s = running = DL.running_session(uid())
    att = DL.current_attrs(s) if s else {}
    form = ApplicationForm(app_date=local_today())
    prods = carrier_product_choices(form)
    return render_template("activity/dialer.html", subtabs=_tabs(), session=s, attrs=att, activities=ACTIVITIES,
                           channels=lookup_choices("lead_channel", "Any lead type"), vendors=choices(LeadVendor, blank="Any vendor"),
                           batches=choices(LeadBatch, blank="Any batch", order=LeadBatch.purchase_date.desc()),
                           campaigns=choices(Campaign, blank="Any campaign"), app_form=form,
                           prod_map={p.id: p.carrier_id for p in prods},
                           product_categories=lookup_choices("product_category", "Product category"),
                           windows=_settings().windows)


def _session_json(s, now):
    if not s:
        return None
    seg = DL.open_segment(s)
    by = DL.seconds_by_activity(s, now)
    return {"id": s.id, "status": s.status, "started": s.started_at.isoformat() + "Z",
            "active_seconds": int(DL.active_seconds(s, now)), "break_seconds": int(DL.break_seconds(s, now)),
            "dialing_seconds": int(by.get("dialing", 0)), "activity": seg.activity if seg else None,
            "attrs": DL.current_attrs(s), "server_now": now.isoformat() + "Z",
            "segment_started": seg.start.isoformat() + "Z" if seg else None}


def _lead_json(l):
    if not l:
        return None
    ltz = l.timezone or DL.tz_for_state(l.state)
    local = None
    if ltz:
        try:
            from zoneinfo import ZoneInfo
            local = datetime.now(timezone.utc).astimezone(ZoneInfo(ltz)).strftime("%-I:%M %p")
        except Exception:
            local = None
    return {"id": l.id, "name": l.name, "code": l.code, "phone": l.phone or "", "stage": STAGE_LABELS.get(l.status),
            "dnc": l.dnc, "consent_ok": l.contact_permission in CONSENT_OK, "attempts": l.contact_attempts,
            "prospect_time": local, "url": url_for("leads.detail", lead_id=l.id),
            "channel": l.channel.name if l.channel else None, "state": l.state}


def _state(s):
    now = utcnow()
    d = K.load(uid(), user_tz(), _settings().windows, now)
    live = None
    if s:
        live = K.compute(d, K.Filters(session_id=s.id))
    today = local_today()
    kt = K.compute(d, K.Filters(start=today, end=today))
    pick = lambda k: {x: (K.value_of(k, x) if not isinstance(k.get(x), (int,)) else k.get(x)) for x in (
        "dials", "pickups", "appointments", "one_call_attempts", "presentations", "closes", "applications",
        "submitted_ap", "avg_submitted_ap", "dials_per_hour", "pickups_per_hour", "ap_per_dial_hour", "pickup_ratio")}
    def fmt(k):
        if not k:
            return None
        out = pick(k)
        out["dial_hours"] = k["dial_hours"]
        return {x: (float(v) if isinstance(v, (D("0").__class__,)) else v) for x, v in out.items()}
    # planner
    plan = _daily_plan(d, kt)
    # history (today's events, newest first)
    start_utc = datetime.combine(today, datetime.min.time(), tzinfo=user_tz()).astimezone(timezone.utc).replace(tzinfo=None)
    hist = (ContactAttempt.query.filter(ContactAttempt.user_id == uid(), ContactAttempt.at >= start_utc)
            .order_by(ContactAttempt.at.desc()).limit(40).all())
    from .. import filters as FL
    history = [{"id": h.id, "at": FL.localdt(h.at, "%I:%M %p"), "lead": h.lead.name if h.lead else "—",
                "lead_id": h.lead_id, "outcome": h.outcome, "label": DL.OUTCOME_LABELS.get(h.outcome, h.outcome),
                "pickup": h.pickup, "dial": h.is_dial, "attempt_no": h.attempt_no, "window": h.window} for h in hist]
    cur = s.current_lead if s and s.current_lead_id else None
    return {"session": _session_json(s, now), "live": fmt(live), "today": fmt(kt), "plan": plan, "history": history,
            "lead": _lead_json(cur), "outcomes": DL.OUTCOME_LABELS}


def _daily_plan(d, kt):
    s = _settings()
    from ..services import dashboard as DB
    g = DB.goal_for(uid(), local_today().replace(day=1))
    goal = g.submitted_ap if g else 0
    first = local_today().replace(day=1)
    mtd = K.compute(d, K.Filters(start=first, end=local_today()))
    a, _ = _assumptions(d)
    p = PL.daily(goal, mtd["submitted_ap"], {"submitted_ap": kt["submitted_ap"], "dials": kt["dials"],
                                             "pickups": kt["pickups"], "appointments": kt["appointments"],
                                             "presentations": kt["presentations"], "closes": kt["closes"],
                                             "applications": kt["applications"]},
                 a, local_now(), s.working_days, s.holidays, s.planner, s.windows)
    jsonable = lambda v: float(v) if hasattr(v, "quantize") else v
    out = {k: jsonable(v) for k, v in p.items() if k not in ("req", "remaining")}
    out["remaining"] = p["remaining"]
    out["req"] = {k: jsonable(v) for k, v in (p["req"] or {}).items() if k != "raw"} if p["req"] else None
    return out


def _assumptions(d, channel_id=None, overrides=None):
    since = local_today() - timedelta(days=90)
    k_hist = K.compute(d, K.Filters(start=since, end=local_today(), channel_id=channel_id))
    mids = {}
    bs = _benchmarks()
    for key, kp in (("pickup_ratio", "pickup_ratio"), ("pickup_conversion", "pickup_conversion"),
                    ("closing_ratio", "closing_ratio"), ("avg_ap", "avg_submitted_ap")):
        b = K.resolve_benchmark(bs, kp, channel_id=channel_id)
        if b and b.target_low is not None:
            mids[key] = (D(b.target_low) + D(b.target_high)) / 2 if b.target_high is not None else D(b.target_low)
    return PL.assumptions_from(k_hist, mids, overrides or {})


@bp.get("/api/state")
def api_state():
    return jsonify(_state(DL.running_session(uid())))


def _attrs_from(data):
    out = {}
    for key, model in (("channel_id", Lookup), ("vendor_id", LeadVendor), ("batch_id", LeadBatch), ("campaign_id", Campaign)):
        v = data.get(key)
        out[key] = owned(model, int(v)).id if v not in (None, "", "null") and str(v).isdigit() else None
    return out


@bp.post("/api/session")
def api_session():
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    s = DL.running_session(uid())
    if action == "start":
        s = DL.start(uid(), _attrs_from(data), data.get("activity") if data.get("activity") in dict(ACTIVITIES) else "dialing")
        audit.log("session_start", "work_session", s.id)
    elif not s:
        return jsonify(error="No session is running."), 400
    elif action == "pause":
        DL.pause(s)
    elif action == "resume":
        DL.resume(s)
    elif action == "switch":
        act = data.get("activity") if data.get("activity") in dict(ACTIVITIES) else "dialing"
        DL.switch(s, act, _attrs_from(data))
    elif action == "end":
        DL.end(s)
        audit.log("session_end", "work_session", s.id, {"minutes": s.minutes})
    else:
        return jsonify(error="Unknown action."), 400
    db.session.commit()
    return jsonify(_state(DL.running_session(uid())))


@bp.post("/api/lead")
def api_lead():
    """Set the lead being worked (or pull the next one from the prospecting queue)."""
    data = request.get_json(silent=True) or {}
    s = DL.running_session(uid())
    lead = None
    if data.get("next"):
        attrs = DL.current_attrs(s) if s else {}
        q = Lead.query.filter(Lead.user_id == uid(), Lead.dnc.is_(False),
                              Lead.status.in_(("new", "attempted", "contacted", "qualified", "followup")))
        for k in ("channel_id", "vendor_id", "batch_id", "campaign_id"):
            if attrs.get(k):
                q = q.filter(getattr(Lead, k) == attrs[k])
        if s and s.current_lead_id:
            q = q.filter(Lead.id != s.current_lead_id)
        today = local_today()
        lead = (q.filter(db.or_(Lead.next_followup.is_(None), Lead.next_followup <= today))
                .order_by(Lead.next_followup.is_(None), Lead.next_followup, Lead.contact_attempts, Lead.acquired_date.desc())
                .first())
        if not lead:
            return jsonify(error="No leads left in this queue (do-not-contact leads are excluded)."), 404
    elif data.get("lead_id"):
        lead = owned(Lead, int(data["lead_id"]))
    if s:
        s.current_lead_id = lead.id if lead else None
        db.session.commit()
    return jsonify(lead=_lead_json(lead))


@bp.post("/api/event")
def api_event():
    """Record a dialer action. Returns an undo token."""
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    s = DL.running_session(uid())
    lead = owned(Lead, int(data["lead_id"])) if str(data.get("lead_id") or "").isdigit() else None
    rules, tz, windows = _settings().task_rules, user_tz(), _settings().windows
    today = local_today()
    if lead and lead.dnc and action not in ("presentation", "close", "app_submitted"):
        return jsonify(error="This lead is flagged Do Not Contact."), 400
    if lead and lead.contact_permission not in CONSENT_OK and not data.get("consent_ok") and action in (
            "dial", "pickup", *DL.NON_PICKUP):
        if not lead.attempts:
            return jsonify(error="Confirm consent and calling rules for this lead first.", need_consent=True), 400
    undo = None
    msg = ""
    if action == "dial" or action in DL.NON_PICKUP or action in DL.PICKUP:
        outcome = "pending" if action == "dial" else action
        if action in DL.REFINEMENTS - {"wrong_number", "household", "rejection", "not_interested"} and not lead:
            return jsonify(error="Select the lead first."), 400
        att, created, prev = ops.record_outcome(lead, outcome, rules, tz, windows, session=s,
                                                attrs=DL.current_attrs(s) if s else None, local_today=today,
                                                user_id=uid(), notes=(data.get("note") or "")[:500] or None)
        if action == "appt_set":
            try:
                when = to_utc_naive(datetime.fromisoformat(data["appt_at"]))
            except (KeyError, ValueError):
                db.session.rollback()
                return jsonify(error="Choose the appointment date and time."), 400
            kind = data.get("appt_kind") if data.get("appt_kind") in ("in_person", "phone", "video") else "phone"
            appt = ops.schedule_appointment(lead, when, kind, rules, origin_attempt=att, session=s)
            undo = {"type": "attempt", "id": att.id, "created": created, "prev": prev, "appt": appt.id}
        else:
            undo = {"type": "attempt", "id": att.id, "created": created, "prev": prev}
            if action == "one_call":
                p = Presentation.query.filter_by(attempt_id=att.id).first()
                undo["presentation"] = p.id if p else None
        msg = ("Dial logged" if created else "Updated last dial") + f": {DL.OUTCOME_LABELS[outcome]}"
    elif action == "presentation":
        if not lead:
            return jsonify(error="Select the lead first."), 400
        last = (ContactAttempt.query.filter(ContactAttempt.lead_id == lead.id, ContactAttempt.pickup.is_(True),
                                            ContactAttempt.at >= utcnow() - timedelta(hours=3))
                .order_by(ContactAttempt.at.desc()).first())
        appt = (Appointment.query.filter(Appointment.lead_id == lead.id, Appointment.status == "scheduled",
                                         Appointment.scheduled_at <= utcnow() + timedelta(hours=2))
                .order_by(Appointment.scheduled_at.desc()).first())
        if appt:
            ops.complete_appointment(appt, "completed", local_today=today)
            p = Presentation.query.filter_by(appointment_id=appt.id).first()
            msg = "Appointment held — presentation recorded"
        elif last:
            existing = Presentation.query.filter_by(attempt_id=last.id).first()
            p = existing or ops.record_presentation(lead, "immediate", attempt=last, session=s)
            msg = "Presentation recorded" if not existing else "Presentation already recorded for this call"
        else:
            p = ops.record_presentation(lead, "followup", session=s)
            msg = "Follow-up presentation recorded"
        undo = {"type": "presentation", "id": p.id}
    elif action == "close":
        if not lead:
            return jsonify(error="Select the lead first."), 400
        try:
            exp = D(data.get("expected_ap")) if data.get("expected_ap") else None
        except ValueError:
            exp = None
        pc = int(data["product_category_id"]) if str(data.get("product_category_id") or "").isdigit() else None
        if pc:
            owned(Lookup, pc)
        c = ops.record_close(lead, today, session=s, expected_ap=exp, product_category_id=pc)
        undo = {"type": "close", "id": c.id}
        msg = "Close recorded"
    elif action == "app_submitted":
        if not lead:
            return jsonify(error="Select the lead first."), 400
        app = (Application.query.filter(Application.lead_id == lead.id, Application.submitted_date.is_(None))
               .order_by(Application.written_date.desc()).first())
        if not app:
            return jsonify(error="No written application waiting to be submitted for this lead. Use “App written” first."), 400
        ops.mark_submitted(app, today, rules)
        undo = {"type": "submit", "id": app.id}
        msg = f"Application submitted — {app.annual_premium:,.0f} AP"
    else:
        return jsonify(error="Unknown action."), 400
    audit.log("dialer_" + action, "lead" if lead else "session", lead.id if lead else (s.id if s else None))
    db.session.commit()
    st = _state(DL.running_session(uid()))
    st.update(message=msg, undo=undo)
    return jsonify(st)


@bp.post("/api/application")
def api_application():
    form = ApplicationForm(meta={"csrf": False}, data=None, formdata=None)
    data = request.get_json(silent=True) or {}
    lead = owned(Lead, int(data.get("lead_id") or 0)) if str(data.get("lead_id") or "").isdigit() else None
    if not lead:
        return jsonify(error="Select the lead first."), 400
    try:
        carrier_id, product_id = int(data["carrier_id"]), int(data["product_id"])
        prod = owned(Product, product_id)
        if prod.carrier_id != carrier_id:
            raise ValueError("Product does not belong to that carrier.")
        premium = D(data["modal_premium"])
        if premium <= 0:
            raise ValueError("Premium must be positive.")
        freq = data.get("frequency", "monthly")
        ppy = int(data["payments_per_year"]) if freq == "custom" else None
        from ..services.finance import payments_per_year
        payments_per_year(freq, ppy)
    except (KeyError, ValueError, TypeError) as e:
        return jsonify(error=str(e) if str(e) else "Complete carrier, product, premium and frequency."), 400
    pol = ops.submit_application(lead, {"carrier_id": carrier_id, "product_id": product_id, "app_date": local_today(),
                                        "modal_premium": premium, "frequency": freq, "payments_per_year": ppy,
                                        "face_amount": D(data["face_amount"]) if data.get("face_amount") else None},
                                 _settings().task_rules, submitted=bool(data.get("submit_now")))
    audit.log("dialer_app_written", "application", pol.application_id)
    db.session.commit()
    st = _state(DL.running_session(uid()))
    st.update(message=f"Application {'submitted' if data.get('submit_now') else 'written'} — {pol.annual_premium:,.0f} AP",
              undo={"type": "application", "id": pol.application_id})
    return jsonify(st)


@bp.post("/api/undo")
def api_undo():
    u = request.get_json(silent=True) or {}
    typ, oid = u.get("type"), u.get("id")
    if not isinstance(oid, int):
        return jsonify(error="Nothing to undo."), 400
    if typ == "attempt":
        att = owned(ContactAttempt, oid)
        if u.get("appt"):
            ap = db.session.get(Appointment, u["appt"])
            if ap and ap.user_id == uid():
                db.session.delete(ap)
        if u.get("presentation"):
            p = db.session.get(Presentation, u["presentation"])
            if p and p.user_id == uid() and not p.closes:
                db.session.delete(p)
        if u.get("created"):
            if att.lead:
                att.lead.contact_attempts = max(0, (att.lead.contact_attempts or 1) - 1)
            db.session.delete(att)
        else:
            att.outcome = u.get("prev") or "pending"
            att.pickup, att.reached_prospect = DL.classify(att.outcome)
    elif typ == "presentation":
        p = owned(Presentation, oid)
        if p.closes:
            return jsonify(error="Undo the close first."), 400
        if p.appointment and p.appointment.status == "completed":
            p.appointment.status = "scheduled"
        db.session.delete(p)
    elif typ == "close":
        c = owned(Close, oid)
        if c.applications:
            return jsonify(error="This close already has an application."), 400
        if c.presentation and c.presentation.outcome == "closed" and len(c.presentation.closes) == 1:
            c.presentation.outcome = "pending"
        db.session.delete(c)
    elif typ == "submit":
        a = owned(Application, oid)
        a.submitted_date = None
        a.status = "written"
        if a.policy:
            a.policy.app_date = None
    elif typ == "application":
        a = owned(Application, oid)
        if a.policy and (a.policy.commissions or a.policy.payments):
            return jsonify(error="That policy already has payments or commissions."), 400
        if a.policy:
            db.session.delete(a.policy)
        db.session.delete(a)
    else:
        return jsonify(error="Nothing to undo."), 400
    audit.log("undo", typ, oid)
    db.session.commit()
    st = _state(DL.running_session(uid()))
    st["message"] = "Undone"
    return jsonify(st)


@bp.post("/api/history/<int:att_id>")
def api_history_edit(att_id):
    """Correct an event's outcome (audit-logged). Never creates a new dial."""
    att = owned(ContactAttempt, att_id)
    data = request.get_json(silent=True) or {}
    if data.get("delete"):
        if att.lead:
            att.lead.contact_attempts = max(0, (att.lead.contact_attempts or 1) - 1)
        audit.log("delete", "contact_attempt", att.id, {"outcome": att.outcome})
        Appointment.query.filter_by(origin_attempt_id=att.id).update({"origin_attempt_id": None})
        Presentation.query.filter_by(attempt_id=att.id).update({"attempt_id": None})
        db.session.delete(att)
    else:
        outcome = data.get("outcome")
        if outcome not in DL.OUTCOME_LABELS:
            return jsonify(error="Unknown outcome."), 400
        audit.log("correct", "contact_attempt", att.id, {"from": att.outcome, "to": outcome})
        att.outcome = outcome
        att.pickup, att.reached_prospect = DL.classify(outcome)
        att.pickup = att.pickup and att.is_dial
    db.session.commit()
    return jsonify(_state(DL.running_session(uid())))


# ================================================================ scorecard
SCORE_KPIS = ["dials", "pickups", "pickup_ratio", "unique_contact_rate", "pickup_conversion", "appt_booking_ratio",
              "immediate_presentation_ratio", "one_call_ratio", "show_rate", "closing_ratio", "appt_to_close",
              "one_call_closing", "close_to_app", "placement_rate", "avg_submitted_ap", "ap_per_close",
              "dials_per_hour", "pickups_per_hour", "ap_per_dial_hour", "ap_per_work_hour"]


def _weeks(n):
    t = local_today()
    mon = t - timedelta(days=t.weekday())
    return [(mon - timedelta(weeks=i), mon - timedelta(weeks=i) + timedelta(days=6)) for i in range(n - 1, -1, -1)]


def _with_dates(f, start, end):
    g = K.Filters(**{**f.__dict__})
    g.start, g.end = start, end
    return g


@bp.route("/scorecard")
def scorecard():
    preset, f = _filters("this_month")
    d = _data()
    k = K.compute(d, f)
    bs = _benchmarks()
    today = local_today()
    comps = {
        "hist": K.compute(d, _with_dates(f, None, today)),
        "prev_week": K.compute(d, _with_dates(f, *_weeks(2)[0])),
        "prev_month": K.compute(d, _with_dates(f, *resolve("last_month", today))),
        "r7": K.compute(d, _with_dates(f, today - timedelta(days=6), today)),
        "r30": K.compute(d, _with_dates(f, today - timedelta(days=29), today)),
        "r90": K.compute(d, _with_dates(f, today - timedelta(days=89), today)),
    }
    weekly = [K.compute(d, _with_dates(f, a, b)) for a, b in _weeks(12)]
    s = _settings()
    rows, statuses = [], {}
    for key in SCORE_KPIS:
        _, label, fmt, higher, tip, _ = K.KPI_INDEX[key]
        val = K.value_of(k, key)
        n = K.sample_of(k, key)
        b = K.resolve_benchmark(bs, key, channel_id=f.channel_id, vendor_id=f.vendor_id)
        if key == "dials":
            from ..services import forecast as FC
            st_, en_ = f.start or today, min(f.end or today, today)
            wd = FC.working_days(st_, en_, s.working_days, s.holidays)
            goal = int(s.planner.get("daily_dials", 300)) * wd
            stt = ("insufficient", "No working days") if wd == 0 else (
                ("above", "Ahead of pace") if val > goal * 1.05 else ("within", "On pace") if val >= goal * 0.95
                else ("approaching", "Slightly behind") if val >= goal * 0.8 else ("below", "Behind pace"))
            btxt, diff = f"{goal:,} ({wd} days × {int(s.planner.get('daily_dials', 300))})", val - goal
        else:
            stt = K.status(val, b, n, higher) if key not in ("pickups",) else ("none", "—")
            btxt = K.bench_text(b, fmt)
            diff = None
            if b is not None and val is not None and b.target_low is not None:
                tgt = (D(b.target_low) + D(b.target_high)) / 2 if b.target_high is not None else D(b.target_low)
                diff = D(val) - tgt
        statuses[key] = stt
        best = None
        vals = [K.value_of(w, key) for w in weekly if (K.sample_of(w, key) or 0) >= K.MIN_SAMPLE or not K.sample_of(w, key)]
        vals = [v for v in vals if v is not None]
        if vals:
            best = max(vals) if higher else min(vals)
        rows.append({"key": key, "label": label, "fmt": fmt, "tip": tip, "value": val, "n": n, "bench": b, "btxt": btxt,
                     "status": stt, "diff": diff, "best": best,
                     "trend": [float(K.value_of(w, key)) if K.value_of(w, key) is not None else None for w in weekly],
                     "comps": {c: K.value_of(v, key) for c, v in comps.items()}})
    diag = K.diagnose(k, statuses)
    return render_template("activity/scorecard.html", subtabs=_tabs(), rows=rows, k=k, preset=preset, f=f, opts=_filter_opts(),
                           presets=PRESETS, diag=diag, min_sample=K.MIN_SAMPLE)


# ================================================================ funnel
FUNNEL_SEGMENTS = {"channel": "Lead type", "vendor": "Vendor", "batch": "Batch", "window": "Dialing window"}


def _funnel(k):
    st = [("dials", "Dials", k["dials"]), ("pickups", "Pickups", k["pickups"]),
          ("opportunities", "Appointments or immediate presentations", k["pickup_conversion"]["k"]),
          ("presentations", "Completed presentations", k["presentations"]), ("closes", "Closes", k["closes"]),
          ("applications", "Applications submitted", k["applications"]), ("issued", "Issued policies", k["issued"]),
          ("paid", "Paid policies", k["paid"])]
    out = []
    for i, (key, label, n) in enumerate(st):
        prev = st[i - 1][2] if i else None
        out.append({"key": key, "label": label, "n": n, "conv": (D(n) * 100 / prev) if prev else None})
    out[2]["split"] = {"appointments": k["appt_booking_ratio"]["k"], "immediate": k["immediate_presentation_ratio"]["k"]}
    out[2]["conv"] = k["pickup_conversion"]["rate"]
    out[4]["conv"] = k["closing_ratio"]["rate"]
    return out


@bp.route("/funnel")
def funnel():
    preset, f = _filters("this_month")
    d = _data()
    k = K.compute(d, f)
    seg = request.args.get("segment")
    comps = []
    if seg in FUNNEL_SEGMENTS:
        vals = request.args.getlist("values")
        opts = _filter_opts()[seg][1:]
        chosen = [(v, l) for v, l in opts if str(v) in vals][:4] or opts[:3]
        for v, l in chosen:
            g = K.Filters(**{**f.__dict__})
            setattr(g, {"channel": "channel_id", "vendor": "vendor_id", "batch": "batch_id", "window": "window"}[seg],
                    v if seg == "window" else int(v))
            comps.append((l, _funnel(K.compute(d, g))))
    return render_template("activity/funnel.html", subtabs=_tabs(), stages=_funnel(k), k=k, preset=preset, f=f,
                           opts=_filter_opts(), presets=PRESETS, seg=seg, segments=FUNNEL_SEGMENTS, comps=comps)


@bp.route("/records")
def records():
    preset, f = _filters("this_month")
    stage = request.args.get("stage", "dials")
    d = _data()
    k = K.compute(d, f)
    recs = k["_records"].get(stage, [])
    rows = []
    from .. import filters as FL
    for r in recs[:500]:
        if isinstance(r, ContactAttempt):
            rows.append((FL.localdt(r.at), r.lead, DL.OUTCOME_LABELS.get(r.outcome, r.outcome),
                         f"attempt #{r.attempt_no or '—'} · {r.window or ''}"))
        elif isinstance(r, Appointment):
            rows.append((FL.localdt(r.booked_at), r.lead, f"Appointment {r.status}", FL.localdt(r.scheduled_at)))
        elif isinstance(r, Presentation):
            rows.append((FL.localdt(r.at), r.lead, f"Presentation ({r.kind.replace('_', ' ')})", r.outcome))
        elif isinstance(r, Close):
            rows.append((FL.fdate(r.close_date), r.lead, "Close", f"expected AP {r.expected_ap or '—'}"))
        elif isinstance(r, Application):
            rows.append((FL.fdate(r.submitted_date), r.lead, f"Application · {r.annual_premium:,.0f} AP",
                         r.policy.status if r.policy else ""))
    return render_template("activity/records.html", subtabs=_tabs(), rows=rows, stage=stage, total=len(recs))


# ================================================================ intelligence
@bp.route("/intelligence")
def intelligence():
    preset, f = _filters("quarter")
    d = _data()
    s = _settings()
    metric = request.args.get("metric", "dials")
    channel = f.channel_id
    # heatmap cells ----------------------------------------------------------
    cells = defaultdict(lambda: {"dials": 0, "picks": 0, "appt": 0, "pres": 0, "pres_pop": 0, "pres_closed": 0, "ap": ZERO,
                                 "profit": ZERO, "secs": 0.0})
    dials = [a for a in d.attempts if a.is_dial and K._in_range(K._local_date(d, a.at), f)
             and (channel is None or a.channel_id == channel)]
    for a in dials:
        c = cells[(a.local_dow, a.local_hour)]
        c["dials"] += 1
        if a.pickup:
            c["picks"] += 1
            if a.id in d.appt_by_origin:
                c["appt"] += 1
            if a.id in d.pres_by_attempt:
                c["pres"] += 1
    for p in d.presentations:
        o = K.origin_attempt(d, p)
        if o and K._in_range(K._local_date(d, p.at), f) and (channel is None or o.channel_id == channel):
            c = cells[(o.local_dow, o.local_hour)]
            c["pres_pop"] += 1
            c["pres_closed"] += 1 if p.id in d.closes_by_pres else 0
    from ..services import ledger as LG
    for app in d.apps:
        if not app.submitted_date or not K._in_range(app.submitted_date, f):
            continue
        o = K.origin_attempt(d, app)
        if o and (channel is None or o.channel_id == channel):
            c = cells[(o.local_dow, o.local_hour)]
            c["ap"] += D(app.annual_premium)
            if app.policy and app.policy.issue_date:
                m = LG.policy_money(app.policy, local_today())
                c["profit"] += m.net_cash
    for sg in d.segments:
        if sg.activity != "dialing" or (channel is not None and sg.channel_id != channel):
            continue
        end = sg.end or d.now
        if f.start and K._local_date(d, end) < f.start or f.end and K._local_date(d, sg.start) > f.end:
            continue
        for key, secs in DL.split_by_hour(sg.start, end, d.tz).items():
            cells[key]["secs"] += secs

    def cell_value(c):
        hrs = c["secs"] / 3600
        return {"dials": c["dials"], "pickup_rate": (c["picks"] * 100 / c["dials"]) if c["dials"] else None,
                "appt_rate": (c["appt"] * 100 / c["picks"]) if c["picks"] else None,
                "pres_rate": (c["pres"] * 100 / c["picks"]) if c["picks"] else None,
                "closing_rate": (c["pres_closed"] * 100 / c["pres_pop"]) if c["pres_pop"] else None,
                "ap": float(c["ap"]), "ap_per_hour": float(c["ap"]) / hrs if hrs >= 0.25 else None,
                "profit_per_hour": float(c["profit"]) / hrs if hrs >= 0.25 else None}[metric]
    hours_used = sorted({h for (_, h) in cells} | set(range(8, 20)))
    heat = [[(cell_value(cells[(dw, h)]) if (dw, h) in cells else None, cells[(dw, h)]["dials"] if (dw, h) in cells else 0)
             for h in hours_used] for dw in range(7)]
    vals = [v for row in heat for v, _ in row if v is not None]
    vmax = max(vals) if vals else 0
    # comparison tables ---------------------------------------------------------
    def by(attr_key, opts):
        out = []
        for v, l in opts:
            g = K.Filters(start=f.start, end=f.end, **{attr_key: v})
            kk = K.compute(d, g)
            if kk["event_dials"] or kk["presentations"]:
                out.append((l, kk))
        return out
    fo = _filter_opts()
    lead_types = by("channel_id", fo["channel"][1:])
    vendors = by("vendor_id", fo["vendor"][1:])
    batches = by("batch_id", fo["batch"][1:])
    windows = []
    for w in s.windows + [DL.OTHER]:
        windows.append((w["label"], K.compute(d, K.Filters(start=f.start, end=f.end, window=w["key"], channel_id=channel))))
    # chargeback-adjusted profit per dialing hour by lead type
    from ..services import profitability as PR
    from .analytics import build_ctx
    ctx = build_ctx(f.start, f.end)
    groups, names = PR.group(ctx.leads, "channel")
    cb_profit = {}
    for kk_, ls in groups.items():
        m = PR.cohort_metrics(ls, ctx)
        cb_profit[names[kk_]] = m["contribution"]
    # attempt-number pickup curve
    att = defaultdict(lambda: [0, 0])
    for a in dials:
        n = min(a.attempt_no or 1, 6)
        att[n][0] += 1
        att[n][1] += 1 if a.pickup else 0
    attempt_chart = {"type": "bar", "percent": True, "max100": False, "labels": [f"#{n}" if n < 6 else "#6+" for n in sorted(att)],
                     "datasets": [{"label": "Pickup rate", "data": [round(att[n][1] * 100 / att[n][0], 1) if att[n][0] else None for n in sorted(att)], "color": "primary"}]}
    attempt_n = [att[n][0] for n in sorted(att)]
    # producer hour & prospect hour pickup rate
    ph, pr_ = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for a in dials:
        ph[a.local_hour][0] += 1
        ph[a.local_hour][1] += a.pickup
        if a.prospect_hour is not None:
            pr_[a.prospect_hour][0] += 1
            pr_[a.prospect_hour][1] += a.pickup
    hrs = sorted(set(ph) | set(pr_))
    hour_chart = {"type": "line", "percent": True, "max100": False, "labels": [f"{(h % 12) or 12}{'a' if h < 12 else 'p'}" for h in hrs],
                  "datasets": [{"label": "Your local hour", "data": [round(ph[h][1] * 100 / ph[h][0], 1) if ph[h][0] >= 5 else None for h in hrs], "color": "primary"},
                               {"label": "Prospect’s local hour", "data": [round(pr_[h][1] * 100 / pr_[h][0], 1) if pr_[h][0] >= 5 else None for h in hrs], "color": "accent"}]}
    best_hour = max(((h, ph[h][1] / ph[h][0]) for h in ph if ph[h][0] >= 20), key=lambda x: x[1], default=None)
    # freshness & days since acquisition
    fresh, age = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for a in dials:
        if a.lead:
            fresh[(a.lead.freshness or "unknown").title()][0] += 1
            fresh[(a.lead.freshness or "unknown").title()][1] += a.pickup
            days = (K._local_date(d, a.at) - a.lead.acquired_date).days
            b = "0–7 days" if days <= 7 else "8–30 days" if days <= 30 else "31–90 days" if days <= 90 else "91+ days"
            age[b][0] += 1
            age[b][1] += a.pickup
    # unused prime hours per week (last 4 full weeks)
    from ..services import forecast as FC
    wk = _weeks(5)[:4]
    avail = sum(FC.working_days(a, b, s.working_days, s.holidays) for a, b in wk) * DL.prime_hours_per_day(s.windows)
    wh = window_hours(d, wk[0][0], wk[-1][1])
    used = sum(float(v) for kk_, v in wh.items() if any(w["key"] == kk_ and w.get("prime") for w in s.windows))
    unused = max(0.0, avail - used) / 4
    return render_template("activity/intelligence.html", subtabs=_tabs(), preset=preset, f=f, opts=fo, presets=PRESETS,
                           heat=heat, hours=hours_used, vmax=vmax, metric=metric, lead_types=lead_types, vendors=vendors,
                           batches=batches, windows=windows, cb_profit=cb_profit, attempt_chart=attempt_chart,
                           attempt_n=attempt_n, hour_chart=hour_chart, best_hour=best_hour, fresh=dict(fresh),
                           age=dict(age), unused=unused, prime_avail_week=avail / 4, prime_used_week=used / 4)


def window_hours(d, start, end):
    return K.window_hours(d, K.Filters(start=start, end=end))


# ================================================================ planner
@bp.route("/planner")
def planner():
    d = _data()
    s = _settings()
    channel = _int("channel")
    basis = request.args.get("basis", "submitted")
    if basis not in ("submitted", "issued", "paid"):
        basis = "submitted"
    from ..services import dashboard as DB
    g = DB.goal_for(uid(), local_today().replace(day=1))
    default_t = {"submitted": g.submitted_ap, "issued": g.issued_ap, "paid": g.paid_ap}[basis] if g else 20000
    try:
        target = D(request.args.get("target") or default_t or 20000)
    except ValueError:
        target = D(20000)
    overrides = {k: request.args.get(k) for k in PL.DEFAULTS}
    a, src = _assumptions(d, channel, overrides)
    sc = PL.scenarios(target, a, basis)
    from ..services import forecast as FC
    today = local_today()
    first, last = FC.month_bounds(today)
    wd_total = FC.working_days(first, last, s.working_days, s.holidays)
    wd_left = FC.working_days(today, last, s.working_days, s.holidays)
    prime_month = D(str(DL.prime_hours_per_day(s.windows))) * wd_total
    dial_hours_avail = D(request.args.get("dial_hours") or (D(str(DL.prime_hours_per_day(s.windows))) * wd_total))
    kt = K.compute(d, K.Filters(start=today, end=today))
    plan = _daily_plan(d, kt)
    return render_template("activity/planner.html", subtabs=_tabs(), sc=sc, a=a, src=src, labels=PL.LABELS, target=target,
                           basis=basis, channel=channel, channels=lookup_choices("lead_channel", "All lead types"),
                           wd_total=wd_total, wd_left=wd_left, prime_month=prime_month, dial_hours_avail=dial_hours_avail,
                           plan=plan, presets=[20000, 25000, 30000, 40000, 50000], s=s)


# ================================================================ sessions
@bp.route("/sessions")
def sessions():
    rows = WorkSession.query.filter_by(user_id=uid()).order_by(WorkSession.started_at.desc()).limit(100).all()
    now = utcnow()
    s = _settings()
    data = []
    for w in rows:
        by = DL.seconds_by_activity(w, now)
        win = defaultdict(float)
        for seg in w.segments:
            if seg.activity == "dialing":
                for k_, v in DL.split_by_window(seg.start, seg.end or now, user_tz(), s.windows).items():
                    win[k_] += v
        data.append((w, by, win))
    return render_template("activity/sessions.html", subtabs=_tabs(), data=data, windows=s.windows + [DL.OTHER],
                           channels=lookup_choices("lead_channel", "—"), vendors=choices(LeadVendor),
                           batches=choices(LeadBatch, order=LeadBatch.purchase_date.desc()), campaigns=choices(Campaign),
                           activities=ACTIVITIES + [("break", "Break")])


@bp.post("/sessions/new")
def session_new():
    """Manual historical session: one or more consecutive segments."""
    try:
        start = to_utc_naive(datetime.fromisoformat(request.form["start"]))
    except (KeyError, ValueError):
        flash("Enter the session start.", "danger")
        return redirect(url_for("activity.sessions"))
    attrs = {}
    for key, model in (("channel_id", Lookup), ("vendor_id", LeadVendor), ("batch_id", LeadBatch), ("campaign_id", Campaign)):
        v = request.form.get(key)
        attrs[key] = owned(model, int(v)).id if v and v.isdigit() else None
    w = WorkSession(user_id=uid(), started_at=start, status="ended", is_manual=True,
                    note=(request.form.get("note") or "")[:255] or None)
    db.session.add(w)
    cur = start
    total = 0
    for act in ("dialing", "presentation", "admin", "break"):
        try:
            mins = int(request.form.get(f"{act}_minutes") or 0)
        except ValueError:
            mins = 0
        if mins < 0 or mins > 16 * 60:
            flash("Minutes must be between 0 and 960.", "danger")
            db.session.rollback()
            return redirect(url_for("activity.sessions"))
        if mins:
            db.session.add(SessionSegment(session=w, start=cur, end=cur + timedelta(minutes=mins), activity=act, **attrs))
            cur += timedelta(minutes=mins)
            total += mins if act != "break" else 0
    if cur == start:
        db.session.rollback()
        flash("Add at least one block of minutes.", "warning")
        return redirect(url_for("activity.sessions"))
    w.ended_at, w.minutes = cur, total
    audit.log("create", "work_session", None, {"manual": True, "minutes": total})
    db.session.commit()
    flash("Session added.", "success")
    return redirect(url_for("activity.sessions"))


@bp.post("/segments/<int:seg_id>")
def segment_edit(seg_id):
    seg = db.session.get(SessionSegment, seg_id)
    if not seg or seg.session.user_id != uid():
        abort(404)
    if request.form.get("delete"):
        sess = seg.session
        db.session.delete(seg)
        db.session.flush()
        if not sess.segments:
            db.session.delete(sess)
    else:
        try:
            st = to_utc_naive(datetime.fromisoformat(request.form["start"]))
            en = to_utc_naive(datetime.fromisoformat(request.form["end"])) if request.form.get("end") else None
            if en and en <= st:
                raise ValueError
        except (KeyError, ValueError):
            flash("Segment end must be after its start.", "danger")
            return redirect(url_for("activity.sessions"))
        before = {"start": str(seg.start), "end": str(seg.end), "activity": seg.activity}
        seg.start, seg.end = st, en if en else seg.end
        if request.form.get("activity") in dict(ACTIVITIES + [("break", "Break")]):
            seg.activity = request.form["activity"]
        for key, model in (("channel_id", Lookup), ("vendor_id", LeadVendor), ("batch_id", LeadBatch), ("campaign_id", Campaign)):
            v = request.form.get(key)
            setattr(seg, key, owned(model, int(v)).id if v and v.isdigit() else None)
        sess = seg.session
        if sess.status == "ended":
            sess.started_at = min(x.start for x in sess.segments)
            sess.ended_at = max((x.end for x in sess.segments if x.end), default=sess.ended_at)
            sess.minutes = int(DL.active_seconds(sess) // 60)
        audit.log("correct", "session_segment", seg.id, before)
    db.session.commit()
    flash("Session corrected.", "success")
    return redirect(url_for("activity.sessions"))


# ================================================================ aggregate daily entry
@bp.route("/daily", methods=["GET", "POST"])
def daily():
    today = local_today()
    try:
        day = date.fromisoformat(request.values.get("date", today.isoformat()))
    except ValueError:
        day = today
    rec = DailyActivity.query.filter_by(user_id=uid(), date=day).first()
    if request.method == "POST":
        rec = rec or ops.activity_day(uid(), day)
        try:
            for k_, _ in ACTIVITY_FIELDS:
                v = int(request.form.get(k_) or 0)
                if not 0 <= v <= 5000:
                    raise ValueError
                setattr(rec, k_, v)
            for k_, _ in HOUR_FIELDS:
                v = D(request.form.get(k_) or 0)
                if not 0 <= v <= 24:
                    raise ValueError
                setattr(rec, k_, v)
        except (ValueError, ArithmeticError):
            db.session.rollback()
            flash("Counts must be whole numbers ≥ 0 and hours between 0 and 24.", "danger")
            return redirect(url_for("activity.daily", date=day.isoformat()))
        rec.notes = (request.form.get("notes") or "")[:255] or None
        audit.log("update", "daily_aggregate", rec.id, {"date": day.isoformat()})
        db.session.commit()
        flash(f"Aggregate entry for {day:%b %d} saved.", "success")
        return redirect(url_for("activity.daily", date=day.isoformat()))
    d = _data()
    ev = K.compute(d, K.Filters(start=day, end=day))
    recent = DailyActivity.query.filter_by(user_id=uid()).order_by(DailyActivity.date.desc()).limit(14).all()
    return render_template("activity/daily.html", subtabs=_tabs(), day=day, rec=rec, fields=ACTIVITY_FIELDS, hours=HOUR_FIELDS,
                           ev=ev, recent=recent)


# ================================================================ benchmarks, windows, planner settings
@bp.route("/benchmarks", methods=["GET", "POST"])
def benchmarks():
    s = _settings()
    if request.method == "POST":
        which = request.form.get("form")
        if which == "seed":
            seed_benchmarks(uid())
            db.session.commit()
            flash("Default reference benchmarks added.", "success")
        elif which == "bench":
            kpi = request.form.get("kpi")
            scope = request.form.get("scope", "general")
            if kpi not in K.KPI_INDEX or scope not in ("general", "channel", "vendor", "method"):
                abort(400)
            sid = 0
            if scope != "general":
                v = request.form.get("scope_id")
                if not v or not v.isdigit():
                    flash("Choose which lead type, vendor or method this benchmark applies to.", "danger")
                    return redirect(url_for("activity.benchmarks"))
                sid = owned(LeadVendor if scope == "vendor" else Lookup, int(v)).id
            b = Benchmark.query.filter_by(user_id=uid(), kpi=kpi, scope=scope, scope_id=sid).first() or \
                Benchmark(user_id=uid(), kpi=kpi, scope=scope, scope_id=sid)
            try:
                for f_ in ("min_value", "target_low", "target_high", "stretch"):
                    v = request.form.get(f_, "").strip()
                    setattr(b, f_, D(v) if v else None)
            except ValueError:
                flash("Benchmark values must be numbers.", "danger")
                return redirect(url_for("activity.benchmarks"))
            if b.target_low is not None and b.target_high is not None and b.target_low > b.target_high:
                flash("Target range low must not exceed high.", "danger")
                return redirect(url_for("activity.benchmarks"))
            b.source = (request.form.get("source") or "Producer-supplied")[:120]
            b.notes = (request.form.get("notes") or "")[:255] or None
            try:
                b.established = date.fromisoformat(request.form["established"]) if request.form.get("established") else date.today()
            except ValueError:
                b.established = date.today()
            db.session.add(b)
            audit.log("save", "benchmark", None, {"kpi": kpi, "scope": scope})
            db.session.commit()
            flash("Benchmark saved.", "success")
        elif which == "delete":
            b = owned(Benchmark, int(request.form.get("id", 0)))
            db.session.delete(b)
            db.session.commit()
            flash("Benchmark removed.", "success")
        elif which == "windows":
            ws = []
            for i, base in enumerate(DL.DEFAULT_WINDOWS):
                ws.append({"key": base["key"], "label": (request.form.get(f"label_{i}") or base["label"])[:40],
                           "start": request.form.get(f"start_{i}", base["start"]), "end": request.form.get(f"end_{i}", base["end"]),
                           "prime": bool(request.form.get(f"prime_{i}"))})
            errs = DL.validate_windows(ws)
            if errs:
                flash("; ".join(errs), "danger")
            else:
                s.windows_json = json.dumps(ws)
                db.session.commit()
                flash("Dialing windows saved. They apply to events logged from now on and to hour reporting.", "success")
        elif which == "planner":
            try:
                p = {"weekday_weight": float(request.form.get("weekday_weight") or 1),
                     "weekend_weight": float(request.form.get("weekend_weight") or 0.5),
                     "daily_dials": int(request.form.get("daily_dials") or 300), "lead_type_goals": {}}
                for lk in ops.lookups(uid(), "lead_channel"):
                    v = request.form.get(f"ltg_{lk.id}", "").strip()
                    if v:
                        p["lead_type_goals"][str(lk.id)] = float(D(v))
                if not (0 <= p["weekend_weight"] <= 3 and 0 < p["weekday_weight"] <= 3 and 0 <= p["daily_dials"] <= 5000):
                    raise ValueError
            except (ValueError, ArithmeticError):
                flash("Enter valid planner settings.", "danger")
                return redirect(url_for("activity.benchmarks"))
            s.planner_json = json.dumps(p)
            db.session.commit()
            flash("Planner settings saved.", "success")
        return redirect(url_for("activity.benchmarks"))
    rows = Benchmark.query.filter_by(user_id=uid()).order_by(Benchmark.kpi, Benchmark.scope).all()
    names = {("channel", l.id): l.name for l in ops.lookups(uid(), "lead_channel", False)}
    names.update({("method", l.id): l.name for l in ops.lookups(uid(), "acq_method", False)})
    names.update({("vendor", v.id): v.name for v in LeadVendor.query.filter_by(user_id=uid())})
    return render_template("activity/benchmarks.html", subtabs=_tabs(), rows=rows, names=names, kpis=K.KPIS,
                           channels=ops.lookups(uid(), "lead_channel"), vendors=LeadVendor.query.filter_by(user_id=uid()).all(),
                           methods=ops.lookups(uid(), "acq_method"), windows=s.windows, planner=s.planner,
                           prime_per_day=DL.prime_hours_per_day(s.windows), tz=s.timezone)
