"""Dial-based reverse production calculator and the daily performance planner. Projections only."""
import math
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from ..money import D, ZERO, q2
from . import dialing as DL
from . import forecast as FC
from . import kpi as K

DEFAULTS = {  # percent unless noted; editable, used when history is thin
    "pickup_ratio": 12, "pickup_conversion": 15, "immediate_share": 40, "show_rate": 75,
    "presentation_completion": 95, "closing_ratio": 35, "apps_per_close": Decimal("1.05"),
    "submission_rate": 95, "avg_ap": 1200, "issue_rate": 82, "placement_rate": 75, "dials_per_hour": 45,
}
LABELS = {
    "pickup_ratio": "Pickup ratio (%)", "pickup_conversion": "Pickup → appt/presentation (%)",
    "immediate_share": "Share of opportunities presented on the first call (%)", "show_rate": "Appointment show rate (%)",
    "presentation_completion": "Held appointments that become full presentations (%)", "closing_ratio": "Closing ratio (%)",
    "apps_per_close": "Applications per close", "submission_rate": "Written apps submitted (%)",
    "avg_ap": "Average submitted AP ($)", "issue_rate": "Submitted → issued (%)",
    "placement_rate": "Submitted → issued & paid (%)", "dials_per_hour": "Dials per dialing hour",
}
HISTORY_KEYS = {"pickup_ratio": "pickup_ratio", "pickup_conversion": "pickup_conversion", "show_rate": "show_rate",
                "closing_ratio": "closing_ratio", "avg_ap": "avg_submitted_ap", "placement_rate": "placement_rate",
                "dials_per_hour": "dials_per_hour", "apps_per_close": "apps_per_close"}


def assumptions_from(k_hist, benchmarks_mid, overrides):
    """History when the sample is large enough, else the benchmark midpoint, else the default.
    Manual overrides always win."""
    out, src = {}, {}
    for key, default in DEFAULTS.items():
        val, s = D(default), "default"
        hk = HISTORY_KEYS.get(key)
        if k_hist and hk:
            v, n = K.value_of(k_hist, hk), K.sample_of(k_hist, hk)
            if key == "dials_per_hour":
                n = k_hist.get("event_dials")
            if key == "apps_per_close":
                n = k_hist.get("closes")
            if v is not None and (n or 0) >= K.MIN_SAMPLE:
                val, s = D(v), f"history (n={n})"
            elif key in benchmarks_mid:
                val, s = D(benchmarks_mid[key]), "benchmark"
        elif key in benchmarks_mid:
            val, s = D(benchmarks_mid[key]), "benchmark"
        if overrides.get(key) not in (None, ""):
            try:
                val, s = D(overrides[key]), "manual"
            except ValueError:
                pass
        out[key], src[key] = val, s
    if k_hist:
        pres = k_hist.get("presentations") or 0
        imm = k_hist.get("immediate_presentations") or 0
        if pres >= K.MIN_SAMPLE and overrides.get("immediate_share") in (None, ""):
            out["immediate_share"], src["immediate_share"] = D(imm) * 100 / pres, f"history (n={pres})"
    return out, src


def _p(x):
    x = D(x) / 100
    return x if x > 0 else D("0.0001")


def _ceil(x):
    return int(math.ceil(float(x))) if x is not None else None


def dial_plan(target_ap, a, basis="submitted"):
    """Work back from an AP goal to dials. basis: submitted | issued | paid."""
    t = D(target_ap)
    sub_ap = t if basis == "submitted" else t / (_p(a["issue_rate"]) if basis == "issued" else _p(a["placement_rate"]))
    apps = sub_ap / (D(a["avg_ap"]) or D(1))
    written = apps / _p(a["submission_rate"])
    closes = written / (D(a["apps_per_close"]) or D(1))
    pres = closes / _p(a["closing_ratio"])
    imm = pres * _p(a["immediate_share"]) if D(a["immediate_share"]) > 0 else ZERO
    from_appts = pres - imm
    appts = from_appts / (_p(a["show_rate"]) * _p(a["presentation_completion"]))
    opportunities = imm + appts
    pickups = opportunities / _p(a["pickup_conversion"])
    dials = pickups / _p(a["pickup_ratio"])
    hours = dials / (D(a["dials_per_hour"]) or D(1))
    return {"submitted_ap": q2(sub_ap), "applications": _ceil(apps), "written": _ceil(written), "closes": _ceil(closes),
            "presentations": _ceil(pres), "immediate": _ceil(imm), "appointments": _ceil(appts),
            "opportunities": _ceil(opportunities), "pickups": _ceil(pickups), "dials": _ceil(dials),
            "dial_hours": q2(hours), "raw": {"dials": dials, "pickups": pickups, "appointments": appts,
                                              "presentations": pres, "closes": closes, "applications": apps,
                                              "hours": hours}}


