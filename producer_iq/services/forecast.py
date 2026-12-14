"""Goals, reverse-engineered production plans, pace, the lead-purchase break-even calculator and
the capital-allocation simulator. Everything here is a projection, never a realized result."""
import calendar
import math
from datetime import date, timedelta
from decimal import Decimal

from ..money import D, ZERO, q2

DEFAULT_ASSUMPTIONS = {  # used when history is thin (percent)
    "contact_rate": 45, "booking_rate": 40, "show_rate": 75, "close_rate": 45,
    "placement_rate": 80, "avg_ap": 1100, "cost_per_lead": 30, "contacts_per_call": 15,
    "fy_rate": 100, "advance_pct": 75, "chargeback_rate": 15, "cb_share": 65,
}
SCENARIO_FACTORS = {"conservative": (Decimal("0.8"), Decimal("1.3")),
                    "baseline": (Decimal("1"), Decimal("1")),
                    "optimistic": (Decimal("1.15"), Decimal("0.8"))}


# ---------------------------------------------------------------- calendar
def working_days(start: date, end: date, workdays="01234", holidays=()):
    hol = {date.fromisoformat(h) if isinstance(h, str) else h for h in holidays}
    n, d = 0, start
    while d <= end:
        if str(d.weekday()) in workdays and d not in hol:
            n += 1
        d += timedelta(days=1)
    return n


def month_bounds(d: date):
    return d.replace(day=1), d.replace(day=calendar.monthrange(d.year, d.month)[1])


def pace(actual_mtd, today: date, workdays="01234", holidays=()):
    """Projected month-end value from month-to-date production per elapsed working day."""
    first, last = month_bounds(today)
    elapsed = working_days(first, today, workdays, holidays)
    total = working_days(first, last, workdays, holidays)
    remaining = working_days(today + timedelta(days=1), last, workdays, holidays)
    if elapsed == 0:
        return {"elapsed": 0, "total": total, "remaining": remaining, "projected": None, "per_day": None}
    per_day = D(actual_mtd) / elapsed
    return {"elapsed": elapsed, "total": total, "remaining": remaining,
            "projected": q2(per_day * total), "per_day": q2(per_day)}


# ---------------------------------------------------------------- reverse production plan
def _p(x):
    return D(x) / 100


def production_plan(goal_ap, a: dict, working_days_in_month=21, weekly_hours=45, opex=0):
    """Work backward from an issued-AP goal to the activity required.

    a: contact_rate, booking_rate, show_rate, close_rate, placement_rate (percent), avg_ap,
       cost_per_lead, contacts_per_call (contacts per 100 calls), fy_rate, advance_pct,
       chargeback_rate, cb_share.
    """
    goal_ap = D(goal_ap)
    avg_ap = D(a["avg_ap"]) or D(1)
    policies = goal_ap / avg_ap
    apps = policies / (_p(a["placement_rate"]) or D(1))
    presentations = apps / (_p(a["close_rate"]) or D(1))
    appts = presentations / (_p(a["show_rate"]) or D(1))
    contacts = appts / (_p(a["booking_rate"]) or D(1))
    leads = contacts / (_p(a["contact_rate"]) or D(1))
    calls = contacts / (_p(a["contacts_per_call"]) or D(1))
    budget = leads.to_integral_value(rounding="ROUND_CEILING") * D(a["cost_per_lead"])
    gross = goal_ap * _p(a["fy_rate"])
    advances = gross * _p(a["advance_pct"])
    reserve = advances * _p(a["chargeback_rate"]) * _p(a["cb_share"])
    wd = max(int(working_days_in_month), 1)
    weeks = Decimal(wd) / 5
    ceil = lambda x: int(math.ceil(float(x)))
    return {
        "policies": ceil(policies), "applications": ceil(apps), "presentations": ceil(presentations),
        "appointments": ceil(appts), "contacts": ceil(contacts), "leads": ceil(leads), "calls": ceil(calls),
        "daily": {"calls": ceil(calls / wd), "contacts": ceil(contacts / wd), "ap": q2(goal_ap / wd),
                  "appointments": round(float(appts / wd), 1)},
        "weekly": {"appointments": ceil(appts / weeks), "applications": ceil(apps / weeks),
                   "ap": q2(goal_ap / weeks), "leads": ceil(leads / weeks)},
        "budget": q2(budget), "gross_commission": q2(gross), "advances": q2(advances),
        "reserve": q2(reserve), "opex": q2(opex),
        "net_cash": q2(advances - reserve - budget - D(opex)),
    }


