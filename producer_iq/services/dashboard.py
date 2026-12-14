"""Executive dashboard metrics. Each metric is filtered by its own event date."""
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy.orm import selectinload

from ..models import (Appointment, ChargebackTransaction, CommissionTransaction, DailyActivity, Expense, Goal,
                      Lead, Policy, WorkSession)
from ..money import D, ZERO, q2
from . import finance as F
from . import funnel as FN
from . import ledger as L
from . import persistency as P
from .periods import change, within


def load_leads(user_id, args=None):
    q = Lead.query.filter_by(user_id=user_id).options(
        selectinload(Lead.attempts), selectinload(Lead.appointments), selectinload(Lead.stage_history),
        selectinload(Lead.applications), selectinload(Lead.policies).selectinload(Policy.payments),
        selectinload(Lead.policies).selectinload(Policy.commissions),
        selectinload(Lead.policies).selectinload(Policy.chargebacks),
        selectinload(Lead.policies).selectinload(Policy.history),
        selectinload(Lead.source), selectinload(Lead.category), selectinload(Lead.method),
        selectinload(Lead.sales_method), selectinload(Lead.channel), selectinload(Lead.vendor),
        selectinload(Lead.batch), selectinload(Lead.campaign), selectinload(Lead.territory),
        selectinload(Lead.lost_reason))
    if args:
        from ..views.common import lead_filters
        q = lead_filters(q, args)
    return q.all()


def load_policies(user_id):
    return Policy.query.filter_by(user_id=user_id).options(
        selectinload(Policy.payments), selectinload(Policy.commissions), selectinload(Policy.chargebacks),
        selectinload(Policy.history), selectinload(Policy.lead).selectinload(Lead.source),
        selectinload(Policy.carrier), selectinload(Policy.product), selectinload(Policy.application)).all()


def policy_matches(p, args):
    if not args:
        return True
    l = p.lead
    for arg, attr in (("source", "source_id"), ("category", "category_id"), ("method", "method_id"),
                      ("sales_method", "sales_method_id"), ("channel", "channel_id"), ("vendor", "vendor_id"),
                      ("batch", "batch_id")):
        v = args.get(arg)
        if v and v.isdigit() and (l is None or getattr(l, attr) != int(v)):
            return False
    for arg, attr in (("carrier", "carrier_id"), ("product", "product_id")):
        v = args.get(arg)
        if v and v.isdigit() and getattr(p, attr) != int(v):
            return False
    v = args.get("product_type")
    if v and v.isdigit() and (not p.product or p.product.category_id != int(v)):
        return False
    return True


def _sum(xs):
    return sum(xs, ZERO)


