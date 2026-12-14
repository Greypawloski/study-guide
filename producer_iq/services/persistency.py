"""Cohort persistency from historical status and payment records (never current status alone).

A policy is in the N-day cohort when it was placed (first premium paid; optionally also
issued-unpaid policies) and its effective date + N days is on or before the as-of date.
It persisted when, on the observation date:
  * its status per PolicyStatusHistory was not a termination, and
  * premiums paid on or before that date cover it through (observation - grace days).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from ..money import D, ZERO
from . import finance as F

CHECKPOINTS = [30, 60, 90, 180, 270, 365]
TERMINAL = {"lapsed", "cancelled", "declined", "withdrawn", "death_claim"}


class Method:
    def __init__(self, include_unpaid=False, death_claims="exclude", grace_days=31):
        self.include_unpaid = include_unpaid
        self.death_claims = death_claims  # exclude | persist | lapse
        self.grace_days = grace_days

    @classmethod
    def from_settings(cls, s):
        return cls(s.persistency_include_unpaid, s.persistency_death_claims, s.grace_days)

    def describe(self):
        base = "issued policies (paid or unpaid)" if self.include_unpaid else "placed policies (first premium collected)"
        dc = {"exclude": "removed from the cohort", "persist": "counted as persisting",
              "lapse": "counted as not persisting"}[self.death_claims]
        return (f"Cohort: {base} whose effective date is at least N days ago. A policy persists if, on the "
                f"observation date, its recorded status was in force and paid premiums covered it "
                f"(with a {self.grace_days}-day grace period). Reinstated policies count if in force on that date. "
                f"Death claims are {dc}.")


def start_date(p):
    return p.effective_date or p.issue_date


def status_on(p, on: date):
    st = None
    for h in p.history or []:
        if h.effective_date <= on:
            st = h.status
        else:
            break
    if st is None and p.issue_date and p.issue_date <= on:
        # No history recorded: fall back to the issue status, never the current status.
        st = "issued_unpaid"
    return st


def paid_through(p, on: date):
    start = start_date(p)
    if not start:
        return None
    months = sum((D(x.months_covered) for x in p.payments
                  if x.status == "paid" and x.paid_date and x.paid_date <= on), ZERO)
    if months <= 0:
        return None
    whole = int(months)
    end = F.add_months(start, whole)
    frac = months - whole
    if frac:
        end = end + timedelta(days=int(frac * 30))
    return end


def eligible(p, days: int, asof: date, m: Method) -> bool:
    s = start_date(p)
    if not s or not p.issue_date:
        return False
    if s + timedelta(days=days) > asof:
        return False
    if not m.include_unpaid and not p.first_payment_date:
        # unpaid policies never placed; they are not in the placed cohort
        return False
    return True


def persisted(p, days: int, asof: date, m: Method):
    """True / False, or None when the policy is excluded from this cohort."""
    if not eligible(p, days, asof, m):
        return None
    obs = start_date(p) + timedelta(days=days)
    st = status_on(p, obs)
    if st == "death_claim":
        return {"exclude": None, "persist": True, "lapse": False}[m.death_claims]
    if st is None or st in TERMINAL:
        return False
    pt = paid_through(p, obs)
    if pt is None:
        return False
    return pt + timedelta(days=m.grace_days) >= obs


def rate(policies, days, asof, m: Method):
    n = k = 0
    for p in policies:
        r = persisted(p, days, asof, m)
        if r is None:
            continue
        n += 1
        k += 1 if r else 0
    return {"days": days, "n": n, "persisted": k, "rate": (Decimal(k) * 100 / n) if n else None}


def curve(policies, asof, m: Method, checkpoints=CHECKPOINTS):
    return [rate(policies, d, asof, m) for d in checkpoints]


def by_group(policies, keyfunc, asof, m: Method, checkpoints=CHECKPOINTS):
    groups = defaultdict(list)
    for p in policies:
        groups[keyfunc(p) or "Unassigned"].append(p)
    return {g: curve(ps, asof, m, checkpoints) for g, ps in sorted(groups.items(), key=lambda kv: str(kv[0]))}


def cohort_heatmap(policies, asof, m: Method, checkpoints=CHECKPOINTS):
    """Rows = issue month, columns = checkpoints."""
    groups = defaultdict(list)
    for p in policies:
        if p.issue_date:
            groups[p.issue_date.strftime("%Y-%m")].append(p)
    return [(month, curve(ps, asof, m, checkpoints)) for month, ps in sorted(groups.items())]


def lapse_timing(policies):
    """Histogram of the policy month in which terminations happened."""
    hist = defaultdict(int)
    for p in policies:
        term = None
        for h in p.history or []:
            if h.status in ("lapsed", "cancelled"):
                term = h.effective_date
        s = start_date(p)
        if term and s:
            hist[F.months_between(s, term) + 1] += 1
    return dict(sorted(hist.items()))
