"""Follow-up task generation. Idempotent: each automatic task has a unique ``auto_key`` so
re-running never duplicates. Nothing here contacts anyone — tasks are reminders only."""
from datetime import date, timedelta

from ..extensions import db
from ..models import Appointment, Lead, Policy, Task

DEFAULT_RULES = {
    "new_lead": {"label": "Call new lead", "days": 0, "priority": 1, "enabled": True},
    "unanswered": {"label": "Retry — no answer", "days": 1, "priority": 2, "enabled": True},
    "appointment": {"label": "Confirm appointment", "days": -1, "priority": 1, "enabled": True},
    "pending_app": {"label": "Check pending application", "days": 7, "priority": 2, "enabled": True},
    "issued": {"label": "Policy delivery / welcome call", "days": 2, "priority": 2, "enabled": True},
    "first_premium": {"label": "Verify first premium", "days": 3, "priority": 1, "enabled": True},
    "checkin_7": {"label": "7-day client check-in", "days": 7, "priority": 2, "enabled": True},
    "checkin_30": {"label": "30-day client check-in", "days": 30, "priority": 2, "enabled": True},
    "checkin_60": {"label": "60-day client check-in", "days": 60, "priority": 3, "enabled": True},
    "checkin_90": {"label": "90-day client check-in", "days": 90, "priority": 3, "enabled": True},
    "annual_review": {"label": "Annual policy review", "days": 335, "priority": 3, "enabled": True},
    "failed_payment": {"label": "Failed premium — contact client", "days": 0, "priority": 1, "enabled": True},
    "pending_lapse": {"label": "Pending lapse — contact client", "days": 0, "priority": 1, "enabled": True},
}
PROSPECTING = {"new_lead", "unanswered"}


def _ensure(user_id, rules, rule, key, base: date, lead=None, policy=None, demo=False, extra=""):
    r = rules.get(rule)
    if not r or not r.get("enabled") or base is None:
        return None
    if rule in PROSPECTING and lead is not None and lead.dnc:
        return None
    auto_key = f"{rule}:{key}"
    if Task.query.filter_by(user_id=user_id, auto_key=auto_key).first():
        return None
    who = lead.name if lead else (policy.lead.name if policy and policy.lead else "")
    t = Task(user_id=user_id, auto_key=auto_key, kind=rule, title=f"{r['label']}{(' — ' + who) if who else ''}{extra}",
             due_date=base + timedelta(days=int(r["days"])), priority=int(r["priority"]),
             lead_id=lead.id if lead else (policy.lead_id if policy else None),
             policy_id=policy.id if policy else None, is_demo=demo)
    db.session.add(t)
    return t


def on_lead_created(lead, rules):
    return _ensure(lead.user_id, rules, "new_lead", f"lead{lead.id}", lead.acquired_date, lead=lead, demo=lead.is_demo)


def on_no_answer(lead, rules, when: date, attempt_no: int):
    return _ensure(lead.user_id, rules, "unanswered", f"lead{lead.id}:a{attempt_no}", when, lead=lead, demo=lead.is_demo)


def on_appointment(appt: Appointment, rules):
    return _ensure(appt.user_id, rules, "appointment", f"appt{appt.id}", appt.scheduled_at.date(),
                   lead=appt.lead, demo=appt.is_demo)


def on_application(policy: Policy, rules):
    return _ensure(policy.user_id, rules, "pending_app", f"pol{policy.id}", policy.app_date, policy=policy,
                   demo=policy.is_demo)


def on_issued(policy: Policy, rules):
    made = []
    eff = policy.effective_date or policy.issue_date
    for rule, base in (("issued", policy.issue_date), ("first_premium", eff), ("checkin_7", policy.issue_date),
                       ("checkin_30", policy.issue_date), ("checkin_60", policy.issue_date),
                       ("checkin_90", policy.issue_date), ("annual_review", policy.issue_date)):
        if rule == "first_premium" and policy.first_payment_date:
            continue
        made.append(_ensure(policy.user_id, rules, rule, f"pol{policy.id}", base, policy=policy, demo=policy.is_demo))
    return [m for m in made if m]


def on_failed_payment(policy, payment, rules):
    return _ensure(policy.user_id, rules, "failed_payment", f"pay{payment.id}", payment.due_date or date.today(),
                   policy=policy, demo=policy.is_demo)


def on_status(policy, status, when: date, rules):
    if status == "pending_lapse":
        return _ensure(policy.user_id, rules, "pending_lapse", f"pol{policy.id}:{when.isoformat()}", when,
                       policy=policy, demo=policy.is_demo)
    return None


def close_auto(policy_or_lead_filter, kinds):
    """Mark open automatic tasks of given kinds as skipped (e.g. first-premium once paid)."""
    q = Task.query.filter(Task.status == "open", Task.kind.in_(kinds)).filter(policy_or_lead_filter)
    for t in q.all():
        t.status = "skipped"


def sync_all(user_id, rules, today: date):
    """Backfill tasks for existing records (safe to run repeatedly)."""
    n = 0
    for l in Lead.query.filter_by(user_id=user_id, status="new", dnc=False).all():
        if l.acquired_date >= today - timedelta(days=30):
            n += bool(on_lead_created(l, rules))
    for a in Appointment.query.filter(Appointment.user_id == user_id, Appointment.status == "scheduled",
                                      Appointment.scheduled_at >= today - timedelta(days=1)).all():
        n += bool(on_appointment(a, rules))
    for p in Policy.query.filter(Policy.user_id == user_id).all():
        if p.status in ("pending", "approved") and p.app_date:
            n += bool(on_application(p, rules))
        if p.issue_date and p.status not in ("declined", "withdrawn", "pending", "approved"):
            if p.issue_date >= today - timedelta(days=400):
                n += len(on_issued(p, rules))
        if p.status == "pending_lapse":
            n += bool(on_status(p, "pending_lapse", today, rules))
    return n
