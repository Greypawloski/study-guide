"""JSON endpoints used by the front end. CSRF is enforced via the X-CSRFToken header."""
from datetime import datetime, timedelta

from flask import jsonify, request
from flask_login import current_user

from .. import local_today, to_utc_naive
from ..extensions import db
from ..models import STAGE_LABELS, STAGE_ORDER, Lead
from ..services import audit, ops
from . import private_bp
from .common import owned

bp = private_bp("api", url_prefix="/api")

CONSENT_OK = {"express_written", "verbal", "inbound", "existing_client"}


@bp.post("/prefs")
def prefs():
    data = request.get_json(silent=True) or {}
    s = current_user.settings
    if data.get("theme") in ("light", "dark"):
        s.theme = data["theme"]
    if "sidebar_collapsed" in data:
        s.sidebar_collapsed = bool(data["sidebar_collapsed"])
    for k in ("analytics_dimension", "leads_view"):
        if k in data and isinstance(data[k], str) and len(data[k]) < 40:
            s.set_pref(k, data[k])
    db.session.commit()
    return jsonify(ok=True)


def lead_json(l):
    return {"id": l.id, "code": l.code, "name": l.name, "phone": l.phone or "", "stage": STAGE_LABELS.get(l.status, l.status),
            "dnc": l.dnc, "consent_ok": l.contact_permission in CONSENT_OK}


@bp.get("/leads/search")
def lead_search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify(results=[])
    like = f"%{q}%"
    digits = "".join(ch for ch in q if ch.isdigit())
    conds = [Lead.first_name.ilike(like), Lead.last_name.ilike(like), Lead.code.ilike(like),
             (Lead.first_name + " " + Lead.last_name).ilike(like)]
    if len(digits) >= 3:
        conds.append(Lead.phone_norm.like(f"%{digits}%"))
    rows = (Lead.query.filter(Lead.user_id == current_user.id, db.or_(*conds))
            .order_by(Lead.updated_at.desc()).limit(12).all())
    return jsonify(results=[lead_json(l) for l in rows])


@bp.post("/quicklog")
def quicklog():
    data = request.get_json(silent=True) or {}
    try:
        lead = owned(Lead, int(data.get("lead_id")))
    except (TypeError, ValueError):
        return jsonify(error="Choose a lead."), 400
    outcome = data.get("outcome")
    if outcome not in dict(ops.OUTCOMES):
        return jsonify(error="Choose an outcome."), 400
    if lead.dnc:
        return jsonify(error="This lead is flagged Do Not Contact."), 400
    if lead.contact_permission not in CONSENT_OK and not data.get("consent_ok") and outcome != "dnc_request":
        return jsonify(error="Confirm you verified consent and applicable rules before contacting this lead."), 400
    note = (data.get("note") or "")[:2000] or None
    today = local_today()
    follow = None
    if str(data.get("follow_days") or "").isdigit():
        follow = today + timedelta(days=int(data["follow_days"]))
    rules = current_user.settings.task_rules
    ops.log_attempt(lead, outcome, rules, notes=note, followup=follow, local_today=today)
    msg = f"Logged for {lead.name}."
    if outcome == "appt_set" and data.get("appt_at"):
        try:
            when = to_utc_naive(datetime.fromisoformat(data["appt_at"]))
            kind = data.get("appt_kind") if data.get("appt_kind") in ("in_person", "phone", "video") else "in_person"
            ops.schedule_appointment(lead, when, kind, rules)
            msg += " Appointment scheduled."
        except ValueError:
            return jsonify(error="Appointment time is invalid."), 400
    if follow:
        from ..models import Task
        db.session.add(Task(user_id=lead.user_id, lead_id=lead.id, title=f"Follow up — {lead.name}", kind="followup",
                            due_date=follow, priority=2))
    audit.log("contact_attempt", "lead", lead.id, {"outcome": outcome})
    db.session.commit()
    return jsonify(ok=True, message=msg, lead=lead_json(lead))


@bp.post("/pipeline/move")
def pipeline_move():
    data = request.get_json(silent=True) or {}
    try:
        lead = owned(Lead, int(data.get("lead_id")))
    except (TypeError, ValueError):
        return jsonify(error="Unknown lead."), 400
    stage = data.get("stage")
    if stage not in STAGE_ORDER:
        return jsonify(error="Unknown stage."), 400
    reason = data.get("reason_id")
    reason_id = int(reason) if str(reason or "").isdigit() else None
    before = lead.status
    if ops.move_stage(lead, stage, reason_id=reason_id):
        audit.log("stage_move", "lead", lead.id, {"from": before, "to": stage})
        db.session.commit()
    return jsonify(ok=True, stage=stage, label=STAGE_LABELS[stage])
