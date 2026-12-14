"""Objective chargeback-risk flags. Only policy and payment facts are used — never age,
health, disability or any other personal characteristic."""
from datetime import date, timedelta

from ..money import D
from . import ledger as L

FLAG_INFO = {
    "first_premium": ("First premium not collected", "high"),
    "failed_payment": ("Failed premium payment", "high"),
    "overdue": ("Payment overdue", "high"),
    "pending_lapse": ("Pending lapse notice", "high"),
    "recent": ("Recently issued", "low"),
    "large_unearned": ("Large unearned advance", "medium"),
    "missed_followup": ("Missed scheduled follow-up", "medium"),
}
WEIGHT = {"high": 3, "medium": 2, "low": 1}


def flags_for(policy, money, settings_risk, overdue_task_policy_ids, today: date):
    out = []
    if policy.status in L.TERMINATED or policy.status in ("declined", "withdrawn", "pending", "approved"):
        return out
    eff = policy.effective_date or policy.issue_date
    unpaid_days = int(settings_risk.get("unpaid_days", 15))
    if policy.issue_date and not policy.first_payment_date and eff and today > eff + timedelta(days=unpaid_days):
        out.append(("first_premium", f"Issued {policy.issue_date:%b %d} but no first premium recorded "
                                     f"{(today - eff).days} days after the effective date."))
    failed = [p for p in policy.payments if p.status == "failed"]
    if failed:
        last = max(failed, key=lambda p: p.due_date or p.created_at.date())
        later_paid = any(p.status == "paid" and p.paid_date and last.due_date and p.paid_date > last.due_date
                         for p in policy.payments)
        if not later_paid:
            out.append(("failed_payment", f"Premium due {last.due_date:%b %d} failed and no later payment is recorded."
                        if last.due_date else "A premium payment failed and no later payment is recorded."))
    if policy.status == "overdue":
        out.append(("overdue", "Policy status is Payment overdue."))
    if policy.status == "pending_lapse":
        out.append(("pending_lapse", "Carrier pending-lapse notice recorded."))
    recent = int(settings_risk.get("recent_days", 90))
    if policy.issue_date and (today - policy.issue_date).days <= recent:
        out.append(("recent", f"Issued {(today - policy.issue_date).days} days ago (within {recent} days); "
                              "early months carry the most chargeback risk."))
    threshold = D(settings_risk.get("large_unearned", "500"))
    if money.unearned >= threshold and money.unearned > 0:
        out.append(("large_unearned", f"${money.unearned:,.2f} of the advance is still unearned "
                                      f"(threshold ${threshold:,.0f})."))
    if policy.id in overdue_task_policy_ids:
        out.append(("missed_followup", "A follow-up task for this policy is overdue."))
    return out


def level(flags):
    if not flags:
        return None
    return max((FLAG_INFO[f][1] for f, _ in flags), key=lambda s: WEIGHT[s])
