from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from producer_iq.extensions import db
from producer_iq.models import (CommissionTransaction, ChargebackTransaction, Expense, LeadBatch, Lookup, MailingRound,
                                Campaign)
from producer_iq.services import acquisition as ACQ
from producer_iq.services import forecast as FC
from producer_iq.services import funnel as FN
from producer_iq.services import ops
from producer_iq.services import persistency as P
from producer_iq.services import profitability as PR
from producer_iq.services.periods import change, prior, resolve, within

from conftest import carrier_product, issued_policy, lead, rules


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize("cat,method,medium,rnd,fresh,expected", [
    ("Mortgage protection", "Direct mail", "analog", 2, "fresh", "Second-chance mortgage protection mailer"),
    ("Mortgage protection", "Direct mail", "analog", 1, "fresh", "First-response mortgage protection mailer"),
    ("Mortgage protection", "Handwritten response card", None, 4, "fresh", "Third or subsequent mortgage protection mailer"),
    ("Mortgage protection", "Direct mail", "analog", 2, "aged", "Aged mortgage protection mailer"),
    ("Mortgage protection", "Direct mail", "analog", 2, "recycled", "Recycled mortgage protection lead"),
    ("Mortgage protection", "Facebook advertisement", "digital", None, "fresh", "Digital mortgage protection lead"),
    ("Mortgage protection", "Direct mail", "analog", None, "fresh", None),  # round unknown: never guessed
    ("Final expense", "Handwritten response card", "analog", None, None, "Traditional analog final expense lead"),
    ("Final expense", "Internet form", "digital", None, None, "Digital final expense lead"),
    ("Final expense", "Aged digital lead", "digital", None, "aged", "Aged final expense lead"),
    ("Final expense", "Agency-provided lead", "agency", None, None, "Agency-provided lead"),
    ("Referrals", "Organic referral", "referral", None, None, "Organic referral"),
])
def test_lead_classification(cat, method, medium, rnd, fresh, expected):
    assert ops.suggest_channel(cat, method, medium, rnd, fresh) == expected


def test_second_chance_is_not_aged(user):
    """A fresh response to a 2nd mailer stays distinct from aged/recycled leads."""
    assert ops.suggest_channel("Mortgage protection", "Direct mail", "analog", 2, "fresh") != \
        ops.suggest_channel("Mortgage protection", "Direct mail", "analog", 2, "aged")


# ---------------------------------------------------------------- duplicates & acquisition
def test_duplicate_detection(user):
    lead(user.id, phone="(602) 555-0101", email="A@x.com")
    ops.normalize_contact(lead(user.id, "Other", phone="602.555.0101"))
    for l in __import__("producer_iq.models", fromlist=["Lead"]).Lead.query.all():
        ops.normalize_contact(l)
    db.session.flush()
    assert len(ops.find_duplicates(user.id, phone="1-602-555-0101")) == 2
    assert len(ops.find_duplicates(user.id, email="a@X.com")) == 1
    assert ops.find_duplicates(user.id) == []


def test_batch_cost_spread_exact_to_the_cent(user):
    b = LeadBatch(user_id=user.id, name="B", purchase_date=date(2026, 1, 1), quantity=3, cost_per_lead=D("33.33"),
                  total_cost=D("100.00"), credits=D("0"))
    db.session.add(b)
    db.session.flush()
    ls = [lead(user.id, f"L{i}", batch_id=b.id) for i in range(3)]
    ACQ.rebalance_batch(b)
    assert sum(l.cost for l in ls) == D("100.00")
    b.credits = D("10")
    ACQ.rebalance_batch(b)
    assert sum(l.cost for l in ls) == D("90.00")