def plan_scenarios(goal_ap, a, **kw):
    out = {}
    for name, (rate_f, cb_f) in SCENARIO_FACTORS.items():
        b = dict(a)
        for k in ("contact_rate", "booking_rate", "show_rate", "close_rate", "placement_rate"):
            b[k] = min(D(100), D(a[k]) * rate_f)
        b["chargeback_rate"] = min(D(100), D(a["chargeback_rate"]) * cb_f)
        out[name] = production_plan(goal_ap, b, **kw)
    return out


# ---------------------------------------------------------------- break-even calculator
BE_FIELDS = [
    ("leads", "Leads purchased", 50), ("cpl", "Cost per lead ($)", 35),
    ("contact_rate", "Contact rate (%)", 45), ("booking_rate", "Appointment booking rate (% of contacts)", 45),
    ("show_rate", "Appointment show rate (%)", 75), ("app_rate", "Application rate (% of appointments held)", 50),
    ("placement_rate", "Placement rate (% of applications issued & paid)", 75),
    ("avg_ap", "Average annualized premium ($)", 1400), ("fy_rate", "First-year commission (%)", 100),
    ("advance_pct", "Advance (%)", 75), ("chargeback_rate", "Chargeback rate (% of paid policies)", 15),
    ("cb_share", "Average share of advance charged back (%)", 65),
    ("opex", "Operating expenses for this purchase ($)", 150), ("hours", "Working hours", 40),
    ("horizon", "Horizon (months)", 12), ("delay_days", "Commission payment delay (days)", 14),
]


def break_even(i: dict):
    n = D(i["leads"])
    cpl = D(i["cpl"])
    invest = q2(n * cpl)
    contacts = n * _p(i["contact_rate"])
    appts = contacts * _p(i["booking_rate"])
    held = appts * _p(i["show_rate"])
    apps = held * _p(i["app_rate"])
    paid = apps * _p(i["placement_rate"])
    ap = paid * D(i["avg_ap"])
    fyc_per = D(i["avg_ap"]) * _p(i["fy_rate"])
    adv_per = fyc_per * _p(i["advance_pct"])
    adv_months = max(1, round(12 * float(_p(i["advance_pct"])))) if D(i["advance_pct"]) > 0 else 0
    h = max(1, min(int(D(i["horizon"])), 36))
    cb = _p(i["chargeback_rate"])
    share = _p(i["cb_share"])
    persist = 1 - cb
    deferred_per = fyc_per - adv_per
    span = 12 - adv_months
    deferred_frac = D(max(0, min(h, 12) - adv_months)) / span if span > 0 else D(1)
    # cash per paid policy within the horizon
    cash_per = adv_per + deferred_per * persist * deferred_frac - adv_per * cb * share
    earned_per = fyc_per * D(min(h, 12)) / 12 * persist + adv_per * cb * (1 - share)
    advances = paid * adv_per
    cb_losses = paid * adv_per * cb * share
    earned = paid * earned_per
    opex = D(i["opex"])
    net_cash = paid * cash_per - invest - opex
    earned_profit = earned - invest - opex
    hours = D(i["hours"])
    be_paid = ((invest + opex) / cash_per) if cash_per > 0 else None
    out = {
        "investment": invest, "contacts": contacts, "appointments": appts, "held": held,
        "applications": apps, "paid": paid, "ap": q2(ap), "advances": q2(advances),
        "earned": q2(earned), "chargeback_losses": q2(cb_losses), "reserve": q2(cb_losses),
        "net_cash": q2(net_cash), "earned_profit": q2(earned_profit),
        "roi": (net_cash * 100 / invest) if invest > 0 else None,
        "profit_per_hour": q2(net_cash / hours) if hours > 0 else None,
        "be_paid": be_paid, "be_conversion": (be_paid * 100 / n) if (be_paid is not None and n) else None,
        "max_cpl": q2((paid * cash_per - opex) / n) if n else None,
        "cash_per_paid": q2(cash_per),
    }
    out["curve"], out["recover_month"] = cash_curve(i, paid, adv_per, deferred_per, adv_months, cb, share, persist, invest, opex, h)
    return out


