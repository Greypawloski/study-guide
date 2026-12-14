"""Policy-level commission state built from the policy's terms snapshot, premium payments,
commission transactions and chargeback transactions."""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..money import D, ZERO, q2
from . import finance as F

GROSS_KINDS = {"advance", "as_earned", "deferred", "renewal", "adjustment", "correction"}
TERMINATED = {"lapsed", "cancelled", "death_claim"}
NOT_ISSUED = {"pending", "approved", "declined", "withdrawn"}


def months_paid(policy, asof: date) -> Decimal:
    total = ZERO
    for p in policy.payments:
        if p.status == "paid" and p.paid_date and p.paid_date <= asof:
            total += D(p.months_covered)
    return total


def termination_date(policy):
    if policy.status not in TERMINATED:
        return None
    return policy.lapse_date or policy.cancel_date or _last_status_date(policy)


def _last_status_date(policy):
    for h in reversed(policy.history or []):
        if h.status == policy.status:
            return h.effective_date
    return None


def policy_month(policy, on: date) -> int:
    start = policy.effective_date or policy.issue_date
    if not start or not on:
        return 0
    return F.months_between(start, on) + 1


@dataclass
class PolicyMoney:
    ap: Decimal
    cp: Decimal
    fyc: Decimal
    advance: Decimal
    deferred_total: Decimal
    months_paid: Decimal
    earned: Decimal
    advance_received: Decimal
    gross_paid: Decimal
    renewal_paid: Decimal
    deductions: Decimal
    chargebacks: Decimal
    net_cash: Decimal
    expected_to_date: Decimal
    variance: Decimal
    unearned: Decimal
    pending_chargeback: Decimal
    exposure: Decimal
    deferred_remaining: Decimal
    in_chargeback_period: bool
    placed: bool
    issued: bool
    terminated: bool
    recon_status: str


def policy_money(policy, asof: date | None = None) -> PolicyMoney:
    asof = asof or date.today()
    t = F.Terms.from_obj(policy)
    cp = D(policy.commissionable_premium)
    issued = policy.status not in NOT_ISSUED and policy.issue_date is not None
    placed = issued and policy.first_payment_date is not None and policy.first_payment_date <= asof
    mp = months_paid(policy, asof)
    fyc = F.first_year_commission(cp, t) if issued else ZERO
    adv = F.advance_amount(cp, t) if issued else ZERO

    adv_recv = gross = renewal = ded = ZERO
    for c in policy.commissions:
        if c.txn_date > asof:
            continue
        if c.kind == "deduction":
            ded += -D(c.amount) if D(c.amount) < 0 else D(c.amount)
        elif c.kind in GROSS_KINDS:
            gross += D(c.amount)
            if c.kind == "advance":
                adv_recv += D(c.amount)
            if c.kind == "renewal":
                renewal += D(c.amount)
    cb = sum((c.signed for c in policy.chargebacks if c.txn_date <= asof), ZERO)

    earned = F.total_earned(cp, t, mp) if placed else ZERO
    # Expected commission paid to date (honours the carrier payment delay)
    mp_delayed = months_paid(policy, asof - timedelta(days=t.payment_delay_days))
    expected = ZERO
    if placed and policy.first_payment_date + timedelta(days=t.payment_delay_days) <= asof:
        expected += adv
    if placed:
        expected += F.deferred_earned(cp, t, mp_delayed) + F.renewal_earned(cp, t, mp_delayed)

    terminated = policy.status in TERMINATED
    term_date = termination_date(policy)
    month_now = policy_month(policy, term_date if terminated and term_date else asof)
    in_period = issued and 0 < month_now <= t.chargeback_months
    basis = adv_recv if adv_recv > 0 else (adv if placed else ZERO)

    unearned = pending_cb = ZERO
    if placed and not terminated and in_period:
        unearned = F.unearned_advance(cp, t, mp, advance_basis=basis)
    if terminated and basis > 0 and term_date:
        due = F.chargeback_due(cp, t, mp, month_now, advance_basis=basis)
        expected -= due  # the carrier will claw this back
        pending_cb = max(ZERO, q2(due - cb))
        unearned = ZERO
    deferred_remaining = max(ZERO, F.deferred_total(cp, t) - F.deferred_earned(cp, t, mp)) if (placed and not terminated) else ZERO

    net_cash = q2(gross - ded - cb)
    variance = q2(gross - cb - expected)
    if not issued:
        status = "n/a"
    elif placed and gross == 0 and expected > 0:
        status = "missing"
    elif abs(variance) < Decimal("1.00"):
        status = "matched"
    elif variance < 0:
        status = "underpaid"
    else:
        status = "overpaid"

    return PolicyMoney(
        ap=D(policy.annual_premium), cp=cp, fyc=fyc, advance=adv, deferred_total=fyc - adv,
        months_paid=mp, earned=earned, advance_received=adv_recv, gross_paid=q2(gross),
        renewal_paid=q2(renewal), deductions=q2(ded), chargebacks=q2(cb), net_cash=net_cash,
        expected_to_date=q2(expected), variance=variance, unearned=unearned,
        pending_chargeback=pending_cb, exposure=q2(unearned + pending_cb),
        deferred_remaining=q2(deferred_remaining), in_chargeback_period=in_period,
        placed=placed, issued=issued, terminated=terminated, recon_status=status,
    )


def portfolio(policies, asof=None):
    """Aggregate commission categories across policies."""
    asof = asof or date.today()
    out = {k: ZERO for k in (
        "potential", "projected", "gross_paid", "advance_received", "earned", "unearned",
        "pending_chargeback", "exposure", "deferred_remaining", "renewal_paid", "chargebacks",
        "deductions", "net_cash", "expected_to_date", "variance")}
    rows = []
    for p in policies:
        m = policy_money(p, asof)
        rows.append((p, m))
        t = F.Terms.from_obj(p)
        if p.status not in ("declined", "withdrawn"):
            out["potential"] += F.first_year_commission(p.commissionable_premium, t)
        if m.issued:
            out["projected"] += m.earned if m.terminated else m.fyc
        for k in ("gross_paid", "advance_received", "earned", "unearned", "pending_chargeback", "exposure",
                  "deferred_remaining", "renewal_paid", "chargebacks", "deductions", "net_cash",
                  "expected_to_date", "variance"):
            out[k] += getattr(m, k)
    return {k: q2(v) for k, v in out.items()}, rows
