"""Acquisition experiments: arm cohorts, progress and a cautious readiness verdict.
A winner is only named when every arm has reached its target sample, chargeback observation is
mature, and the difference on the primary metric is statistically significant (p < 0.05)."""
import math
from datetime import timedelta
from statistics import mean, variance

from ..money import D, ZERO
from . import funnel as FN
from . import profitability as PR

PRIMARY_METRICS = {
    "profit_per_lead": ("Net cash profit per lead", "money"),
    "paid_conversion": ("Paid policy conversion", "rate"),
    "contact_rate": ("Contact rate", "rate"),
    "closing_rate": ("Closing rate", "rate"),
    "placement_rate": ("Placement rate", "rate"),
    "persist_90": ("90-day persistency", "persist"),
    "roi": ("Return on acquisition", "pct"),
    "profit_per_hour": ("Profit per working hour", "money"),
}
RATE_COUNTS = {"paid_conversion": ("paid", "lead"), "contact_rate": ("contacted", "lead"),
               "closing_rate": ("application", "presentation"), "placement_rate": ("apps_paid", "applications")}


def arm_leads(ctx, exp, arm):
    dim = arm.get("dimension")
    val = str(arm.get("value"))
    if dim not in PR.DIMENSIONS:
        return []
    fn = PR.DIMENSIONS[dim][1]
    out = []
    for l in ctx.leads:
        if l.acquired_date < exp.start_date or (exp.end_date and l.acquired_date > exp.end_date):
            continue
        k, _ = fn(l)
        if str(k) == val:
            out.append(l)
    return out


def per_lead_profit(lead, ctx):
    total = ZERO
    for p in lead.policies:
        if p.issue_date:
            m = ctx.money(p, lead)
            total += m.gross_paid - m.chargebacks - m.deductions
    return total - D(lead.cost) - ctx.direct_cost.get(lead.id, ZERO) - ctx.alloc_cost.get(lead.id, ZERO)


def two_prop_p(k1, n1, k2, n2):
    if not n1 or not n2:
        return None
    p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return None
    z = abs(k1 / n1 - k2 / n2) / se
    return math.erfc(z / math.sqrt(2))


def welch_p(a, b):
    if len(a) < 3 or len(b) < 3:
        return None
    va, vb = variance(a), variance(b)
    se = math.sqrt(va / len(a) + vb / len(b))
    if se == 0:
        return None
    z = abs(mean(a) - mean(b)) / se  # normal approximation (fine for the sample sizes required)
    return math.erfc(z / math.sqrt(2))


def evaluate(ctx, exp, cb_months=12):
    arms = []
    for arm in exp.arms:
        ls = arm_leads(ctx, exp, arm)
        m = PR.cohort_metrics(ls, ctx, key=arm.get("value"), label=arm.get("label"))
        m["progress"] = min(100, round(len(ls) * 100 / exp.target_sample)) if exp.target_sample else None
        m["profits"] = [float(per_lead_profit(l, ctx)) for l in ls]
        m["counts"] = FN.counts(ls, ctx.until)
        arms.append(m)
    verdict, detail, pval = assess(exp, arms, ctx, cb_months)
    return arms, verdict, detail, pval


def assess(exp, arms, ctx, cb_months=12):
    if len(arms) < 2:
        return "setup", "Add at least two arms to compare.", None
    short = [a["label"] for a in arms if a["n"] < exp.target_sample]
    if short:
        return "collecting", (f"Collecting data — {', '.join(short)} below the target of "
                              f"{exp.target_sample} leads per arm. No conclusion yet."), None
    end = exp.end_date or ctx.asof
    matured = (ctx.asof - end).days >= cb_months * 30 or all(a["maturity"][0] == "mature" for a in arms)
    metric = exp.primary_metric
    ranked = sorted(arms, key=lambda a: (PR.metric_value(a, metric) if PR.metric_value(a, metric) is not None
                                         else -1e18), reverse=True)
    a, b = ranked[0], ranked[1]
    if metric in RATE_COUNTS:
        k, n = RATE_COUNTS[metric]
        pval = two_prop_p(a["counts"][k], a["counts"][n], b["counts"][k], b["counts"][n])
    elif metric == "profit_per_lead":
        pval = welch_p(a["profits"], b["profits"])
    else:
        pval = None
    if not matured and metric not in ("contact_rate",):
        return "maturing", ("Target samples reached, but the chargeback observation period is not complete "
                            "(policies are still inside their chargeback window). Results may change; "
                            "do not declare a winner yet."), pval
    if pval is None:
        return "inconclusive", ("Samples are complete, but this metric has no significance test. Treat the "
                                "ranking as directional only."), None
    if pval < 0.05:
        return "significant", (f"{a['label']} leads on {PRIMARY_METRICS[metric][0].lower()} "
                               f"(p = {pval:.3f}). This shows association in your data, not proof of cause: "
                               "sales method, timing and effort may also differ."), pval
    return "no_difference", (f"No statistically reliable difference yet (p = {pval:.2f}). Keep collecting data "
                             "or treat the strategies as equivalent."), pval
