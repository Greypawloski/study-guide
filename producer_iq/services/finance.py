"""Pure premium & commission math. No database access here — everything is unit-testable.

Terminology (all amounts Decimal):
  AP   annualized premium = modal premium x payments per year
  CP   commissionable premium (AP x product commissionable %, or a policy override)
  FYC  first-year commission = CP x first-year rate
  Advance = FYC x advance %, covering policy months 1..advance_months
  Deferred = FYC - advance, paid as earned over months advance_months+1..earning_months
"""
import calendar
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..money import D, HUNDRED, ZERO, q2

FREQ_PPY = {"monthly": 12, "quarterly": 4, "semiannual": 2, "annual": 1}


def payments_per_year(frequency: str, custom_ppy=None) -> int:
    if frequency in FREQ_PPY:
        return FREQ_PPY[frequency]
    if frequency == "custom":
        n = int(custom_ppy or 0)
        if n < 1 or n > 365:
            raise ValueError("Custom schedules need 1-365 payments per year")
        return n
    raise ValueError(f"Unknown premium frequency: {frequency}")


def annualize(modal_premium, frequency: str, custom_ppy=None) -> Decimal:
    """Monthly x12, quarterly x4, semiannual x2, annual x1, custom x N."""
    return q2(D(modal_premium) * payments_per_year(frequency, custom_ppy))


def months_per_payment(frequency: str, custom_ppy=None) -> Decimal:
    return Decimal(12) / payments_per_year(frequency, custom_ppy)


def commissionable_premium(annual_premium, commissionable_pct=100, override=None) -> Decimal:
    if override is not None and override != "":
        return q2(override)
    return q2(D(annual_premium) * D(commissionable_pct) / HUNDRED)


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def months_between(start: date, end: date) -> int:
    """Whole months from start to end (policy month count)."""
    if end < start:
        return 0
    n = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        n -= 1
    return max(n, 0)


@dataclass
class Terms:
    fy_rate: Decimal = Decimal("100")
    advance_pct: Decimal = Decimal("75")
    advance_months: int = 9
    earning_months: int = 12
    renewal_rate: Decimal = Decimal("0")
    renewal_years: int = 0
    chargeback_months: int = 12
    chargeback_method: str = "prorata"
    chargeback_table: list = field(default_factory=list)  # [[through_month, pct_of_advance]]
    deduction_pct: Decimal = Decimal("0")
    payment_delay_days: int = 0

    @classmethod
    def from_obj(cls, o):
        table = o.chargeback_table
        if isinstance(table, str):
            try:
                table = json.loads(table or "[]")
            except ValueError:
                table = []
        return cls(
            fy_rate=D(o.fy_rate), advance_pct=D(o.advance_pct), advance_months=int(o.advance_months or 0),
            earning_months=int(o.earning_months or 12), renewal_rate=D(o.renewal_rate),
            renewal_years=int(o.renewal_years or 0), chargeback_months=int(o.chargeback_months or 0),
            chargeback_method=o.chargeback_method or "prorata", chargeback_table=table or [],
            deduction_pct=D(o.deduction_pct), payment_delay_days=int(o.payment_delay_days or 0),
        )

    def validate(self):
        errs = []
        if not (0 <= self.fy_rate <= 300):
            errs.append("First-year rate must be between 0% and 300%.")
        if not (0 <= self.advance_pct <= 100):
            errs.append("Advance % must be between 0% and 100%.")
        if self.earning_months < 1:
            errs.append("Earning months must be at least 1.")
        if not (0 <= self.advance_months <= self.earning_months):
            errs.append("Advance months must be between 0 and the earning months.")
        if self.advance_pct > 0 and self.advance_months == 0:
            errs.append("An advance needs at least one advance month.")
        if self.chargeback_method not in ("prorata", "table"):
            errs.append("Chargeback method must be pro-rata or table.")
        return errs


# ---------------------------------------------------------------- core amounts
def first_year_commission(cp, t: Terms) -> Decimal:
    return q2(D(cp) * t.fy_rate / HUNDRED)


def advance_amount(cp, t: Terms) -> Decimal:
    return q2(first_year_commission(cp, t) * t.advance_pct / HUNDRED)


def deferred_total(cp, t: Terms) -> Decimal:
    return first_year_commission(cp, t) - advance_amount(cp, t)


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def earned_first_year(cp, t: Terms, months_paid) -> Decimal:
    """FYC vests evenly across earning months as premium months are paid."""
    m = _clamp(D(months_paid), ZERO, D(t.earning_months))
    return q2(first_year_commission(cp, t) * m / t.earning_months)


def unearned_advance(cp, t: Terms, months_paid, advance_basis=None) -> Decimal:
    """Portion of the advance not yet earned by paid premium months.

    ``advance_basis`` lets callers use the advance actually received instead of the
    contractual amount (e.g. a partial advance).
    """
    adv = advance_amount(cp, t) if advance_basis is None else D(advance_basis)
    if t.advance_months <= 0 or adv <= 0:
        return ZERO
    remaining = _clamp(D(t.advance_months) - D(months_paid), ZERO, D(t.advance_months))
    return q2(adv * remaining / t.advance_months)


def deferred_earned(cp, t: Terms, months_paid) -> Decimal:
    """Deferred (non-advanced) commission earned so far — due as premiums are paid."""
    span = t.earning_months - t.advance_months
    if span <= 0:
        return ZERO
    beyond = _clamp(D(months_paid) - t.advance_months, ZERO, D(span))
    return q2(deferred_total(cp, t) * beyond / span)


def renewal_earned(cp, t: Terms, months_paid) -> Decimal:
    if t.renewal_rate <= 0 or t.renewal_years <= 0:
        return ZERO
    beyond = _clamp(D(months_paid) - t.earning_months, ZERO, D(12 * t.renewal_years))
    return q2(D(cp) * t.renewal_rate / HUNDRED * beyond / 12)


def total_earned(cp, t: Terms, months_paid) -> Decimal:
    return earned_first_year(cp, t, months_paid) + renewal_earned(cp, t, months_paid)


def chargeback_due(cp, t: Terms, months_paid, policy_month_at_termination, advance_basis=None) -> Decimal:
    """Chargeback owed when a policy terminates.

    pro-rata: the unearned advance.
    table:    advance x the percentage for the first row whose through-month >= termination month.
    Nothing is owed once the termination month is beyond the chargeback period.
    """
    if policy_month_at_termination > t.chargeback_months:
        return ZERO
    adv = advance_amount(cp, t) if advance_basis is None else D(advance_basis)
    if t.chargeback_method == "table" and t.chargeback_table:
        for through, pct_ in sorted(t.chargeback_table, key=lambda r: int(r[0])):
            if policy_month_at_termination <= int(through):
                return q2(adv * D(pct_) / HUNDRED)
        return ZERO
    return unearned_advance(cp, t, months_paid, advance_basis=adv)


def deduction(amount, t: Terms) -> Decimal:
    return q2(D(amount) * t.deduction_pct / HUNDRED)


def scenario_exposure(max_exposure, rate_pct) -> Decimal:
    return q2(D(max_exposure) * D(rate_pct) / HUNDRED)


RESERVE_SCENARIOS = {"conservative": Decimal("25"), "moderate": Decimal("15"), "aggressive": Decimal("7.5")}
SENSITIVITY_RATES = [5, 10, 15, 20, 25, 30]