def test_mailer_round_metrics_and_missing_data(user):
    c = Campaign(user_id=user.id, name="Mail", is_mailer=True)
    db.session.add(c)
    db.session.flush()
    r = MailingRound(user_id=user.id, campaign_id=c.id, round_no=2, mailers_sent=1000, undeliverable=50,
                     printing_cost=D("300"), postage_cost=D("500"), list_cost=D("100"), vendor_fees=D("50"))
    r_unknown = MailingRound(user_id=user.id, campaign_id=c.id, round_no=3)
    db.session.add_all([r, r_unknown])
    db.session.flush()
    a = lead(user.id, "A", mailing_round_id=r.id)
    b = lead(user.id, "B", mailing_round_id=r.id)
    b.duplicate_of_id = a.id
    lead(user.id, "C", mailing_round_id=r.id)
    db.session.flush()
    m = ACQ.round_metrics(r)
    assert (m["responses"], m["unique"], m["duplicates"], m["delivered"]) == (3, 2, 1, 950)
    assert m["cost"] == D("950.00") and m["cost_per_response"] == D("475.00") and m["cost_per_mailer"] == D("0.95")
    mu = ACQ.round_metrics(r_unknown)
    assert mu["response_rate"] is None and mu["cost_per_mailer"] is None and mu["cost_per_response"] is None


def test_mortgage_timings_missing_data(user):
    from producer_iq.models import MortgageInfo
    l = lead(user.id, acquired=date(2026, 3, 10))
    assert ACQ.mortgage_timings(l) == {}
    l.mortgage = MortgageInfo(original_mailer_date=date(2026, 1, 1), subsequent_mailer_dates="2026-02-15",
                              response_date=date(2026, 3, 1))
    t = ACQ.mortgage_timings(l, today=date(2026, 4, 1))
    assert t["original_to_subsequent"] == 45 and t["mail_to_response"] == 14 and t["response_to_acquisition"] == 9
    assert t["since_origination"] is None and t["acquisition_to_first_contact"] is None


# ---------------------------------------------------------------- funnel & rates
def test_conversion_rates_and_zero_denominators(user):
    assert FN.ratio(0, 0)["rate"] is None and FN.wilson(0, 0) is None
    lo, hi = FN.wilson(12, 100)
    assert lo < 12 < hi
    c = FN.counts([])
    r = FN.rates(c)
    assert all(v["rate"] is None for v in r.values())


# ---------------------------------------------------------------- profitability
def _ctx(user, leads, expenses=(), sessions=(), asof=date(2026, 12, 1), horizon=None):
    return PR.build_context(leads, expenses, sessions, asof, P.Method(), horizon_days=horizon, min_sample=5)


def test_free_leads_roi_not_applicable(user):
    l = lead(user.id, cost=D("0"))
    db.session.flush()
    m = PR.cohort_metrics([l], _ctx(user, [l]))
    assert m["roi"] is None and m["cost_per_lead"] == 0 and m["profit_per_hour"] is None  # free leads: ROI N/A, not infinite


def test_expense_allocation_never_double_counts(user):
    cat = Lookup.query.filter_by(user_id=user.id, kind="expense_category", name="CRM subscriptions").first()
    mirror = Lookup.query.filter_by(user_id=user.id, kind="expense_category", name="Lead purchases").first()
    ls = [lead(user.id, f"L{i}", cost=D("20")) for i in range(3)]
    e1 = Expense(user_id=user.id, date=date(2026, 1, 1), category_id=cat.id, amount=D("100"), allocation="leads")
    e2 = Expense(user_id=user.id, date=date(2026, 1, 1), category_id=mirror.id, amount=D("60"))  # mirror of lead costs
    db.session.add_all([e1, e2])
    db.session.flush()
    ctx = _ctx(user, ls, [e1, e2])
    from producer_iq.money import q2
    assert q2(sum(ctx.alloc_cost.values())) == D("100.00")
    m = PR.cohort_metrics(ls, ctx)
    assert m["acq_cost"] == D("60.00") and m["allocated_expense"] == D("100.00")
    assert m["net_profit"] == D("-160.00")  # 60 lead cost counted once + 100 overhead