def cash_curve(i, paid, adv_per, deferred_per, adv_months, cb, share, persist, invest, opex, h):
    """Monthly cumulative cash: advances arrive after the work month plus the payment delay,
    chargebacks spread over the advance months, deferred commission in months after the advance."""
    delay_m = 1 + int(D(i.get("delay_days", 14)) // 30)
    months = max(h, 1)
    flows = [ZERO] * (months + 1)
    flows[0] -= invest
    for mth in range(1, months + 1):
        flows[mth] -= D(opex) / months
    if delay_m <= months:
        flows[delay_m] += paid * adv_per
    cb_total = paid * adv_per * cb * share
    spread = list(range(delay_m + 1, min(months, delay_m + max(adv_months, 1)) + 1))
    for mth in spread:
        flows[mth] -= cb_total / len(spread)
    span = 12 - adv_months
    if span > 0:
        for k in range(1, span + 1):
            mth = delay_m + adv_months + k - 1
            if mth <= months:
                flows[mth] += paid * deferred_per * persist / span
    cum, curve, rec = ZERO, [], None
    for mth, f in enumerate(flows):
        cum += f
        curve.append((mth, q2(cum)))
        if rec is None and mth > 0 and cum >= 0:
            rec = mth
    return curve, rec


def be_scenarios(i):
    out = {}
    for name, (rate_f, cb_f) in SCENARIO_FACTORS.items():
        b = dict(i)
        for k in ("contact_rate", "booking_rate", "show_rate", "app_rate", "placement_rate"):
            b[k] = min(D(100), D(i[k]) * rate_f)
        b["chargeback_rate"] = min(D(100), D(i["chargeback_rate"]) * cb_f)
        out[name] = break_even(b)
    out["custom"] = break_even(i)
    return out


# ---------------------------------------------------------------- capital allocation
class Channel:
    """Per-lead economics for one acquisition channel (from history or manual inputs)."""

    def __init__(self, key, label, cpl, paid_rate, avg_ap, fy_rate=100, advance_pct=75, cb_rate=15,
                 cb_share=65, hours_per_lead=1, available=500, min_qty=1, sample=0, ci=None,
                 delay_days=14, decay=Decimal("0.25"), source="manual"):
        self.key, self.label = key, label
        self.cpl = D(cpl)
        self.paid_rate = D(paid_rate) / 100  # paid policies per lead
        self.avg_ap = D(avg_ap)
        self.fy_rate, self.advance_pct = D(fy_rate), D(advance_pct)
        self.cb_rate, self.cb_share = D(cb_rate) / 100, D(cb_share) / 100
        self.hours_per_lead = D(hours_per_lead)
        self.available = int(available or 0)
        self.min_qty = max(1, int(min_qty or 1))
        self.sample = int(sample or 0)
        self.ci = ci  # (low%, high%) for paid_rate
        self.delay_days = int(delay_days or 0)
        self.decay = D(decay)
        self.source = source

    def per_policy(self):
        fyc = self.avg_ap * self.fy_rate / 100
        adv = fyc * self.advance_pct / 100
        persist = 1 - self.cb_rate
        cash = adv + (fyc - adv) * persist - adv * self.cb_rate * self.cb_share
        earned = fyc * persist + adv * self.cb_rate * (1 - self.cb_share)
        exposure = adv * self.cb_rate * self.cb_share
        return {"fyc": fyc, "adv": adv, "cash": cash, "earned": earned, "exposure": exposure}

    def quality(self, q):
        """Average conversion multiplier when buying q leads: later leads convert worse
        (diminishing returns), reaching (1 - decay) at the availability cap."""
        cap = max(self.available, 1)
        return max(D("0.1"), 1 - self.decay * D(q) / (2 * cap))

    def outcome(self, q, rate_override=None):
        q = int(q)
        base = self.paid_rate if rate_override is None else D(rate_override) / 100
        paid = D(q) * base * self.quality(q)
        pp = self.per_policy()
        cost = D(q) * self.cpl
        hours = D(q) * self.hours_per_lead
        cash = paid * pp["cash"]
        early = paid * pp["adv"] if self.delay_days <= 60 else ZERO
        return {"leads": q, "cost": cost, "paid": paid, "ap": paid * self.avg_ap,
                "advances": paid * pp["adv"], "earned": paid * pp["earned"], "exposure": paid * pp["exposure"],
                "cash": cash, "profit": cash - cost, "hours": hours, "early_cash": early}


OBJECTIVES = {
    "profit": "Maximum expected net profit",
    "profit_per_hour": "Maximum profit per working hour",
    "issued_ap": "Maximum issued annualized premium",
    "earned": "Maximum earned commission",
    "min_exposure": "Minimum chargeback exposure (per $ of profit)",
    "recovery": "Fastest recovery of invested capital",
    "efficiency": "Maximum capital efficiency (profit per $ invested)",
}


def _score(obj, delta):
    cost = delta["cost"] or D("0.01")
    if obj == "profit":
        return delta["profit"]
    if obj == "profit_per_hour":
        return delta["profit"] / (delta["hours"] or D("0.01"))
    if obj == "issued_ap":
        return delta["ap"]
    if obj == "earned":
        return delta["earned"]
    if obj == "min_exposure":
        return delta["profit"] / (delta["exposure"] + D(1))
    if obj == "recovery":
        return delta["early_cash"] / cost
    if obj == "efficiency":
        return delta["profit"] / cost
    raise ValueError(obj)


def optimize(channels, budget, objective="profit", reserve_pct=0, max_hours=None):
    """Greedy marginal allocation in lots of each channel's minimum purchase quantity.

    Diminishing returns make marginal value decline as volume grows, so greedy marginal
    allocation is a sound heuristic. Lots that lose money are never bought (except when the
    objective is premium or earned commission, which are volume measures)."""
    deployable = D(budget) * (1 - D(reserve_pct) / 100)
    qty = {c.key: 0 for c in channels}
    spent, hours = ZERO, ZERO
    allow_loss = objective in ("issued_ap", "earned")
    while True:
        best, best_s = None, None
        for c in channels:
            lot = c.min_qty
            if qty[c.key] + lot > c.available:
                continue
            cost = lot * c.cpl
            if spent + cost > deployable:
                continue
            cur, nxt = c.outcome(qty[c.key]), c.outcome(qty[c.key] + lot)
            delta = {k: nxt[k] - cur[k] for k in nxt}
            if max_hours is not None and hours + delta["hours"] > D(max_hours):
                continue
            if not allow_loss and delta["profit"] <= 0:
                continue
            s = _score(objective, delta)
            if best_s is None or s > best_s:
                best, best_s = c, s
        if best is None:
            break
        qty[best.key] += best.min_qty
        spent += best.min_qty * best.cpl
        hours += best.min_qty * best.hours_per_lead
    return qty


def allocation_from_pct(channels, budget, pcts, reserve_pct=0):
    deployable = D(budget) * (1 - D(reserve_pct) / 100)
    qty = {}
    for c in channels:
        amount = deployable * D(pcts.get(c.key, 0)) / 100
        q = int(amount / c.cpl) if c.cpl > 0 else 0
        q = (q // c.min_qty) * c.min_qty
        qty[c.key] = min(q, c.available)
    return qty


def evaluate(channels, qty, max_hours=None):
    """Totals for an allocation with low / base / high ranges from each channel's
    conversion confidence interval."""
    tot = {k: ZERO for k in ("cost", "paid", "ap", "advances", "earned", "exposure", "cash", "profit", "hours")}
    low = high = ZERO
    lines, notes = [], []
    for c in channels:
        q = qty.get(c.key, 0)
        if not q:
            continue
        o = c.outcome(q)
        for k in tot:
            tot[k] += o[k]
        if c.ci:
            lo = c.outcome(q, c.ci[0])["profit"]
            hi = c.outcome(q, c.ci[1])["profit"]
        else:
            lo, hi = o["profit"] * D("0.5"), o["profit"] * D("1.5")
        low += min(lo, hi)
        high += max(lo, hi)
        lines.append({"channel": c, "leads": q, **{k: q2(v) if k not in ("paid",) else v for k, v in o.items()},
                      "low": q2(lo), "high": q2(hi)})
        if c.sample < 30:
            notes.append(f"{c.label}: based on {c.sample} historical leads — treat as a rough estimate.")
        if q >= c.available:
            notes.append(f"{c.label}: capped by lead availability ({c.available}).")
        if c.source == "manual":
            notes.append(f"{c.label}: uses manual assumptions, not your history.")
    out = {k: q2(v) if k != "paid" else v for k, v in tot.items()}
    out["profit_low"], out["profit_high"] = q2(low), q2(high)
    out["roi"] = (tot["profit"] * 100 / tot["cost"]) if tot["cost"] > 0 else None
    out["profit_per_hour"] = q2(tot["profit"] / tot["hours"]) if tot["hours"] > 0 else None
    out["lines"] = lines
    if max_hours is not None and tot["hours"] > D(max_hours):
        notes.append(f"Requires {tot['hours']:.0f} hours, more than the {max_hours} available.")
    out["notes"] = notes
    return out
