import io
import re
from datetime import date
from decimal import Decimal as D

import pytest

from producer_iq import create_app
from producer_iq.config import TestConfig
from producer_iq.extensions import db
from producer_iq.models import Lead, LoginAttempt, User
from producer_iq.services import csvio

from conftest import lead, make_user


def test_authentication_required(app):
    c = app.test_client()
    for path in ("/", "/leads/", "/policies/", "/activity/", "/settings/", "/reports/monthly"):
        r = c.get(path)
        assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/activity/api/state").status_code == 302
    assert c.post("/api/quicklog", json={}).status_code == 401


def test_login_and_rate_limiting(app, user):
    c = app.test_client()
    for _ in range(3):
        assert c.post("/login", data={"email": user.email, "password": "wrong"}).status_code == 200
    r = c.post("/login", data={"email": user.email, "password": "correct-horse-9"})
    assert r.status_code == 429  # locked after LOGIN_MAX_FAILS (3 in tests)
    assert LoginAttempt.query.count() == 3


def test_open_redirect_blocked(app, user):
    c = app.test_client()
    r = c.post("/login?next=//evil.example", data={"email": user.email, "password": "correct-horse-9"})
    assert r.headers["Location"] == "/"


def test_password_change_invalidates_other_sessions(app, user, client):
    from producer_iq.views.auth import load_user
    old_token = user.get_id()
    assert load_user(old_token) is not None
    r = client.post("/account/password", data={"current": "correct-horse-9", "new": "new-password-77", "confirm": "new-password-77"})
    assert r.status_code == 302
    assert load_user(old_token) is None  # sessions carrying the old version are rejected
    assert load_user(user.get_id()) is not None and user.check_password("new-password-77")


def test_authorization_other_users_records(app, client, user):
    intruder = make_user("other@example.com")
    theirs = lead(intruder.id, "Secret")
    db.session.commit()
    assert client.get(f"/leads/{theirs.id}").status_code == 404
    assert client.post(f"/leads/{theirs.id}/delete").status_code == 404
    assert client.post("/api/quicklog", json={"lead_id": theirs.id, "outcome": "no_answer"}).status_code == 404


def test_csrf_enforced_when_enabled(user):
    cfg = TestConfig()
    cfg.WTF_CSRF_ENABLED = True
    app = create_app(cfg)
    with app.app_context():
        db.create_all()
        c = app.test_client()
        assert c.post("/login", data={"email": "x@y.com", "password": "z"}).status_code == 400
        db.drop_all()


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["Cache-Control"] == "no-store"


def test_lead_form_validation_and_duplicate_warning(client, user):
    r = client.post("/leads/new", data={"first_name": "", "acquired_date": "2026-01-05"})
    assert r.status_code == 200 and b"This field is required" in r.data
    r = client.post("/leads/new", data={"first_name": "Ann", "acquired_date": "2026-01-05", "zip": "abc",
                                        "preferred_contact": "phone", "contact_permission": "unknown"})
    assert b"5-digit ZIP" in r.data
    ok = {"first_name": "Ann", "acquired_date": "2026-01-05", "phone": "602-555-0199", "preferred_contact": "phone",
          "contact_permission": "unknown"}
    assert client.post("/leads/new", data=ok).status_code == 302
    r = client.post("/leads/new", data=ok)
    assert r.status_code == 200 and b"Possible duplicate" in r.data and Lead.query.count() == 1
    assert client.post("/leads/new", data=dict(ok, confirm_duplicate="1")).status_code == 302
    dup = Lead.query.order_by(Lead.id.desc()).first()
    assert dup.duplicate_of_id is not None


def test_csv_import_dedupes_and_validates(client, user):
    csv_bytes = (b"First Name,Last Name,Phone,ZIP,Cost\nAmy,One,602-555-0001,85201,25\n"
                 b"Bob,Two,602-555-0001,85202,25\nCal,Three,602-555-0003,bad,25\n,NoFirst,602-555-0004,85204,25\n"
                 b"=CMD(),Evil,602-555-0005,85205,25\n")
    r = client.post("/leads/import", data={"file": (io.BytesIO(csv_bytes), "leads.csv")}, content_type="multipart/form-data")
    assert r.status_code == 302
    page = client.get("/leads/import/map").get_data(as_text=True)
    form = {f"map_{i}": f for i, f in enumerate(["first_name", "last_name", "phone", "zip", "cost"])}
    form["duplicates"] = "skip"
    r = client.post("/leads/import/map", data=form)
    text = r.get_data(as_text=True)
    assert "rows with errors" in text
    names = sorted(l.first_name for l in Lead.query.all())
    assert names == ["'=CMD()", "Amy"]  # duplicate skipped, bad ZIP and missing name rejected, formula escaped
    assert Lead.query.filter_by(first_name="Amy").one().cost == D("25.00")