def test_chargeback_adjusted_profit_and_maturity(user):
    c, p = carrier_product(user.id)
    a = lead(user.id, "A", cost=D("50"))
    pol = issued_policy(user.id, c, p, a, date(2025, 1, 5), date(2025, 1, 15), pay_months=3)
    db.session.add(CommissionTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2025, 1, 20), kind="advance", amount=D("900")))
    ops.set_status(pol, "lapsed", date(2025, 4, 30), rules(user.id))
    db.session.add(ChargebackTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2025, 5, 30), amount=D("600")))
    db.session.flush()
    m = PR.cohort_metrics([a], _ctx(user, [a]))
    assert m["net_cash_commission"] == D("300.00") and m["net_profit"] == D("250.00")
    assert m["cb_rate_policy"]["rate"] == 100 and m["cb_rate_dollar"] == D("600") * 100 / D("900")
    assert m["maturity"][0] == "mature"


def test_equal_observation_window(user):
    c, p = carrier_product(user.id)
    a = lead(user.id, "A", acquired=date(2026, 1, 1))
    pol = issued_policy(user.id, c, p, a, date(2026, 3, 15), date(2026, 3, 25), pay_months=1)
    db.session.flush()
    ctx30 = _ctx(user, [a], horizon=30)
    assert FN.counts([a], ctx30.until)["application"] == 0   # app came after day 30
    assert FN.counts([a])["application"] == 1


def test_batch_recovery_and_vendor_consistency(user):
    from producer_iq.models import LeadVendor
    v = LeadVendor(user_id=user.id, name="V")
    db.session.add(v)
    db.session.flush()
    c, p = carrier_product(user.id)
    bs = []
    for i, amt in enumerate(("1000", "200")):
        b = LeadBatch(user_id=user.id, name=f"B{i}", vendor_id=v.id, purchase_date=date(2026, 1, 1), quantity=2,
                      total_cost=D("100"), cost_per_lead=D("50"), credits=0)
        db.session.add(b)
        db.session.flush()
        ls = [lead(user.id, f"x{i}{j}", batch_id=b.id) for j in range(2)]
        ACQ.rebalance_batch(b)
        pol = issued_policy(user.id, c, p, ls[0], date(2026, 1, 5), date(2026, 1, 10), pay_months=1)
        db.session.add(CommissionTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2026, 2, 1), kind="advance", amount=D(amt)))
        bs.append((b, ls))
    db.session.flush()
    ctx = _ctx(user, [l for _, ls in bs for l in ls])
    rec = PR.batch_recovery(bs[0][0], bs[0][1], ctx)
    assert rec["investment"] == D("100.00") and rec["recovered_on"] == date(2026, 2, 1) and rec["days_to_recover"] == 31
    cons = PR.vendor_consistency(ctx, [b for b, _ in bs])
    assert cons[0]["batches"] == 2 and cons[0]["verdict"] == "Varies substantially"


def test_warnings_for_immature_and_small_cohorts(user):
    rows = [{"label": "A", "n": 5, "maturity": ("immature", ""), "avg_policy_age": 30, "acq_median": date(2026, 6, 1),
             "avg_fy_rate": 100, "sales_mix": {"Tel": 5}, "hours_per_lead": None, "cost_per_lead": D(10)},
            {"label": "B", "n": 80, "maturity": ("mature", ""), "avg_policy_age": 400, "acq_median": date(2025, 6, 1),
             "avg_fy_rate": 100, "sales_mix": {"Tel": 80}, "hours_per_lead": None, "cost_per_lead": D(12)}]
    kinds = {k for k, _ in PR.warnings(rows, 30)}
    assert {"sample", "maturity", "observation", "dates"} <= kinds


