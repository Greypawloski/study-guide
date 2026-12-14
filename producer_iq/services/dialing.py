"""Dialing sessions, dialing windows and event-level call logging.

Definitions (applied everywhere):
  * Dial    – any outbound call attempt. Every attempt counts, repeated calls included.
  * Pickup  – a live person answered (interested or not, callback, hang-up, wrong number,
              another household member). Voicemail, no answer, busy, disconnected, automated
              systems and failed calls are NOT pickups.
  * Reached – the pickup reached the intended prospect (wrong number / household member do not).
Recording an outcome records its dial exactly once: a pending dial is updated, and a pickup can be
refined (e.g. pickup -> appointment booked) without creating another dial.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from ..extensions import db
from ..models import ContactAttempt, SessionSegment, WorkSession, utcnow

DEFAULT_WINDOWS = [
    {"key": "morning", "label": "Morning prime", "start": "08:00", "end": "11:00", "prime": True},
    {"key": "evening", "label": "Evening prime", "start": "16:00", "end": "20:00", "prime": True},
    {"key": "nonprime", "label": "Non-prime daytime", "start": "11:00", "end": "16:00", "prime": False},
]
OTHER = {"key": "other", "label": "Other hours", "prime": False}

NON_PICKUP = {"no_answer": "No answer", "voicemail": "Voicemail", "busy": "Busy signal",
              "disconnected": "Disconnected number", "automated": "Automated system", "failed": "Failed call"}
PICKUP = {"pickup": "Live pickup", "not_interested": "Not interested", "rejection": "Hung up / rejection",
          "callback": "Callback requested", "wrong_number": "Wrong number (live person)",
          "household": "Other household member", "appt_set": "Appointment booked",
          "one_call": "One-call close attempt", "dnc_request": "Do not contact"}
NOT_REACHED = {"wrong_number", "household"}
REFINEMENTS = {"not_interested", "rejection", "callback", "wrong_number", "household", "appt_set", "one_call",
               "dnc_request"}
OUTCOME_LABELS = {"pending": "Dial (outcome pending)", "contacted": "Talked (non-call)", **NON_PICKUP, **PICKUP}
REFINE_WINDOW = timedelta(minutes=45)

STATE_TZ = {
    **{s: "America/New_York" for s in "CT DE DC FL GA ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV IN KY".split()},
    **{s: "America/Chicago" for s in "AL AR IL IA KS LA MN MS MO NE ND OK SD TN TX WI".split()},
    **{s: "America/Denver" for s in "CO MT NM UT WY ID".split()},
    "AZ": "America/Phoenix", "CA": "America/Los_Angeles", "NV": "America/Los_Angeles", "OR": "America/Los_Angeles",
    "WA": "America/Los_Angeles", "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}


def tz_for_state(state):
    return STATE_TZ.get((state or "").upper())


def classify(outcome):
    """(is_pickup, reached_prospect) for an outcome."""
    if outcome in PICKUP:
        return True, outcome not in NOT_REACHED
    if outcome == "contacted":
        return False, True
    return False, False


# ---------------------------------------------------------------- windows
def _t(s):
    h, m = s.split(":")
    return time(int(h), int(m))


def window_of(local_dt, windows):
    t = local_dt.time()
    for w in windows:
        if _t(w["start"]) <= t < _t(w["end"]):
            return w["key"]
    return "other"


def _to_local(utc_naive, tz):
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(tz)


def split_by_window(start_utc, end_utc, tz, windows):
    """Seconds of [start, end) falling in each window (producer local clock, DST-aware)."""
    out = defaultdict(float)
    if not start_utc or not end_utc or end_utc <= start_utc:
        return dict(out)
    cur = _to_local(start_utc, tz)
    end = _to_local(end_utc, tz)
    while cur < end:
        # next boundary: any window edge or midnight after cur
        day = cur.date()
        edges = [datetime.combine(day, _t(w[k]), tzinfo=tz) for w in windows for k in ("start", "end")]
        edges.append(datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz))
        nxt = min([e for e in edges if e > cur] + [end])
        out[window_of(cur, windows)] += (nxt - cur).total_seconds()
        cur = nxt
    return dict(out)


def split_by_hour(start_utc, end_utc, tz):
    """Seconds per (weekday, hour) cell in producer local time."""
    out = defaultdict(float)
    if not start_utc or not end_utc or end_utc <= start_utc:
        return out
    cur = _to_local(start_utc, tz)
    end = _to_local(end_utc, tz)
    while cur < end:
        nxt = min(end, (cur.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)))
        out[(cur.weekday(), cur.hour)] += (nxt - cur).total_seconds()
        cur = nxt
    return out


def prime_hours_per_day(windows):
    return sum((datetime.combine(datetime.min, _t(w["end"])) - datetime.combine(datetime.min, _t(w["start"]))).seconds
               for w in windows if w.get("prime")) / 3600


def validate_windows(windows):
    errs = []
    spans = []
    for w in windows:
        try:
            a, b = _t(w["start"]), _t(w["end"])
        except (ValueError, KeyError):
            errs.append(f"{w.get('label', '?')}: use HH:MM times")
            continue
        if a >= b:
            errs.append(f"{w['label']}: start must be before end")
        spans.append((a, b, w["label"]))
    spans.sort()
    for (a1, b1, l1), (a2, b2, l2) in zip(spans, spans[1:]):
        if a2 < b1:
            errs.append(f"{l1} overlaps {l2}")
    return errs


# ---------------------------------------------------------------- sessions
def open_segment(session):
    for s in session.segments:
        if s.end is None:
            return s
    return None


def last_work_segment(session):
    for s in reversed(session.segments):
        if s.activity != "break":
            return s
    return None


def _new_segment(session, activity, attrs, now):
    seg = SessionSegment(session=session, start=now, activity=activity, channel_id=attrs.get("channel_id"),
                         vendor_id=attrs.get("vendor_id"), batch_id=attrs.get("batch_id"),
                         campaign_id=attrs.get("campaign_id"))
    db.session.add(seg)
    return seg


def running_session(user_id):
    return WorkSession.query.filter(WorkSession.user_id == user_id,
                                    WorkSession.status.in_(("running", "paused"))).first()


def start(user_id, attrs, activity="dialing", now=None):
    now = now or utcnow()
    s = running_session(user_id)
    if s:
        return s
    s = WorkSession(user_id=user_id, started_at=now, status="running", kind="prospecting",
                    batch_id=attrs.get("batch_id"), campaign_id=attrs.get("campaign_id"))
    db.session.add(s)
    db.session.flush()
    _new_segment(s, activity, attrs, now)
    return s


def pause(s, now=None):
    now = now or utcnow()
    if s.status != "running":
        return
    seg = open_segment(s)
    if seg:
        seg.end = now
    _new_segment(s, "break", {}, now)
    s.status = "paused"


def resume(s, now=None):
    now = now or utcnow()
    if s.status != "paused":
        return
    seg = open_segment(s)
    if seg:
        seg.end = now
    last = last_work_segment(s)
    attrs = {k: getattr(last, k) for k in ("channel_id", "vendor_id", "batch_id", "campaign_id")} if last else {}
    _new_segment(s, last.activity if last else "dialing", attrs, now)
    s.status = "running"


def switch(s, activity, attrs, now=None):
    """Change activity or lead-type attribution; later events are attributed to the new values."""
    now = now or utcnow()
    seg = open_segment(s)
    if seg:
        if seg.activity == activity and all(getattr(seg, k) == attrs.get(k) for k in
                                            ("channel_id", "vendor_id", "batch_id", "campaign_id")):
            return seg
        seg.end = now
    s.status = "running"
    return _new_segment(s, activity, attrs, now)


def end(s, now=None):
    now = now or utcnow()
    seg = open_segment(s)
    if seg:
        seg.end = now
    s.status = "ended"
    s.ended_at = now
    s.minutes = int(active_seconds(s, now) // 60)


def active_seconds(s, now=None):
    return sum(seg.seconds(now) for seg in s.segments if seg.activity != "break")


def break_seconds(s, now=None):
    return sum(seg.seconds(now) for seg in s.segments if seg.activity == "break")


def seconds_by_activity(s, now=None):
    out = defaultdict(float)
    for seg in s.segments:
        out[seg.activity] += seg.seconds(now)
    return out


def current_attrs(s):
    seg = open_segment(s) if s else None
    seg = seg if seg and seg.activity != "break" else (last_work_segment(s) if s else None)
    if not seg:
        return {}
    return {k: getattr(seg, k) for k in ("channel_id", "vendor_id", "batch_id", "campaign_id")}


# ---------------------------------------------------------------- event stamping
def stamp(att, lead, tz, windows, attrs=None, now=None):
    """Set time-of-day and attribution fields on a contact event."""
    when = att.at or now or utcnow()
    local = _to_local(when, tz)
    att.local_hour, att.local_dow = local.hour, local.weekday()
    att.window = window_of(local, windows)
    if lead is not None:
        ltz = lead.timezone or tz_for_state(lead.state)
        if ltz:
            try:
                att.prospect_hour = _to_local(when, ZoneInfo(ltz)).hour
            except Exception:
                att.prospect_hour = None
        attrs = attrs or {}
        att.channel_id = attrs.get("channel_id") or lead.channel_id
        att.vendor_id = attrs.get("vendor_id") or lead.vendor_id
        att.batch_id = attrs.get("batch_id") or lead.batch_id
        att.campaign_id = attrs.get("campaign_id") or lead.campaign_id
    return att


def next_attempt_no(lead_id):
    if not lead_id:
        return None
    n = db.session.query(db.func.count(ContactAttempt.id)).filter(ContactAttempt.lead_id == lead_id,
                                                                  ContactAttempt.is_dial.is_(True)).scalar()
    return (n or 0) + 1


def find_refinable(user_id, lead_id, session_id, now):
    """The latest dial that a new outcome should update instead of creating another dial."""
    q = ContactAttempt.query.filter(ContactAttempt.user_id == user_id, ContactAttempt.is_dial.is_(True),
                                    ContactAttempt.at >= now - REFINE_WINDOW)
    q = q.filter(ContactAttempt.lead_id == lead_id) if lead_id else q.filter(ContactAttempt.lead_id.is_(None),
                                                                             ContactAttempt.session_id == session_id)
    return q.order_by(ContactAttempt.at.desc(), ContactAttempt.id.desc()).first()