def test_csv_export_guards_formula_injection(client, user):
    assert csvio.safe_cell("=SUM(A1)") == "'=SUM(A1)" and csvio.safe_cell("+1") == "'+1" and csvio.safe_cell("ok") == "ok"
    lead(user.id, "@risky")
    db.session.commit()
    body = client.get("/leads/export.csv?contact=1").get_data(as_text=True)
    assert "'@risky" in body
    no_contact = client.get("/leads/export.csv").get_data(as_text=True)
    assert "first_name" not in no_contact.splitlines()[0]  # contact details excluded by default


def test_quicklog_requires_consent_and_blocks_dnc(client, user):
    l = lead(user.id, "Q")
    l.contact_permission = "unknown"
    db.session.commit()
    r = client.post("/api/quicklog", json={"lead_id": l.id, "outcome": "no_answer"})
    assert r.status_code == 400
    assert client.post("/api/quicklog", json={"lead_id": l.id, "outcome": "no_answer", "consent_ok": True}).status_code == 200
    l.dnc = True
    db.session.commit()
    assert client.post("/api/quicklog", json={"lead_id": l.id, "outcome": "no_answer", "consent_ok": True}).status_code == 400


def test_dialer_api_flow_and_undo(client, user):
    l = lead(user.id, "Dial")
    db.session.commit()
    st = client.post("/activity/api/session", json={"action": "start"}).get_json()
    assert st["session"]["status"] == "running"
    client.post("/activity/api/lead", json={"lead_id": l.id})
    client.post("/activity/api/event", json={"action": "dial", "lead_id": l.id})
    st = client.post("/activity/api/event", json={"action": "no_answer", "lead_id": l.id}).get_json()
    assert st["live"]["dials"] == 1 and st["live"]["pickups"] == 0
    st = client.post("/activity/api/event", json={"action": "pickup", "lead_id": l.id}).get_json()
    assert st["live"]["dials"] == 2 and st["live"]["pickups"] == 1
    undo = st["undo"]
    st = client.post("/activity/api/undo", json=undo).get_json()
    assert st["live"]["dials"] == 1
    assert client.post("/activity/api/session", json={"action": "pause"}).get_json()["session"]["status"] == "paused"
    assert client.post("/activity/api/session", json={"action": "end"}).get_json()["session"] is None


def test_demo_load_and_remove_keeps_account(client, user):
    r = client.post("/settings/", data={"form": "demo_load"})
    assert r.status_code == 302
    n = Lead.query.filter_by(is_demo=True).count()
    assert 280 <= n <= 420
    mine = lead(user.id, "Mine")
    db.session.commit()
    client.post("/settings/", data={"form": "demo_clear"})
    assert Lead.query.count() == 1 and Lead.query.one().first_name == "Mine"
    assert User.query.count() == 1


@pytest.mark.slow
def test_every_page_renders_with_demo_data(app, demo_user):
    c = app.test_client()
    c.post("/login", data={"email": demo_user.email, "password": "correct-horse-9"})
    seen, queue, bad = set(), ["/"], []
    skip = re.compile(r"(logout|\.csv|backup\.db|/delete|format=csv|/api/)")
    while queue and len(seen) < 260:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        r = c.get(u)
        if r.status_code >= 400:
            bad.append((u, r.status_code))
            continue
        if r.mimetype != "text/html":
            continue
        for href in re.findall(r'href="(/[^"#]*)"', r.get_data(as_text=True)):
            href = href.replace("&amp;", "&")
            base = re.sub(r"\d+", "N", href.split("?")[0])
            if skip.search(href) or href.startswith("/static"):
                continue
            if sum(1 for s in seen if re.sub(r"\d+", "N", s.split("?")[0]) == base) >= 2:
                continue
            queue.append(href)
    assert not bad, bad
    assert len(seen) > 60
    for kind in ("daily", "weekly", "monthly", "carrier", "lead_source", "commission", "chargeback", "persistency", "expense", "goal"):
        assert c.get(f"/reports/{kind}?format=csv").status_code == 200