# ---------------------------------------------------------------- forecasting
def test_production_plan_and_pace():
    a = dict(FC.DEFAULT_ASSUMPTIONS)
    a.update(avg_ap=1000, placement_rate=100, close_rate=50, show_rate=100, booking_rate=50, contact_rate=50,
             contacts_per_call=10, cost_per_lead=10, chargeback_rate=10, cb_share=50, advance_pct=75, fy_rate=100)
    plan = FC.production_plan(20000, {k: D(str(v)) for k, v in a.items()}, working_days_in_month=20)
    assert plan["policies"] == 20 and plan["presentations"] == 40 and plan["contacts"] == 80 and plan["leads"] == 160
    assert plan["calls"] == 800 and plan["budget"] == D("1600.00")
    p = FC.pace(D("5000"), date(2026, 12, 7))  # Mon Dec 7 2026: 5 working days elapsed
    assert p["elapsed"] == 5 and p["total"] == 23 and p["projected"] == D("23000.00")
    assert FC.working_days(date(2026, 12, 21), date(2026, 12, 27), "01234", ["2026-12-25"]) == 4


def test_break_even_calculator():
    i = {k: D(str(v)) for k, _, v in FC.BE_FIELDS}
    i.update(leads=D(50), cpl=D(40), contact_rate=D(50), booking_rate=D(50), show_rate=D(80), app_rate=D(50),
             placement_rate=D(100), avg_ap=D(1200), fy_rate=D(100), advance_pct=D(75), chargeback_rate=D(0),
             cb_share=D(0), opex=D(0), hours=D(10), horizon=D(12))
    r = FC.break_even(i)
    assert r["investment"] == D("2000.00") and r["paid"] == D("5.0")
    assert r["cash_per_paid"] == D("1200.00") and r["net_cash"] == D("4000.00")
    assert r["be_paid"] == D("2000") / D("1200") and r["max_cpl"] == D("120.00") and r["roi"] == 200
    zero = dict(i, leads=D(0))
    assert FC.break_even(zero)["roi"] is None


def test_capital_allocation_respects_constraints():
    good = FC.Channel("g", "Good", cpl=40, paid_rate=8, avg_ap=1500, available=100, min_qty=10, sample=200, ci=(6, 10))
    bad = FC.Channel("b", "Bad", cpl=40, paid_rate=1, avg_ap=500, available=100, min_qty=10, sample=200)
    q = FC.optimize([good, bad], 2000, "profit", reserve_pct=20)
    assert q["b"] == 0 and q["g"] % 10 == 0 and q["g"] * 40 <= 1600
    r = FC.evaluate([good, bad], q)
    assert r["profit_low"] <= r["profit"] <= r["profit_high"]
    # diminishing returns: average conversion falls as volume grows
    assert good.quality(100) < good.quality(10)
    assert FC.optimize([good], 100000, "profit")["g"] <= 100  # availability cap
    q2_ = FC.allocation_from_pct([good, bad], 1000, {"g": 50, "b": 50})
    assert q2_ == {"g": 10, "b": 10}


# ---------------------------------------------------------------- periods
def test_date_range_filtering():
    t = date(2026, 12, 9)  # Wednesday
    assert resolve("this_week", t) == (date(2026, 12, 7), t)
    assert resolve("last_week", t) == (date(2026, 11, 30), date(2026, 12, 6))
    assert resolve("last_month", t) == (date(2026, 11, 1), date(2026, 11, 30))
    assert resolve("quarter", t)[0] == date(2026, 10, 1)
    assert resolve("all", t) == (None, None)
    assert resolve("custom", t, date(2026, 5, 1), date(2026, 4, 1)) == (date(2026, 4, 1), date(2026, 5, 1))
    assert prior(date(2026, 12, 1), date(2026, 12, 9)) == (date(2026, 11, 22), date(2026, 11, 30))
    assert within(date(2026, 1, 1), None, None) and not within(None, None, None)
    assert change(D(10), D(0)) is None and change(D(15), D(10)) == 50
