"""Cohort profitability engine (lead sources, channels, vendors, batches, rounds, territories...).

Attribution rules (no dollar is counted twice):
  * Acquisition cost = sum of lead costs (batches and mailing rounds push their cost down to leads).
  * Direct expenses tagged to a batch / campaign / lead source (excluding categories that merely
    mirror acquisition costs already on leads) are spread evenly over the matching leads.
  * Shared operating expenses with an allocation rule are spread over all leads in the analysis
    by lead count, attributable hours or paid policies.
  * Working hours from work sessions tagged to a batch / campaign / source / sales method /
    territory are spread evenly over matching leads.
Commission figures come from each lead's policies via the commission ledger.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from statistics import mean, pstdev

from ..money import D, ZERO, q2
from . import finance as F
from . import funnel as FN
from . import ledger as L
from . import persistency as P

ROUND_LABELS = {1: "1st mailer (first response)", 2: "2nd mailer (second chance)", 3: "3rd+ mailer"}


def _round_key(l):
    r = l.solicitation_round
    if not r:
        return None, None
    r = min(int(r), 3)
    return r, ROUND_LABELS[r]


def _attr(obj, name):
    return (obj.id, getattr(obj, name)) if obj is not None else (None, None)


DIMENSIONS = {
    "channel": ("Lead classification", lambda l: _attr(l.channel, "name")),
    "source": ("Lead source", lambda l: _attr(l.source, "name")),
    "medium": ("Analog vs. digital", lambda l: ((l.source.channel, l.source.channel.title()) if l.source else (None, None))),
    "vendor": ("Vendor", lambda l: _attr(l.vendor, "name")),
    "batch": ("Lead batch", lambda l: _attr(l.batch, "name")),
    "campaign": ("Campaign", lambda l: _attr(l.campaign, "name")),
    "method": ("Acquisition method", lambda l: _attr(l.method, "name")),
    "category": ("Lead category", lambda l: _attr(l.category, "name")),
    "round": ("Solicitation round", _round_key),
    "freshness": ("Lead freshness", lambda l: ((l.freshness, l.freshness.title()) if l.freshness else (None, None))),
    "exclusive": ("Exclusivity", lambda l: (("excl", "Exclusive") if l.exclusive else ("shared", "Shared"))),
    "sales_method": ("Sales method", lambda l: _attr(l.sales_method, "name")),
    "territory": ("Sales territory", lambda l: _attr(l.territory, "name")),
    "state": ("State", lambda l: ((l.state, l.state) if l.state else (None, None))),
    "county": ("County", lambda l: (((l.county, l.state), f"{l.county}, {l.state or ''}".strip(", ")) if l.county else (None, None))),
    "city": ("City", lambda l: (((l.city or "").title(), f"{(l.city or '').title()}, {l.state or ''}".strip(", ")) if l.city else (None, None))),
    "zip": ("ZIP code", lambda l: ((l.zip[:5], l.zip[:5]) if l.zip else (None, None))),
    "zip3": ("ZIP area (first 3 digits)", lambda l: ((l.zip[:3], f"{l.zip[:3]}xx") if l.zip else (None, None))),
}


def mirror_category(expense):
    return bool(expense.category and expense.category.meta == "acq_mirror")


@dataclass
class Context:
    leads: list
    expenses: list
    sessions: list
    asof: date
    method: P.Method
    horizon_days: int | None = None
    min_sample: int = 30
    cost_per_lead: dict = field(default_factory=dict)
    direct_cost: dict = field(default_factory=dict)
    alloc_cost: dict = field(default_factory=dict)
    hours: dict = field(default_factory=dict)
    unattributed_expense: Decimal = ZERO
    overhead: Decimal = ZERO
    unattributed_hours: Decimal = ZERO
    _money: dict = field(default_factory=dict)

    def until(self, lead):
        if self.horizon_days is None:
            return None
        return min(self.asof, lead.acquired_date + timedelta(days=self.horizon_days))

    def lead_asof(self, lead):
        return self.until(lead) or self.asof

    def money(self, policy, lead):
        key = (policy.id, lead.id)
        if key not in self._money:
            self._money[key] = L.policy_money(policy, self.lead_asof(lead))
        return self._money[key]


def _match(obj, lead):
    """Does a tagged expense / work-session segment apply to this lead? Most specific tag wins."""
    if getattr(obj, "batch_id", None):
        return lead.batch_id == obj.batch_id
    if getattr(obj, "mailing_round_id", None):
        return lead.mailing_round_id == obj.mailing_round_id
    if getattr(obj, "campaign_id", None):
        return lead.campaign_id == obj.campaign_id
    if getattr(obj, "channel_id", None):
        return lead.channel_id == obj.channel_id
    if getattr(obj, "vendor_id", None):
        return lead.vendor_id == obj.vendor_id
    if getattr(obj, "lead_source_id", None):
        return lead.source_id == obj.lead_source_id
    if getattr(obj, "sales_method_id", None):
        return lead.sales_method_id == obj.sales_method_id
    if getattr(obj, "territory_id", None):
        return lead.territory_id == obj.territory_id
    return False


def build_context(leads, expenses, sessions, asof, method, horizon_days=None, min_sample=30):
    ctx = Context(leads=list(leads), expenses=list(expenses), sessions=list(sessions), asof=asof,
                  method=method, horizon_days=horizon_days, min_sample=min_sample)
    ids = [l.id for l in ctx.leads]
    for l in ctx.leads:
        ctx.direct_cost[l.id] = ZERO
        ctx.alloc_cost[l.id] = ZERO
        ctx.hours[l.id] = ZERO
    # working hours: session segments (dialing / presentation / admin, not breaks), attributed by the
    # lead type / batch / campaign / vendor worked at the time; legacy tags on the session as fallback
    units = []
    for w in ctx.sessions:
        if w.segments:
            for seg in w.segments:
                if seg.activity != "break" and seg.end:
                    units.append((seg, D(str(round(seg.seconds() / 3600, 4)))))
        elif w.minutes:
            units.append((w, D(w.minutes) / 60))
    for s, hrs in units:
        targets = [l for l in ctx.leads if _match(s, l)]
        if targets:
            share = hrs / len(targets)
            for l in targets:
                ctx.hours[l.id] += share
        else:
            ctx.unattributed_hours += hrs
    # direct and allocated expenses
    paid_leads = [l for l in ctx.leads if any(FN.paid_policy(p, ctx.until(l)) for p in l.policies)]
    total_hours = sum(ctx.hours.values(), ZERO)
    for e in ctx.expenses:
        if mirror_category(e):
            continue
        amt = D(e.amount)
        if e.is_direct:
            targets = [l for l in ctx.leads if _match(e, l)]
            if targets:
                share = amt / len(targets)
                for l in targets:
                    ctx.direct_cost[l.id] += share
            else:
                ctx.unattributed_expense += amt
        elif e.allocation == "leads" and ids:
            share = amt / len(ids)
            for i in ids:
                ctx.alloc_cost[i] += share
        elif e.allocation == "policies" and paid_leads:
            share = amt / len(paid_leads)
            for l in paid_leads:
                ctx.alloc_cost[l.id] += share
        elif e.allocation == "hours" and total_hours > 0:
            for l in ctx.leads:
                ctx.alloc_cost[l.id] += amt * ctx.hours[l.id] / total_hours
        else:
            ctx.overhead += amt
    return ctx


def _div(a, b, places=2):
    b = D(b)
    if b == 0:
        return None
    return q2(D(a) / b) if places == 2 else D(a) / b


def cohort_metrics(leads, ctx: Context, key=None, label=None):
    leads = list(leads)
    c = FN.counts(leads, ctx.until)
    r = FN.rates(c)
    m = {"key": key, "label": label or "All", "n": len(leads)}
    m.update({k: v for k, v in r.items()})
    m["leads"] = c["lead"]
    m["worked"] = c["worked"]
    m["unworked"] = c["lead"] - c["worked"]

    acq = sum((D(l.cost) for l in leads), ZERO)
    direct = sum((ctx.direct_cost.get(l.id, ZERO) for l in leads), ZERO)
    alloc = sum((ctx.alloc_cost.get(l.id, ZERO) for l in leads), ZERO)
    hours = sum((ctx.hours.get(l.id, ZERO) for l in leads), ZERO)
    m.update(acq_cost=q2(acq), direct_expense=q2(direct), allocated_expense=q2(alloc), hours=hours)
    m["acq_total"] = q2(acq + direct)
    m["cost_per_lead"] = _div(acq + direct, c["lead"])
    m["cost_per_appt"] = _div(acq + direct, c["appt_set"])
    m["cost_per_app"] = _div(acq + direct, c["application"])
    m["cost_per_issued"] = _div(acq + direct, c["issued"])
    m["cost_per_paid"] = _div(acq + direct, c["paid"])

    sub_ap = iss_ap = paid_ap = ZERO
    n_iss = 0
    gross = adv = earned = cb = ded = exposure = ZERO
    policies, cb_policies, eligible = [], 0, 0
    gross_on_eligible = ZERO
    commission_lag = []
    fy_rates = []
    for l in leads:
        until = ctx.until(l)
        for a in FN.lead_apps(l, until):
            sub_ap += D(a.annual_premium)
        for p in l.policies:
            if FN.issued_policy(p, until):
                iss_ap += D(p.annual_premium)
                n_iss += 1
                policies.append(p)
                fy_rates.append(D(p.fy_rate))
            if FN.paid_policy(p, until):
                paid_ap += D(p.annual_premium)
            if not p.issue_date:
                continue
            mm = ctx.money(p, l)
            gross += mm.gross_paid
            adv += mm.advance_received
            earned += mm.earned
            cb += mm.chargebacks
            ded += mm.deductions
            exposure += mm.exposure
            if mm.placed:
                eligible += 1
                gross_on_eligible += mm.gross_paid
                if mm.chargebacks > 0:
                    cb_policies += 1
                first_comm = min((x.txn_date for x in p.commissions if x.kind in L.GROSS_KINDS
                                  and x.txn_date <= ctx.lead_asof(l)), default=None)
                if first_comm and p.first_payment_date:
                    commission_lag.append((first_comm - p.app_date).days if p.app_date else None)

    m.update(submitted_ap=q2(sub_ap), issued_ap=q2(iss_ap), paid_ap=q2(paid_ap),
             avg_ap=_div(iss_ap, n_iss), gross_commission=q2(gross), advances=q2(adv),
             earned=q2(earned), chargebacks=q2(cb), deductions=q2(ded), exposure=q2(exposure))
    m["cb_rate_policy"] = FN.ratio(cb_policies, eligible)
    m["cb_rate_dollar"] = (cb * 100 / gross_on_eligible) if gross_on_eligible else None
    net_cash_comm = gross - cb - ded
    m["net_cash_commission"] = q2(net_cash_comm)
    m["contribution"] = q2(net_cash_comm - acq - direct)
    m["net_profit"] = q2(net_cash_comm - acq - direct - alloc)
    # Earned commission already excludes unvested advance, so chargebacks are not subtracted again.
    m["earned_profit"] = q2(earned - ded - acq - direct - alloc)
    m["roi"] = (m["contribution"] * 100 / (acq + direct)) if (acq + direct) > 0 else None
    m["revenue_per_lead"] = _div(net_cash_comm, c["lead"])
    m["profit_per_lead"] = _div(m["net_profit"], c["lead"])
    m["profit_per_paid"] = _div(m["net_profit"], c["paid"])
    m["profit_per_hour"] = _div(m["contribution"], hours) if hours > 0 else None
    m["cost_recovered_pct"] = (net_cash_comm * 100 / (acq + direct)) if (acq + direct) > 0 else None
    ct = FN.cycle_times(leads)
    m["avg_days_to_close"] = ct["to_close"]
    lags = [x for x in commission_lag if x is not None]
    m["avg_days_to_commission"] = (sum(lags) / len(lags)) if lags else None
    for d in (30, 60, 90, 180, 365):
        m[f"persist_{d}"] = P.rate(policies, d, ctx.asof, ctx.method)
    # maturity -----------------------------------------------------------------
    ages = [(ctx.asof - l.acquired_date).days for l in leads]
    m["avg_lead_age"] = (sum(ages) / len(ages)) if ages else None
    placed = [p for p in policies if p.first_payment_date]
    past = sum(1 for p in placed if L.policy_month(p, ctx.asof) > int(p.chargeback_months or 12))
    m["placed"] = len(placed)
    m["pct_past_cb"] = (Decimal(past) * 100 / len(placed)) if placed else None
    pol_ages = [(ctx.asof - (p.effective_date or p.issue_date)).days for p in placed]
    m["avg_policy_age"] = (sum(pol_ages) / len(pol_ages)) if pol_ages else None
    m["maturity"] = maturity_label(m["pct_past_cb"], len(placed))
    m["avg_fy_rate"] = (sum(fy_rates) / len(fy_rates)) if fy_rates else None
    sm = defaultdict(int)
    for l in leads:
        sm[l.sales_method.name if l.sales_method else "Unspecified"] += 1
    m["sales_mix"] = dict(sm)
    m["hours_per_lead"] = (hours / len(leads)) if leads and hours else None
    acq_dates = sorted(l.acquired_date for l in leads)
    m["acq_from"] = acq_dates[0] if acq_dates else None
    m["acq_to"] = acq_dates[-1] if acq_dates else None
    m["acq_median"] = acq_dates[len(acq_dates) // 2] if acq_dates else None
    m["small_sample"] = len(leads) < ctx.min_sample
    return m


def maturity_label(pct_past, placed):
    if not placed:
        return ("none", "No placed policies yet")
    if pct_past is None or pct_past < 30:
        return ("immature", "Immature — most policies are still inside the chargeback period")
    if pct_past < 70:
        return ("maturing", "Maturing — part of the chargeback period still ahead")
    return ("mature", "Mature — most policies are past the chargeback period")


def group(leads, dimension):
    label, fn = DIMENSIONS[dimension]
    groups, names = defaultdict(list), {}
    for l in leads:
        k, name = fn(l)
        k = k if k is not None else "__none__"
        groups[k].append(l)
        names[k] = name or "Unassigned"
    return groups, names


def compare(ctx: Context, dimension, keys=None):
    groups, names = group(ctx.leads, dimension)
    rows = []
    for k, ls in groups.items():
        if keys and str(k) not in keys:
            continue
        rows.append(cohort_metrics(ls, ctx, key=k, label=names[k]))
    rows.sort(key=lambda r: (-(r["n"])))
    return rows


def warnings(rows, min_sample=30):
    """Statistical-integrity warnings for a set of compared cohorts."""
    out = []
    if len(rows) < 2:
        return out
    small = [r["label"] for r in rows if r["n"] < min_sample]
    if small:
        out.append(("sample", f"Small samples (under {min_sample} leads): {', '.join(small)}. "
                              "Differences may be noise; see the confidence ranges."))
    imm = [r["label"] for r in rows if r["maturity"][0] in ("immature", "none")]
    mat = [r["label"] for r in rows if r["maturity"][0] == "mature"]
    if imm and mat:
        out.append(("maturity", f"Unequal chargeback maturity: {', '.join(imm)} have not had time to generate "
                                f"chargebacks the way {', '.join(mat)} have. Newer cohorts can look artificially "
                                "profitable — use an equal observation window to compare."))
    ages = [r["avg_policy_age"] for r in rows if r["avg_policy_age"] is not None]
    if len(ages) >= 2 and max(ages) - min(ages) > 90:
        out.append(("observation", "Average policy age differs by more than 90 days between cohorts, so "
                                   "persistency and chargeback figures cover different observation periods."))
    meds = [r["acq_median"] for r in rows if r["acq_median"]]
    if len(meds) >= 2 and (max(meds) - min(meds)).days > 90:
        out.append(("dates", "These cohorts were acquired at different times (median acquisition dates more "
                             "than 90 days apart); seasonality and market conditions may differ."))
    rates = [r["avg_fy_rate"] for r in rows if r["avg_fy_rate"] is not None]
    if len(rates) >= 2 and max(rates) - min(rates) >= 10:
        out.append(("schedule", "Cohorts were sold under different commission schedules (average first-year "
                                "rates differ by 10+ points); revenue differences partly reflect contracts, "
                                "not lead quality."))
    mixes = {r["label"]: max(r["sales_mix"], key=r["sales_mix"].get) for r in rows if r["sales_mix"]}
    if len(set(mixes.values())) > 1:
        out.append(("sales", "Cohorts were mostly worked with different sales methods ("
                             + "; ".join(f"{k}: {v}" for k, v in mixes.items()) + ")."))
    hpl = [r["hours_per_lead"] for r in rows if r["hours_per_lead"]]
    if len(hpl) >= 2 and max(hpl) > 2 * min(hpl):
        out.append(("time", "Time invested per lead differs by more than 2x between cohorts."))
    cpl = [r["cost_per_lead"] for r in rows if r["cost_per_lead"]]
    if len(cpl) >= 2 and max(cpl) > 3 * min(cpl):
        out.append(("cost", "Lead prices differ by more than 3x; compare profit and ROI, not production."))
    return out


# ---------------------------------------------------------------- metric catalogue
# key, label, format, better ('high'/'low'/None), tooltip
METRICS = [
    ("leads", "Leads acquired", "int", None, "Leads in the cohort (by acquisition date)."),
    ("worked", "Leads worked", "int", "high", "Leads with at least one contact attempt or a later stage."),
    ("acq_total", "Acquisition cost", "money", None, "Lead costs (incl. batch and mailer costs spread to leads) + direct expenses tagged to the cohort."),
    ("cost_per_lead", "Avg cost per lead", "money", "low", "Acquisition cost ÷ leads acquired."),
    ("contact_rate", "Contact rate", "ratio", "high", "Leads contacted ÷ leads acquired."),
    ("qualification_rate", "Qualification rate", "ratio", "high", "Leads qualified ÷ leads contacted."),
    ("booking_rate", "Appointment booking rate", "ratio", "high", "Leads with an appointment ÷ leads contacted."),
    ("show_rate", "Appointment show rate", "ratio", "high", "Leads with a completed appointment ÷ leads with an appointment."),
    ("app_rate", "Application conversion", "ratio", "high", "Leads with an application ÷ leads acquired."),
    ("closing_rate", "Closing rate", "ratio", "high", "Leads with an application ÷ leads who received a presentation (completed appointment or application)."),
    ("placement_rate", "Placement rate", "ratio", "high", "Issued-and-paid applications ÷ submitted applications."),
    ("issued_conversion", "Issued policy conversion", "ratio", "high", "Leads with an issued policy ÷ leads acquired."),
    ("paid_conversion", "Paid policy conversion", "ratio", "high", "Leads with an issued and paid policy ÷ leads acquired."),
    ("avg_ap", "Avg annualized premium", "money", "high", "Issued annualized premium ÷ issued policies."),
    ("submitted_ap", "Submitted AP", "money", None, "Annualized premium on submitted applications."),
    ("issued_ap", "Issued AP", "money", None, "Annualized premium on issued policies."),
    ("paid_ap", "Paid AP", "money", None, "Annualized premium on issued policies whose first premium was collected."),
    ("cost_per_appt", "Cost per appointment", "money", "low", "Acquisition cost ÷ leads with an appointment."),
    ("cost_per_app", "Cost per application", "money", "low", "Acquisition cost ÷ leads with an application."),
    ("cost_per_issued", "Cost per issued policy", "money", "low", "Acquisition cost ÷ leads with an issued policy."),
    ("cost_per_paid", "Cost per paid policy", "money", "low", "Acquisition cost ÷ leads with an issued and paid policy."),
    ("gross_commission", "Gross commissions", "money", "high", "All commission payments received (advances, as-earned, deferred, renewals, adjustments)."),
    ("advances", "Advances received", "money", None, "Commission advances received. Advances are not fully earned income."),
    ("earned", "Earned commissions", "money", "high", "First-year commission vested by premium months actually paid, plus earned renewals."),
    ("chargebacks", "Actual chargebacks", "money", "low", "Chargebacks recorded, net of reversals."),
    ("exposure", "Chargeback exposure", "money", "low", "Unearned advances still inside the chargeback period, plus expected chargebacks on terminated policies not yet charged back."),
    ("cb_rate_policy", "Chargeback rate (policies)", "ratio", "low", "Placed policies with a chargeback ÷ placed policies in the cohort."),
    ("cb_rate_dollar", "Chargeback rate ($)", "pct", "low", "Chargeback dollars ÷ gross commission paid on the cohort's placed policies."),
    ("net_profit", "Net cash profit", "money", "high", "Net cash commission − acquisition cost − direct expenses − allocated shared expenses."),
    ("earned_profit", "Earned-commission profit", "money", "high", "Earned commission − deductions − acquisition cost − direct and allocated expenses. Ignores timing of advances."),
    ("profit_per_lead", "Profit per lead", "money", "high", "Net cash profit ÷ leads acquired."),
    ("profit_per_paid", "Profit per paid policy", "money", "high", "Net cash profit ÷ leads with an issued and paid policy."),
    ("profit_per_hour", "Profit per working hour", "money", "high", "Contribution profit ÷ attributable hours (work sessions tagged to the cohort)."),
    ("roi", "Return on acquisition", "pct", "high", "Contribution profit ÷ acquisition cost × 100. N/A when the leads cost nothing."),
    ("avg_days_to_close", "Avg days to close", "days", "low", "Days from lead acquisition to first application."),
    ("avg_days_to_commission", "Avg days to commission", "days", "low", "Days from application to first commission payment."),
    ("persist_30", "30-day persistency", "persist", "high", "Share of eligible placed policies in force and paid at day 30."),
    ("persist_60", "60-day persistency", "persist", "high", "Share of eligible placed policies in force and paid at day 60."),
    ("persist_90", "90-day persistency", "persist", "high", "Share of eligible placed policies in force and paid at day 90."),
    ("persist_180", "180-day persistency", "persist", "high", "Share of eligible placed policies in force and paid at day 180."),
    ("persist_365", "365-day persistency", "persist", "high", "Share of eligible placed policies in force and paid at day 365."),
]


def metric_value(row, key):
    v = row.get(key)
    if isinstance(v, dict):
        return v.get("rate")
    return v


def best_by_metric(rows):
    best = {}
    for key, _, _, better, _ in METRICS:
        if not better:
            continue
        vals = [(metric_value(r, key), r["key"]) for r in rows if metric_value(r, key) is not None]
        if len(vals) < 2:
            continue
        pick = max(vals, key=lambda x: x[0]) if better == "high" else min(vals, key=lambda x: x[0])
        best[key] = pick[1]
    return best


# ---------------------------------------------------------------- trends & consistency
def monthly_trend(leads, ctx, dimension, keys, metric="profit_per_lead"):
    """Per acquisition month metric for each cohort, plus a 3-month rolling average."""
    groups, names = group(leads, dimension)
    months = sorted({l.acquired_date.strftime("%Y-%m") for l in leads})
    series = []
    for k, ls in groups.items():
        if keys and str(k) not in keys:
            continue
        by_m = defaultdict(list)
        for l in ls:
            by_m[l.acquired_date.strftime("%Y-%m")].append(l)
        vals = []
        for mo in months:
            if by_m.get(mo):
                v = metric_value(cohort_metrics(by_m[mo], ctx), metric)
                vals.append(float(v) if v is not None else None)
            else:
                vals.append(None)
        rolling = []
        for i in range(len(vals)):
            window = [x for x in vals[max(0, i - 2):i + 1] if x is not None]
            rolling.append(round(sum(window) / len(window), 2) if window else None)
        series.append({"key": str(k), "label": names[k], "values": vals, "rolling": rolling})
    return months, series


def vendor_consistency(ctx, batches):
    """Profit per lead by batch, summarised per vendor (mean, spread, coefficient of variation)."""
    by_batch = defaultdict(list)
    for l in ctx.leads:
        if l.batch_id:
            by_batch[l.batch_id].append(l)
    per_vendor = defaultdict(list)
    for b in batches:
        ls = by_batch.get(b.id)
        if not ls:
            continue
        m = cohort_metrics(ls, ctx, key=b.id, label=b.name)
        v = m["profit_per_lead"]
        if v is not None:
            per_vendor[b.vendor.name if b.vendor else "No vendor"].append((b, float(v), m))
    out = []
    for vendor, items in per_vendor.items():
        vals = [x[1] for x in items]
        mu = mean(vals)
        sd = pstdev(vals) if len(vals) > 1 else None
        cv = (sd / abs(mu) * 100) if (sd is not None and mu) else None
        verdict = ("Only one batch so far" if len(vals) < 2 else
                   "Consistent" if cv is not None and cv < 35 else "Varies substantially")
        out.append({"vendor": vendor, "batches": len(vals), "mean": mu, "sd": sd, "cv": cv,
                    "min": min(vals), "max": max(vals), "verdict": verdict,
                    "profitable": sum(1 for v in vals if v > 0), "items": items})
    out.sort(key=lambda r: -r["mean"])
    return out


def batch_recovery(batch, leads, ctx):
    """Investment recovery for one batch: cumulative net cash vs. investment over time."""
    m = cohort_metrics(leads, ctx, key=batch.id, label=batch.name)
    invest = D(batch.net_cost) + m["direct_expense"]
    events = []
    for l in leads:
        for p in l.policies:
            for c in p.commissions:
                if c.txn_date <= ctx.asof:
                    events.append((c.txn_date, D(c.amount) if c.kind != "deduction" else -abs(D(c.amount))))
            for c in p.chargebacks:
                if c.txn_date <= ctx.asof:
                    events.append((c.txn_date, -c.signed))
    events.sort(key=lambda e: e[0])
    cum, recovered_on, curve = ZERO, None, []
    for d, amt in events:
        cum += amt
        curve.append((d, cum))
        if recovered_on is None and invest > 0 and cum >= invest:
            recovered_on = d
    m["investment"] = q2(invest)
    m["recovered_on"] = recovered_on
    m["days_to_recover"] = (recovered_on - batch.purchase_date).days if recovered_on else None
    m["recovery_pct"] = (m["net_cash_commission"] * 100 / invest) if invest > 0 else None
    m["curve"] = curve
    return m