def kpis(user_id, start, end, args, asof, leads=None, policies=None, settings=None):
    leads = leads if leads is not None else load_leads(user_id, args)
    policies = policies if policies is not None else [p for p in load_policies(user_id) if policy_matches(p, args)]
    end_ = end or asof
    pleads = [l for l in leads if within(l.acquired_date, start, end)]
    c = FN.counts(pleads)
    r = FN.rates(c)
    lead_ids = {l.id for l in leads}
    filtered_by_lead = any(args.get(k) for k in ("source", "category", "method", "sales_method", "channel", "vendor", "batch")) if args else False

    appts = [a for l in leads for a in l.appointments if within(a.scheduled_at, start, end)]
    past = [a for a in appts if a.status in ("completed", "no_show", "cancelled")]
    shows = sum(1 for a in past if a.status == "completed")

    apps = [p for p in policies if p.app_date and within(p.app_date, start, end)]
    issued = [p for p in policies if FN.issued_policy(p) and within(p.issue_date, start, end)]
    paid = [p for p in policies if FN.paid_policy(p) and within(p.first_payment_date, start, end)]
    apps_placed = [p for p in apps if FN.paid_policy(p)]

    pol_ids = {p.id for p in policies}
    comm = [t for p in policies for t in p.commissions if within(t.txn_date, start, end)]
    if not filtered_by_lead and not (args and (args.get("carrier") or args.get("product") or args.get("product_type"))):
        comm += CommissionTransaction.query.filter(CommissionTransaction.user_id == user_id,
                                                   CommissionTransaction.policy_id.is_(None)).all()
        comm = [t for t in comm if within(t.txn_date, start, end)]
    gross = _sum(D(t.amount) for t in comm if t.kind in L.GROSS_KINDS)
    advances = _sum(D(t.amount) for t in comm if t.kind == "advance")
    deductions = _sum(abs(D(t.amount)) for t in comm if t.kind == "deduction")
    cbs = [t for p in policies for t in p.chargebacks if within(t.txn_date, start, end)]
    chargebacks = _sum(t.signed for t in cbs)

    earned_end = earned_start = unearned = exposure = ZERO
    for p in policies:
        if not p.issue_date:
            continue
        m_end = L.policy_money(p, end_)
        earned_end += m_end.earned
        unearned += m_end.unearned
        exposure += m_end.exposure
        if start:
            earned_start += L.policy_money(p, start - timedelta(days=1)).earned
    earned = earned_end - earned_start

    projected = ZERO
    for p in issued:
        m = L.policy_money(p, asof)
        projected += m.earned if m.terminated else m.fyc

    exps = Expense.query.filter_by(user_id=user_id).all()
    exps = [e for e in exps if within(e.date, start, end) and not (e.category and e.category.meta == "acq_mirror")]
    if filtered_by_lead:
        exps_direct = [e for e in exps if e.is_direct and (
            (e.lead_source_id and e.lead_source_id in {l.source_id for l in leads}) or
            (e.batch_id and e.batch_id in {l.batch_id for l in leads}) or
            (e.campaign_id and e.campaign_id in {l.campaign_id for l in leads}))]
        exps_all = exps_direct
    else:
        exps_direct = [e for e in exps if e.is_direct]
        exps_all = exps
    lead_cost = _sum(D(l.cost) for l in pleads)
    acq = lead_cost + _sum(D(e.amount) for e in exps_direct)
    total_exp = lead_cost + _sum(D(e.amount) for e in exps_all)
    net_cash = gross - deductions - chargebacks
    acts = DailyActivity.query.filter_by(user_id=user_id).all()
    hours = _sum(D(a.hours_worked) for a in acts if within(a.date, start, end))

    method = P.Method.from_settings(settings) if settings else P.Method()
    placed_pols = [p for p in policies if p.issue_date]
    p365 = P.rate(placed_pols, 365, end_, method)
    p90 = P.rate(placed_pols, 90, end_, method)
    iss_ap = _sum(D(p.annual_premium) for p in issued)
    return {
        "leads": c["lead"], "contacted": c["contacted"], "contact_rate": r["contact_rate"],
        "appointments": len(appts), "show_rate": FN.ratio(shows, len(past)),
        "applications": len(apps), "issued": len(issued), "paid": len(paid),
        "submitted_ap": q2(_sum(D(p.annual_premium) for p in apps)), "issued_ap": q2(iss_ap),
        "paid_ap": q2(_sum(D(p.annual_premium) for p in paid)), "projected": q2(projected),
        "advances": q2(advances), "earned": q2(earned), "unearned": q2(unearned), "exposure": q2(exposure),
        "chargebacks": q2(chargebacks), "net_cash": q2(net_cash), "deductions": q2(deductions),
        "gross": q2(gross), "acq": q2(acq), "total_exp": q2(total_exp), "profit": q2(net_cash - total_exp),
        "per_hour": q2(earned / hours) if hours > 0 else None, "hours": hours,
        "avg_ap": q2(iss_ap / len(issued)) if issued else None,
        "placement_rate": FN.ratio(len(apps_placed), len(apps)), "closing_rate": r["closing_rate"],
        "persistency": p365 if p365["n"] else p90, "funnel": c,
    }


