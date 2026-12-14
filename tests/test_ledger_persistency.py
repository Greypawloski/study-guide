from datetime import date, timedelta
from decimal import Decimal as D

from producer_iq.extensions import db
from producer_iq.models import ChargebackTransaction, CommissionTransaction
from producer_iq.services import ledger as L
from producer_iq.services import ops
from producer_iq.services import persistency as P

from conftest import carrier_product, issued_policy, lead, rules


def test_policy_money_advance_vesting_and_reconciliation(user):
    c, p = carrier_product(user.id)
    l = lead(user.id)
    pol = issued_policy(user.id, c, p, l, date(2026, 1, 10), date(2026, 1, 20), pay_months=4)
    assert pol.annual_premium == D("1200.00") and pol.status == "active"
    asof = date(2026, 5, 25)
    m = L.policy_money(pol, asof)
    assert m.months_paid == 4 and m.earned == D("400.00") and m.unearned == D("500.00")
    assert m.recon_status == "missing"  # nothing deposited yet
    db.session.add(CommissionTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2026, 1, 25), kind="advance", amount=D("900")))
    db.session.flush()
    db.session.expire(pol)
    m = L.policy_money(pol, asof)
    assert m.recon_status == "matched" and m.advance_received == D("900") and m.net_cash == D("900.00")
    assert m.exposure == D("500.00")


def test_partial_payment_underpaid_and_lapse_chargeback(user):
    c, p = carrier_product(user.id)
    pol = issued_policy(user.id, c, p, lead(user.id), date(2026, 1, 10), date(2026, 1, 20), pay_months=3)
    db.session.add(CommissionTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2026, 1, 25), kind="advance", amount=D("450")))
    db.session.flush()
    db.session.expire(pol)
    assert L.policy_money(pol, date(2026, 3, 1)).recon_status == "underpaid"
    ops.set_status(pol, "lapsed", date(2026, 4, 25), rules(user.id))
    db.session.flush()
    m = L.policy_money(pol, date(2026, 5, 1))
    # advance actually received (450) is the basis: 450 * (9-3)/9 = 300 expected chargeback, still pending
    assert m.pending_chargeback == D("300.00") and m.unearned == 0
    db.session.add(ChargebackTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2026, 5, 20), amount=D("300")))
    db.session.add(ChargebackTransaction(user_id=user.id, policy_id=pol.id, txn_date=date(2026, 5, 22), kind="reversal", amount=D("50")))
    db.session.flush()
    db.session.expire(pol)
    m = L.policy_money(pol, date(2026, 6, 1))
    assert m.chargebacks == D("250.00") and m.pending_chargeback == D("50.00") and m.net_cash == D("200.00")


def test_persistency_cohort_eligibility_and_history(user):
    c, p = carrier_product(user.id)
    meth = P.Method()
    old = issued_policy(user.id, c, p, lead(user.id), date(2025, 6, 1), date(2025, 6, 10), pay_months=5)
    ops.set_status(old, "lapsed", date(2025, 11, 20), rules(user.id))  # lapsed after day 90, before day 180
    young = issued_policy(user.id, c, p, lead(user.id, "Young"), date(2026, 5, 1), date(2026, 5, 10), pay_months=1)
    unpaid = issued_policy(user.id, c, p, lead(user.id, "Unpaid"), date(2025, 6, 1), date(2025, 6, 10), pay_months=0)
    db.session.flush()
    asof = date(2026, 6, 1)
    assert P.persisted(old, 90, asof, meth) is True       # historical status, not current "lapsed"
    assert P.persisted(old, 180, asof, meth) is False
    assert P.persisted(young, 90, asof, meth) is None      # too young for the 90-day cohort
    assert P.persisted(unpaid, 30, asof, meth) is None     # never placed: excluded by default
    assert P.persisted(unpaid, 30, asof, P.Method(include_unpaid=True)) is False
    r = P.rate([old, young, unpaid], 90, asof, meth)
    assert r["n"] == 1 and r["rate"] == 100


def test_persistency_reinstatement_and_death_claims(user):
    c, p = carrier_product(user.id)
    pol = issued_policy(user.id, c, p, lead(user.id), date(2025, 1, 1), date(2025, 1, 10), pay_months=2)
    ops.set_status(pol, "lapsed", date(2025, 3, 20), rules(user.id))
    ops.set_status(pol, "reinstated", date(2025, 4, 1), rules(user.id))
    from producer_iq.services.finance import add_months
    for k in range(2, 12):
        ops.record_payment(pol, add_months(date(2025, 1, 10), k), D("100"), rules(user.id))
    db.session.flush()
    assert P.persisted(pol, 180, date(2026, 1, 1), P.Method()) is True
    dc = issued_policy(user.id, c, p, lead(user.id, "D"), date(2025, 1, 1), date(2025, 1, 10), pay_months=3)
    ops.set_status(dc, "death_claim", date(2025, 3, 15), rules(user.id))
    db.session.flush()
    asof = date(2026, 1, 1)
    assert P.persisted(dc, 180, asof, P.Method(death_claims="exclude")) is None
    assert P.persisted(dc, 180, asof, P.Method(death_claims="persist")) is True
    assert P.persisted(dc, 180, asof, P.Method(death_claims="lapse")) is False


def test_schedule_change_does_not_rewrite_history(user):
    from producer_iq.models import CommissionSchedule
    c, p = carrier_product(user.id)
    pol = issued_policy(user.id, c, p, lead(user.id), date(2026, 1, 10), date(2026, 1, 20), pay_months=1)
    sch = CommissionSchedule.query.filter_by(carrier_id=c.id).first()
    sch.fy_rate = D(50)
    db.session.flush()
    assert pol.fy_rate == D(100) and L.policy_money(pol, date(2026, 3, 1)).fyc == D("1200.00")
