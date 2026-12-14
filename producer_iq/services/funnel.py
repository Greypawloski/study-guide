"""Lead milestones and conversion metrics. Every lead is counted at most once per milestone,
and every application / policy once, regardless of how many stage moves were recorded."""
import math
from collections import Counter, defaultdict
from decimal import Decimal

FORWARD = ["new", "attempted", "contacted", "qualified", "appt_set", "appt_done", "app_started",
           "app_submitted", "underwriting", "approved", "issued", "first_premium", "active"]
RANK = {s: i for i, s in enumerate(FORWARD)}
from .dialing import NOT_REACHED, PICKUP

CONTACT_OUTCOMES = (set(PICKUP) - NOT_REACHED) | {"contacted"}


def _d(x):
    return x.date() if hasattr(x, "date") and callable(x.date) else x


def _ok(when, until):
    return until is None or (when is not None and _d(when) <= until)


def max_rank(lead, until=None):
    stages = [h.to_stage for h in (lead.stage_history or []) if _ok(h.at, until)]
    if until is None:
        stages.append(lead.status)
    return max((RANK.get(s, -1) for s in stages), default=-1)


def issued_policy(p, until=None):
    return bool(p.issue_date and p.status not in ("pending", "approved", "declined", "withdrawn")
                and _ok(p.issue_date, until))


def paid_policy(p, until=None):
    return bool(issued_policy(p, until) and p.first_payment_date and _ok(p.first_payment_date, until))


def lead_apps(lead, until=None):
    """Submitted applications (written-but-unsubmitted applications are excluded)."""
    return [a for a in lead.applications if a.submitted_date and _ok(a.submitted_date, until)]


def milestones(lead, until=None):
    """Which funnel milestones this lead reached (optionally only events on/before ``until``,
    which is how equal-observation-window comparisons are made)."""
    r = max_rank(lead, until)
    apps = lead_apps(lead, until)
    pols = list(lead.policies)
    appts = [a for a in lead.appointments if _ok(a.scheduled_at, until)]
    attempts = [a for a in lead.attempts if _ok(a.at, until)]
    has_app = bool(apps)
    issued = any(issued_policy(p, until) for p in pols)
    paid = any(paid_policy(p, until) for p in pols)
    pres = [p for p in lead.presentations if _ok(p.at, until)]
    appt_done = any(a.status == "completed" for a in appts) or r >= RANK["appt_done"]
    appt_set = bool(appts) or r >= RANK["appt_set"]
    first_contact_ok = lead.first_contact_date and _ok(lead.first_contact_date, until)
    contacted = (bool(first_contact_ok) or r >= RANK["contacted"] or appt_set or has_app or bool(pres)
                 or any(a.outcome in CONTACT_OUTCOMES for a in attempts))
    worked = contacted or bool(attempts) or r >= RANK["attempted"]
    qualified = r >= RANK["qualified"] or appt_set or has_app or bool(pres)
    return {
        "lead": True, "worked": worked, "contacted": contacted, "qualified": qualified,
        "appt_set": appt_set, "appt_done": appt_done, "presentation": appt_done or has_app or bool(pres),
        "application": has_app, "issued": issued, "paid": paid,
    }


def counts(leads, until_fn=None):
    c = Counter()
    for l in leads:
        until = until_fn(l) if until_fn else None
        for k, v in milestones(l, until).items():
            if v:
                c[k] += 1
        apps = lead_apps(l, until)
        c["applications"] += len(apps)
        c["apps_issued"] += sum(1 for a in apps if a.policy and issued_policy(a.policy, until))
        c["apps_paid"] += sum(1 for a in apps if a.policy and paid_policy(a.policy, until))
    for k in ("lead", "worked", "contacted", "qualified", "appt_set", "appt_done", "presentation",
              "application", "issued", "paid", "applications", "apps_issued", "apps_paid"):
        c.setdefault(k, 0)
    return c


def wilson(k, n, z=1.96):
    """95% Wilson score interval (percent)."""
    if not n or k > n or k < 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(max(0, centre - half) * 100, 1), round(min(1, centre + half) * 100, 1))


def ratio(k, n):
    return {"k": k, "n": n, "rate": (Decimal(k) * 100 / n) if n else None, "ci": wilson(k, n)}


def rates(c):
    return {
        "contact_rate": ratio(c["contacted"], c["lead"]),
        "qualification_rate": ratio(c["qualified"], c["contacted"]),
        "booking_rate": ratio(c["appt_set"], c["contacted"]),
        "show_rate": ratio(c["appt_done"], c["appt_set"]),
        "app_rate": ratio(c["application"], c["lead"]),
        "closing_rate": ratio(c["application"], c["presentation"]),
        "placement_rate": ratio(c["apps_paid"], c["applications"]),
        "issue_rate": ratio(c["apps_issued"], c["applications"]),
        "worked_rate": ratio(c["worked"], c["lead"]),
        "issued_conversion": ratio(c["issued"], c["lead"]),
        "paid_conversion": ratio(c["paid"], c["lead"]),
    }


# ---------------------------------------------------------------- pipeline timing
def stage_durations(leads, now):
    """Average days spent in each stage (completed stays and the current open stay)."""
    tot, cnt = defaultdict(float), Counter()
    for l in leads:
        hist = list(l.stage_history or [])
        for i, h in enumerate(hist):
            end = hist[i + 1].at if i + 1 < len(hist) else now
            days = (end - h.at).total_seconds() / 86400
            if days >= 0:
                tot[h.to_stage] += days
                cnt[h.to_stage] += 1
    return {s: (tot[s] / cnt[s]) for s in cnt}


def stage_conversion(leads):
    reached = Counter()
    for l in leads:
        r = max_rank(l)
        for i in range(r + 1):
            reached[FORWARD[i]] += 1
    out = []
    for a, b in zip(FORWARD, FORWARD[1:]):
        out.append((a, b, reached[a], reached[b], (Decimal(reached[b]) * 100 / reached[a]) if reached[a] else None))
    return out


def _avg(xs):
    xs = [x for x in xs if x is not None and x >= 0]
    return (sum(xs) / len(xs)) if xs else None


def cycle_times(leads):
    to_close, app_issue, issue_pay = [], [], []
    for l in leads:
        apps = sorted((a for a in l.applications if a.submitted_date), key=lambda a: a.submitted_date)
        if apps:
            to_close.append((apps[0].submitted_date - l.acquired_date).days)
        for a in apps:
            p = a.policy
            if p and p.issue_date:
                app_issue.append((p.issue_date - a.submitted_date).days)
                if p.first_payment_date:
                    issue_pay.append((p.first_payment_date - p.issue_date).days)
    return {"to_close": _avg(to_close), "app_to_issue": _avg(app_issue), "issue_to_pay": _avg(issue_pay),
            "n_close": len(to_close), "n_issue": len(app_issue), "n_pay": len(issue_pay)}


def reasons(leads):
    lost = Counter(l.lost_reason.name for l in leads if l.lost_reason)
    declined = Counter(a.decline_reason.name for l in leads for a in l.applications if a.decline_reason)
    appt = Counter(a.cancel_reason.name for l in leads for a in l.appointments if a.cancel_reason)
    return {"lost": lost.most_common(), "declined": declined.most_common(), "appt_cancel": appt.most_common()}
