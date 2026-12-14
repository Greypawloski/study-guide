import os
import sys
from datetime import date, datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from producer_iq import create_app  # noqa: E402
from producer_iq.config import TestConfig  # noqa: E402
from producer_iq.extensions import db as _db  # noqa: E402
from producer_iq.models import User  # noqa: E402
from producer_iq.services import ops  # noqa: E402


@pytest.fixture()
def app():
    app = create_app(TestConfig())
    with app.app_context():
        _db.create_all()
        yield app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture()
def db(app):
    return _db


def make_user(email="agent@example.com", pw="correct-horse-9"):
    u = User(email=email, name="Agent")
    u.set_password(pw)
    _db.session.add(u)
    _db.session.flush()
    ops.seed_defaults(u.id)
    _db.session.commit()
    return u


@pytest.fixture()
def user(app):
    return make_user()


@pytest.fixture()
def client(app, user):
    c = app.test_client()
    r = c.post("/login", data={"email": user.email, "password": "correct-horse-9"})
    assert r.status_code == 302
    return c


@pytest.fixture()
def demo_user(app, user):
    from producer_iq.services import demo
    demo.generate(user.id, today=date(2026, 12, 11))
    return user


# ---------------------------------------------------------------- factories
from producer_iq.models import (Carrier, CommissionSchedule, Lead, LeadSource, Product,  # noqa: E402
                                UserSettings)


def carrier_product(user_id, name="Test Life", fy=100, adv=75, adv_months=9):
    c = Carrier(user_id=user_id, name=name)
    _db.session.add(c)
    _db.session.flush()
    p = Product(user_id=user_id, carrier_id=c.id, name="FE Plan", commissionable_pct=100)
    _db.session.add(p)
    _db.session.add(CommissionSchedule(user_id=user_id, name="std", carrier_id=c.id, fy_rate=fy, advance_pct=adv,
                                       advance_months=adv_months, earning_months=12, chargeback_months=12,
                                       payment_delay_days=0))
    _db.session.flush()
    return c, p


def lead(user_id, name="Pat", acquired=date(2026, 1, 5), **kw):
    l = Lead(user_id=user_id, code=ops.next_code(user_id), first_name=name, last_name="Test", acquired_date=acquired,
             contact_permission="express_written", **kw)
    _db.session.add(l)
    _db.session.flush()
    return l


def rules(user_id):
    return _db.session.get(UserSettings, user_id).task_rules


def issued_policy(user_id, carrier, product, l, app_day, issue_day, premium="100", pay_months=0, pay_start=None):
    pol = ops.submit_application(l, {"carrier_id": carrier.id, "product_id": product.id, "app_date": app_day,
                                     "modal_premium": D(premium), "frequency": "monthly"}, rules(user_id))
    ops.set_status(pol, "issued_unpaid", issue_day, rules(user_id))
    pol.effective_date = issue_day
    start = pay_start or issue_day
    for k in range(pay_months):
        from producer_iq.services.finance import add_months
        ops.record_payment(pol, add_months(start, k), D(premium), rules(user_id))
    _db.session.flush()
    return pol


from decimal import Decimal as D  # noqa: E402
