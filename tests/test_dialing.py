from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from producer_iq.extensions import db
from producer_iq.models import Application, Appointment, Benchmark, Close, ContactAttempt, DailyActivity, Lookup, Presentation
from producer_iq.services import dialing as DL
from producer_iq.services import kpi as K
from producer_iq.services import ops
from producer_iq.services import planner as PL

from conftest import carrier_product, lead, rules

PHX = ZoneInfo("America/Phoenix")


def utc(y, m, d, hh, mm=0, tz=PHX):
    return datetime(y, m, d, hh, mm, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def log(l, outcome, when, session=None):
    return ops.record_outcome(l, outcome, rules(l.user_id), PHX, DL.DEFAULT_WINDOWS, when=when, session=session,
                              local_today=when.date())


def data(user):
    return K.load(user.id, PHX, DL.DEFAULT_WINDOWS, now=utc(2026, 12, 31, 12))


def test_repeated_no_answers_are_separate_dials(user):
    l = lead(user.id)
    for h in (9, 10, 17):
        att, created, _ = log(l, "no_answer", utc(2026, 3, 2, h))
        assert created
    k = K.compute(data(user), K.Filters())
    assert k["dials"] == 3 and k["unique_dialed"] == 1 and k["pickups"] == 0
    assert [a.attempt_no for a in ContactAttempt.query.order_by(ContactAttempt.at)] == [1, 2, 3]


def test_pickup_definitions(user):
    l = lead(user.id)
    outcomes = ["not_interested", "rejection", "callback", "wrong_number", "household", "voicemail", "busy",
                "disconnected", "automated", "failed", "no_answer", "pickup"]
    for i, o in enumerate(outcomes):
        log(l, o, utc(2026, 3, 2, 8) + timedelta(hours=i))
    k = K.compute(data(user), K.Filters())
    assert k["dials"] == 12 and k["pickups"] == 6  # voicemail/busy/disconnected/automated/failed/no answer excluded
    reached = ContactAttempt.query.filter_by(reached_prospect=True).count()
    assert reached == 4  # wrong number and household member are pickups but not the intended prospect
    assert k["pickup_ratio"]["rate"] == 50 and k["unique_contact_rate"]["rate"] == 100


def test_outcome_records_its_dial_exactly_once(user):
    l = lead(user.id)
    t = utc(2026, 3, 2, 9)
    _, c1, _ = log(l, "pending", t)                       # "Dial" pressed
    _, c2, prev = log(l, "pickup", t + timedelta(minutes=1))  # outcome updates that dial
    _, c3, prev2 = log(l, "appt_set", t + timedelta(minutes=5))  # refinement updates the same pickup
    assert (c1, c2, c3) == (True, False, False) and prev == "pending" and prev2 == "pickup"
    _, c4, _ = log(l, "no_answer", t + timedelta(days=1))   # later call: new dial
    assert c4 and ContactAttempt.query.filter_by(is_dial=True).count() == 2


def test_appointments_independent_of_presentations_and_one_call(user):
    l = lead(user.id)
    att, _, _ = log(l, "pickup", utc(2026, 3, 2, 9))
    appt = ops.schedule_appointment(l, utc(2026, 3, 4, 10), "phone", rules(user.id), origin_attempt=att)
    l2 = lead(user.id, "Two")
    att2, _, _ = log(l2, "one_call", utc(2026, 3, 2, 10))
    log(l2, "one_call", utc(2026, 3, 2, 10, 5))           # re-pressed: still one attempt & one presentation
    db.session.flush()
    k = K.compute(data(user), K.Filters())
    assert k["appointments"] == 1 and k["presentations"] == 1 and k["one_call_attempts"] == 1
    assert Presentation.query.count() == 1
    ops.reschedule_appointment(appt, utc(2026, 3, 5, 10))  # rescheduling is not a new appointment
    ops.complete_appointment(appt, "completed")
    db.session.flush()
    k = K.compute(data(user), K.Filters())
    assert k["appointments"] == 1 and k["rescheduled"] == 1 and k["presentations"] == 2
    # pickup conversion counts each originating pickup once
    assert k["pickup_conversion"]["k"] == 2 and k["pickup_conversion"]["n"] == 2


def test_close_with_multiple_applications_and_average_ap(user):
    c, p = carrier_product(user.id)
    l = lead(user.id)
    att, _, _ = log(l, "one_call", utc(2026, 3, 2, 9))
    pres = Presentation.query.one()
    cl = ops.record_close(l, date(2026, 3, 2), presentation=pres, expected_ap=D("1500"))
    for prem in ("100", "25"):
        ops.submit_application(l, {"carrier_id": c.id, "product_id": p.id, "app_date": date(2026, 3, 2),
                                   "modal_premium": D(prem), "frequency": "monthly"}, rules(user.id), close=cl)
    ops.submit_application(l, {"carrier_id": c.id, "product_id": p.id, "app_date": date(2026, 3, 3),
                               "modal_premium": D("50"), "frequency": "monthly"}, rules(user.id), close=cl, submitted=False)
    db.session.flush()
    k = K.compute(data(user), K.Filters())
    assert k["closes"] == 1 and k["applications"] == 2 and k["applications_written"] == 3
    assert k["closing_ratio"]["rate"] == 100 and k["close_to_app"]["rate"] == 100
    assert k["avg_submitted_ap"] == D("750.00") and k["ap_per_close"] == D("1500.00")
    assert k["one_call_closing"]["rate"] == 100
    # cohort attribution: each application traces back to the originating dial
    d = data(user)
    for a in d.apps:
        assert K.origin_attempt(d, a).id == att.id


def test_lead_specific_benchmarks(user):
    sc = Lookup.query.filter_by(user_id=user.id, kind="lead_channel", name="Second-chance mortgage protection mailer").one()
    fe = Lookup.query.filter_by(user_id=user.id, kind="lead_channel", name="Digital final expense lead").one()
    from producer_iq.views.activity import seed_benchmarks
    seed_benchmarks(user.id)
    db.session.flush()
    bs = Benchmark.query.all()
    assert K.resolve_benchmark(bs, "pickup_ratio", channel_id=sc.id).target_low == D(10)
    assert K.resolve_benchmark(bs, "pickup_ratio", channel_id=fe.id) is None    # not applied to other lead types
    assert K.resolve_benchmark(bs, "pickup_ratio") is None
    assert K.resolve_benchmark(bs, "closing_ratio", channel_id=sc.id).scope == "general"  # inherits general
    b = K.resolve_benchmark(bs, "pickup_ratio", channel_id=sc.id)
    assert K.status(D(12), b, 300)[0] == "within"
    assert K.status(D(16), b, 300)[0] == "above"
    assert K.status(D(8), b, 300)[0] == "below"
    assert K.status(D(12), b, 5)[0] == "insufficient"
    ap = K.resolve_benchmark(bs, "avg_submitted_ap")
    assert K.status(D(1350), ap, 50)[0] == "above" and K.status(D(1100), ap, 50)[0] == "approaching"


def test_prime_window_split_across_windows_and_dst():
    # 10:00-17:00 Phoenix: 1h morning prime, 5h non-prime, 1h evening prime
    out = DL.split_by_window(utc(2026, 3, 2, 10), utc(2026, 3, 2, 17), PHX, DL.DEFAULT_WINDOWS)
    assert round(out["morning"]) == 3600 and round(out["nonprime"]) == 5 * 3600 and round(out["evening"]) == 3600
    # spans midnight into "other"
    out2 = DL.split_by_window(utc(2026, 3, 2, 19), utc(2026, 3, 3, 9), PHX, DL.DEFAULT_WINDOWS)
    assert round(out2["evening"]) == 3600 and round(out2["morning"]) == 3600 and round(out2["other"]) == 12 * 3600
    # DST-aware producer zone: New York, day DST starts (Mar 8 2026) 7:00-9:00 local = 1h other + 1h morning
    ny = ZoneInfo("America/New_York")
    out3 = DL.split_by_window(utc(2026, 3, 8, 7, tz=ny), utc(2026, 3, 8, 9, tz=ny), ny, DL.DEFAULT_WINDOWS)
    assert round(out3["morning"]) == 3600 and round(out3["other"]) == 3600
    assert DL.prime_hours_per_day(DL.DEFAULT_WINDOWS) == 7


def test_prospect_timezone_recorded(user):
    l = lead(user.id, state="NY")
    att, _, _ = log(l, "no_answer", utc(2026, 7, 1, 9))   # 9am Phoenix (MST) = noon EDT
    assert att.local_hour == 9 and att.prospect_hour == 12 and att.window == "morning"


def test_paused_resumed_session_and_persistent_timer(user):
    t0 = utc(2026, 3, 2, 8)
    s = DL.start(user.id, {"channel_id": None}, now=t0)
    DL.pause(s, now=t0 + timedelta(minutes=30))
    DL.resume(s, now=t0 + timedelta(minutes=40))
    sc = Lookup.query.filter_by(user_id=user.id, kind="lead_channel").first()
    DL.switch(s, "dialing", {"channel_id": sc.id}, now=t0 + timedelta(minutes=50))
    db.session.commit()
    # "refresh": load the running session fresh from the database
    db.session.expire_all()
    s2 = DL.running_session(user.id)
    assert s2.id == s.id and s2.status == "running"
    DL.end(s2, now=t0 + timedelta(minutes=70))
    assert int(DL.active_seconds(s2)) == 60 * 60 and int(DL.break_seconds(s2)) == 10 * 60 and s2.minutes == 60
    assert DL.current_attrs(s2)["channel_id"] == sc.id


def test_aggregate_entries_never_double_count(user):
    l = lead(user.id)
    log(l, "no_answer", utc(2026, 3, 2, 9))
    db.session.add(DailyActivity(user_id=user.id, date=date(2026, 3, 2), calls=10, contacts=2))
    db.session.flush()
    k = K.compute(data(user), K.Filters(start=date(2026, 3, 2), end=date(2026, 3, 2)))
    assert k["dials"] == 11 and k["event_dials"] == 1 and k["pickups"] == 2
    sc = Lookup.query.filter_by(user_id=user.id, kind="lead_channel").first()
    k2 = K.compute(data(user), K.Filters(start=date(2026, 3, 2), end=date(2026, 3, 2), channel_id=sc.id))
    assert k2["dials"] == 0  # aggregates carry no attribution


def test_zero_denominators_show_na(user):
    k = K.compute(data(user), K.Filters())
    assert k["pickup_ratio"]["rate"] is None and k["avg_submitted_ap"] is None and k["dials_per_hour"] is None


def test_dial_based_production_forecast():
    a = {k: D(str(v)) for k, v in PL.DEFAULTS.items()}
    a.update(avg_ap=D(1000), submission_rate=D(100), apps_per_close=D(1), closing_ratio=D(50), immediate_share=D(50),
             show_rate=D(100), presentation_completion=D(100), pickup_conversion=D(20), pickup_ratio=D(10),
             dials_per_hour=D(40))
    p = PL.dial_plan(D(10000), a)
    assert (p["applications"], p["closes"], p["presentations"], p["immediate"], p["appointments"]) == (10, 10, 20, 10, 10)
    assert p["opportunities"] == 20 and p["pickups"] == 100 and p["dials"] == 1000 and p["dial_hours"] == D("25.00")
    issued = PL.dial_plan(D(10000), dict(a, issue_rate=D(50)), basis="issued")
    assert issued["submitted_ap"] == D("20000.00")


def test_daily_planner_recalculates_when_behind():
    a = {k: D(str(v)) for k, v in PL.DEFAULTS.items()}
    now = datetime(2026, 12, 14, 9, tzinfo=PHX)  # Monday; 14 weekdays left incl. today
    p = PL.daily(D(28000), D(0), {}, a, now, "01234", [], {"weekend_weight": 0, "weekday_weight": 1}, DL.DEFAULT_WINDOWS)
    assert p["days_left"] == 14 and p["today_target"] == D("2000.00")
    behind = PL.daily(D(28000), D(0), {}, a, now + timedelta(days=7), "01234", [], {"weekend_weight": 0, "weekday_weight": 1}, DL.DEFAULT_WINDOWS)
    assert behind["today_target"] > p["today_target"]
    assert p["prime_left"] == D("6.0")