def with_deltas(cur, prev):
    out = {}
    for k, v in cur.items():
        pv = prev.get(k) if prev else None
        if isinstance(v, dict) and "rate" in v:
            out[k] = change(v["rate"], pv["rate"] if pv else None)
        elif isinstance(v, (int, float)) or hasattr(v, "quantize"):
            out[k] = change(v, pv)
    return out


def month_keys(asof, n=12):
    keys = []
    y, m = asof.year, asof.month
    for _ in range(n):
        keys.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(keys))


def charts(user_id, policies, leads, asof, start, end, goal_issued, settings):
    months = month_keys(asof, 12)
    mk = lambda d: d.strftime("%Y-%m") if d else None
    sub, iss, paid = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    for p in policies:
        if p.app_date:
            sub[mk(p.app_date)] += D(p.annual_premium)
        if FN.issued_policy(p):
            iss[mk(p.issue_date)] += D(p.annual_premium)
        if FN.paid_policy(p):
            paid[mk(p.first_payment_date)] += D(p.annual_premium)
    gross, cbm, cbn = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO), defaultdict(int)
    for p in policies:
        for t in p.commissions:
            if t.kind in L.GROSS_KINDS:
                gross[mk(t.txn_date)] += D(t.amount)
            elif t.kind == "deduction":
                gross[mk(t.txn_date)] -= abs(D(t.amount))
        for t in p.chargebacks:
            cbm[mk(t.txn_date)] += t.signed
            if t.kind == "chargeback":
                cbn[mk(t.txn_date)] += 1
    exp = defaultdict(lambda: ZERO)
    for e in Expense.query.filter_by(user_id=user_id).all():
        if not (e.category and e.category.meta == "acq_mirror"):
            exp[mk(e.date)] += D(e.amount)
    for l in leads:
        exp[mk(l.acquired_date)] += D(l.cost)
    f = lambda d: [float(q2(d[m])) for m in months]
    # daily production in the selected period (bounded to 92 days)
    d_end = end or asof
    d_start = start or (d_end - timedelta(days=29))
    if (d_end - d_start).days > 92:
        d_start = d_end - timedelta(days=92)
    days, daily, cum, run = [], [], [], ZERO
    by_day = defaultdict(lambda: ZERO)
    for p in policies:
        if p.app_date and d_start <= p.app_date <= d_end:
            by_day[p.app_date] += D(p.annual_premium)
    d = d_start
    while d <= d_end:
        days.append(d.strftime("%m/%d"))
        daily.append(float(by_day[d]))
        run += by_day[d]
        cum.append(float(run))
        d += timedelta(days=1)
    method = P.Method.from_settings(settings)
    heat = P.cohort_heatmap([p for p in policies if p.issue_date], asof, method, [90])
    heat = {m: r[0]["rate"] for m, r in heat}
    funnel = FN.counts([l for l in leads if within(l.acquired_date, start, end)])
    return {
        "months": months, "submitted": f(sub), "issued": f(iss), "paid": f(paid),
        "gross": f(gross), "chargebacks": [-x for x in f(cbm)], "cb_count": [cbn[m] for m in months],
        "net": [round(a + b, 2) for a, b in zip(f(gross), [-x for x in f(cbm)])],
        "expenses": f(exp), "goal": [float(goal_issued or 0)] * len(months),
        "days": days, "daily": daily, "cumulative": cum,
        "persist90": [float(heat[m]) if heat.get(m) is not None else None for m in months],
        "funnel_labels": ["Leads", "Contacted", "Qualified", "Appt set", "Appt held", "Applications", "Issued", "Paid"],
        "funnel": [funnel[k] for k in ("lead", "contacted", "qualified", "appt_set", "appt_done", "application", "issued", "paid")],
    }


def goal_for(user_id, month_start: date):
    return (Goal.query.filter(Goal.user_id == user_id, Goal.effective_month <= month_start)
            .order_by(Goal.effective_month.desc()).first()
            or Goal.query.filter_by(user_id=user_id).order_by(Goal.effective_month).first())