def scenarios(target, a, basis):
    out = {}
    for name, (rf, _) in FC.SCENARIO_FACTORS.items():
        b = dict(a)
        for k in ("pickup_ratio", "pickup_conversion", "show_rate", "closing_ratio", "placement_rate", "issue_rate"):
            b[k] = min(D(100), D(a[k]) * rf)
        out[name] = dial_plan(target, b, basis)
    out["custom"] = dial_plan(target, a, basis)
    return out


# ---------------------------------------------------------------- daily planner
def _weights(day, last, workdays, holidays, planner):
    hol = {date.fromisoformat(h) for h in holidays}
    out = []
    d = day
    while d <= last:
        if str(d.weekday()) in workdays and d not in hol:
            w = D(str(planner.get("weekend_weight", 0.5))) if d.weekday() >= 5 else D(str(planner.get("weekday_weight", 1)))
            out.append((d, w))
        d += timedelta(days=1)
    return out


def remaining_prime_hours_today(now_local, windows):
    total = 0.0
    for w in windows:
        if not w.get("prime"):
            continue
        st = datetime.combine(now_local.date(), DL._t(w["start"]), tzinfo=now_local.tzinfo)
        en = datetime.combine(now_local.date(), DL._t(w["end"]), tzinfo=now_local.tzinfo)
        total += max(0.0, (en - max(st, now_local)).total_seconds())
    return Decimal(str(round(total / 3600, 2)))


def daily(goal_ap, mtd_ap, today_done, a, now_local, workdays, holidays, planner, windows):
    """Today's targets: remaining monthly AP spread over remaining (weighted) working days."""
    today = now_local.date()
    first = today.replace(day=1)
    last = FC.month_bounds(today)[1]
    goal_ap, mtd_ap = D(goal_ap or 0), D(mtd_ap or 0)
    remaining_month = max(ZERO, goal_ap - mtd_ap)
    today_ap_done = D(today_done.get("submitted_ap") or 0)
    remaining_before_today = remaining_month + today_ap_done  # what was left at the start of today
    ws = _weights(today, last, workdays, holidays, planner)
    total_w = sum((w for _, w in ws), ZERO)
    today_w = next((w for d, w in ws if d == today), ZERO)
    today_target = q2(remaining_before_today * today_w / total_w) if total_w > 0 else ZERO
    req = dial_plan(today_target, a) if today_target > 0 else None
    def rem(key, done_key):
        if not req:
            return 0
        return max(0, req[key] - int(today_done.get(done_key) or 0))
    out = {
        "goal": goal_ap, "mtd": mtd_ap, "remaining_month": remaining_month, "today_target": today_target,
        "remaining_today_ap": max(ZERO, today_target - today_ap_done), "working_day": today_w > 0,
        "days_left": len(ws), "req": req,
        "remaining": {"dials": rem("dials", "dials"), "pickups": rem("pickups", "pickups"),
                      "appointments": rem("appointments", "appointments"), "presentations": rem("presentations", "presentations"),
                      "closes": rem("closes", "closes"), "applications": rem("applications", "applications")},
        "prime_left": remaining_prime_hours_today(now_local, windows),
        "hours_needed": q2(D(rem("dials", "dials")) / (D(a["dials_per_hour"]) or 1)) if req else ZERO,
    }
    return out
