from decimal import Decimal as D

import pytest

from producer_iq.money import safe_div, pct, q2
from producer_iq.services import finance as F


def terms(**kw):
    return F.Terms(**kw)


@pytest.mark.parametrize("freq,ppy,expected", [("monthly", None, "1200.00"), ("quarterly", None, "400.00"),
                                                ("semiannual", None, "200.00"), ("annual", None, "100.00"),
                                                ("custom", 26, "2600.00")])
def test_annualized_premium(freq, ppy, expected):
    assert F.annualize(D("100"), freq, ppy) == D(expected)


def test_annualize_rejects_bad_custom():
    with pytest.raises(ValueError):
        F.annualize(100, "custom", 0)


def test_commissionable_premium_pct_and_override():
    assert F.commissionable_premium(D("1200"), 90) == D("1080.00")
    assert F.commissionable_premium(D("1200"), 90, override=D("1000")) == D("1000.00")


def test_spec_example_commission_split():
    t = terms(fy_rate=D(100), advance_pct=D(75), advance_months=9, earning_months=12)
    cp = F.commissionable_premium(F.annualize(D("100"), "monthly"))
    assert cp == D("1200.00")
    assert F.first_year_commission(cp, t) == D("1200.00")
    assert F.advance_amount(cp, t) == D("900.00")
    assert F.deferred_total(cp, t) == D("300.00")


def test_vesting_and_unearned_advance():
    t = terms()
    cp = D("1200")
    assert F.earned_first_year(cp, t, 0) == D("0.00")
    assert F.earned_first_year(cp, t, 3) == D("300.00")
    assert F.earned_first_year(cp, t, 15) == D("1200.00")  # capped
    assert F.unearned_advance(cp, t, 0) == D("900.00")
    assert F.unearned_advance(cp, t, 3) == D("600.00")
    assert F.unearned_advance(cp, t, 9) == D("0.00")
    assert F.unearned_advance(cp, t, 4, advance_basis=D("450")) == D("250.00")  # partial advance


def test_deferred_commission_months_10_to_12():
    t = terms()
    cp = D("1200")
    assert F.deferred_earned(cp, t, 9) == D("0.00")
    assert F.deferred_earned(cp, t, 10) == D("100.00")
    assert F.deferred_earned(cp, t, 12) == D("300.00")
    assert F.deferred_earned(cp, t, 14) == D("300.00")


def test_chargeback_prorata_and_table_and_period():
    cp = D("1200")
    t = terms()
    assert F.chargeback_due(cp, t, months_paid=3, policy_month_at_termination=4) == D("600.00")
    assert F.chargeback_due(cp, t, months_paid=12, policy_month_at_termination=14) == D("0")
    tt = terms(chargeback_method="table", chargeback_table=[[6, "100"], [9, "50"], [12, "25"]])
    assert F.chargeback_due(cp, tt, 2, 3) == D("900.00")
    assert F.chargeback_due(cp, tt, 7, 8) == D("450.00")
    assert F.chargeback_due(cp, tt, 11, 12) == D("225.00")


def test_renewals_and_deductions():
    t = terms(renewal_rate=D(5), renewal_years=2)
    assert F.renewal_earned(D("1200"), t, 12) == D("0.00")
    assert F.renewal_earned(D("1200"), t, 18) == D("30.00")
    assert F.deduction(D("900"), terms(deduction_pct=D(2))) == D("18.00")


def test_terms_validation():
    assert terms(advance_months=13).validate()
    assert terms(advance_pct=D(75), advance_months=0).validate()
    assert not terms().validate()


def test_zero_denominators():
    assert safe_div(5, 0) is None and pct(1, 0) is None
    assert q2("1.005") == D("1.01")  # half-up, no float drift


def test_scenario_exposure():
    assert F.scenario_exposure(D("10000"), 15) == D("1500.00")
