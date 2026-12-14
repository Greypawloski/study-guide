import json
from collections import defaultdict
from datetime import timedelta

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import ExperimentForm
from ..models import Expense, Experiment, ExperimentResult, LeadBatch, WorkSession
from ..money import D, ZERO, q2
from ..services import audit
from ..services import dashboard as DB
from ..services import experiments as EX
from ..services import persistency as P
from ..services import profitability as PR
from ..services.periods import PRESETS, within
from . import private_bp
from .common import owned, period_from_request, uid

bp = private_bp("analytics", url_prefix="/analytics")

COMPARE_DIMS = ["channel", "source", "medium", "vendor", "batch", "campaign", "method", "category", "round",
                "freshness", "exclusive", "sales_method", "territory", "state"]
GEO_DIMS = ["zip3", "zip", "city", "county", "state", "territory"]
HORIZONS = [("", "Everything to date"), ("30", "First 30 days"), ("60", "First 60 days"), ("90", "First 90 days"),
            ("180", "First 180 days"), ("365", "First 365 days")]


def _tabs():
    return [("analytics.index", "Compare sources", "index"), ("analytics.batches", "Lead batches", "batches"),
            ("analytics.geography", "Geography", "geo"), ("analytics.experiments", "Experiments", "experiments")]


def build_ctx(start=None, end=None, horizon=None, leads=None):
    asof = local_today()
    s = current_user.settings
    leads = leads if leads is not None else DB.load_leads(uid())
    leads = [l for l in leads if within(l.acquired_date, start, end)]
    if horizon:
        # equal observation window: only leads old enough to have been observed for the full window
        leads = [l for l in leads if l.acquired_date + timedelta(days=horizon) <= asof]
    exps = [e for e in Expense.query.filter_by(user_id=uid()).all() if within(e.date, start, end)]
    sess = [w for w in WorkSession.query.filter_by(user_id=uid()).all() if within(w.started_at, start, end)]
    return PR.build_context(leads, exps, sess, asof, P.Method.from_settings(s), horizon_days=horizon,
                            min_sample=s.min_sample)


@bp.route("/")
def index():
    s = current_user.settings
    dim = request.args.get("dimension") or s.prefs.get("analytics_dimension") or "channel"
    if dim not in COMPARE_DIMS:
        dim = "channel"
    preset, start, end, _ = period_from_request("all")
    hz = request.args.get("horizon", "")
    horizon = int(hz) if hz.isdigit() else None
    ctx = build_ctx(start, end, horizon)
    groups, names = PR.group(ctx.leads, dim)
    all_keys = sorted(((str(k), names[k], len(v)) for k, v in groups.items()), key=lambda x: -x[2])
    keys = request.args.getlist("keys")
    if not keys:
        keys = [k for k, _, n in all_keys[:6]]
    rows = PR.compare(ctx, dim, set(keys))
    rank = request.args.get("rank", "net_profit")
    rows.sort(key=lambda r: (PR.metric_value(r, rank) is None, -(float(PR.metric_value(r, rank) or 0))))
    best = PR.best_by_metric(rows)
    warns = PR.warnings(rows, ctx.min_sample)
    trend_metric = request.args.get("trend", "profit_per_lead")
    months, series = PR.monthly_trend(ctx.leads, ctx, dim, set(keys), trend_metric)
    chart_profit = {
        "type": "bar", "labels": [r["label"] for r in rows], "money": True,
        "datasets": [{"label": "Net cash profit", "data": [float(r["net_profit"]) for r in rows], "color": "primary"},
                     {"label": "Earned-commission profit", "data": [float(r["earned_profit"]) for r in rows], "color": "good"},
                     {"label": "Outstanding exposure", "data": [-float(r["exposure"]) for r in rows], "color": "bad"}],
    }
    chart_trend = {"type": "line", "labels": months, "money": trend_metric not in ("paid_conversion", "contact_rate", "closing_rate"),
                   "percent": trend_metric in ("paid_conversion", "contact_rate", "closing_rate"), "max100": False,
                   "datasets": [{"label": x["label"] + " (3-mo avg)", "data": x["rolling"]} for x in series]}
    return render_template("analytics/compare.html", subtabs=_tabs(), dim=dim, dims=[(d, PR.DIMENSIONS[d][0]) for d in COMPARE_DIMS],
                           all_keys=all_keys, keys=keys, rows=rows, best=best, warns=warns, metrics=PR.METRICS,
                           preset=preset, presets=PRESETS, start=start, end=end, horizon=hz, horizons=HORIZONS,
                           rank=rank, chart_profit=chart_profit, chart_trend=chart_trend, trend_metric=trend_metric,
                           unattributed=(ctx.unattributed_expense, ctx.unattributed_hours, ctx.overhead), ctx=ctx)


# ---------------------------------------------------------------- batches
@bp.route("/batches")
def batches():
    ctx = build_ctx()
    batches = LeadBatch.query.filter_by(user_id=uid()).order_by(LeadBatch.purchase_date.desc()).all()
    by_batch = defaultdict(list)
    for l in ctx.leads:
        if l.batch_id:
            by_batch[l.batch_id].append(l)
    cards = [(b, PR.batch_recovery(b, by_batch.get(b.id, []), ctx)) for b in batches]
    consistency = PR.vendor_consistency(ctx, batches)
    chart = {"type": "bar", "labels": [b.name for b, _ in cards], "money": True,
             "datasets": [{"label": "Investment", "data": [float(m["investment"]) for _, m in cards], "color": "muted"},
                          {"label": "Net cash returned", "data": [float(m["net_cash_commission"]) for _, m in cards], "color": "good"},
                          {"label": "Net cash profit", "data": [float(m["net_profit"]) for _, m in cards], "color": "primary", "kind": "line"}]}
    return render_template("analytics/batches.html", subtabs=_tabs(), cards=cards, consistency=consistency, chart_data=chart)


@bp.route("/batches/<int:batch_id>")
def batch_detail(batch_id):
    b = owned(LeadBatch, batch_id)
    ctx = build_ctx()
    leads = [l for l in ctx.leads if l.batch_id == b.id]
    m = PR.batch_recovery(b, leads, ctx)
    curve = {"type": "line", "labels": [d.isoformat() for d, _ in m["curve"]], "money": True,
             "datasets": [{"label": "Cumulative net cash", "data": [float(v) for _, v in m["curve"]], "color": "good"},
                          {"label": "Investment", "data": [float(m["investment"])] * len(m["curve"]), "color": "warn", "dash": True}]}
    from ..models import STAGE_LABELS
    return render_template("analytics/batch_detail.html", subtabs=_tabs(), b=b, m=m, leads=leads, curve=curve,
                           stage_labels=STAGE_LABELS, metrics=PR.METRICS)


# ---------------------------------------------------------------- geography
@bp.route("/geography")
def geography():
    dim = request.args.get("dimension", "zip3")
    if dim not in GEO_DIMS:
        dim = "zip3"
    preset, start, end, _ = period_from_request("all")
    ctx = build_ctx(start, end)
    rows = PR.compare(ctx, dim)
    # travel cost and time
    travel_cats = {"Mileage", "Fuel"}
    travel_cost, travel_hours = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    fn = PR.DIMENSIONS[dim][1]
    lead_by_id = {l.id: l for l in ctx.leads}
    for e in ctx.expenses:
        if e.category and e.category.name in travel_cats:
            if e.policy and e.policy.lead_id in lead_by_id:
                k, _ = fn(lead_by_id[e.policy.lead_id])
                travel_cost[k if k is not None else "__none__"] += D(e.amount)
            elif dim == "territory" and e.territory_id:
                travel_cost[e.territory_id] += D(e.amount)
    for w in ctx.sessions:
        if w.kind == "travel" and dim == "territory" and w.territory_id:
            travel_hours[w.territory_id] += D(w.minutes) / 60
    for r in rows:
        r["travel_cost"] = travel_cost.get(r["key"], ZERO)
        r["travel_hours"] = travel_hours.get(r["key"], ZERO)
        r["share"] = (D(r["n"]) * 100 / len(ctx.leads)) if ctx.leads else None
    # in-person cluster suggestions: areas with enough appointments, good show+close, positive profit
    clusters = []
    for r in PR.compare(ctx, "zip3"):
        if r["booking_rate"]["k"] >= 3 and r["n"] >= 8:
            score = (float(r["closing_rate"]["rate"] or 0) * 0.5 + float(r["show_rate"]["rate"] or 0) * 0.3
                     + min(30.0, float(r["profit_per_lead"] or 0)) * 0.2)
            clusters.append((score, r))
    clusters.sort(key=lambda x: -x[0])
    chart = {"type": "bar", "labels": [r["label"] for r in rows[:15]], "money": True,
             "datasets": [{"label": "Net profit", "data": [float(r["net_profit"]) for r in rows[:15]], "color": "primary"}]}
    return render_template("analytics/geography.html", subtabs=_tabs(), dim=dim,
                           dims=[(d, PR.DIMENSIONS[d][0]) for d in GEO_DIMS], rows=rows, clusters=clusters[:6],
                           preset=preset, presets=PRESETS, start=start, end=end, chart_data=chart, total=len(ctx.leads))


# ---------------------------------------------------------------- experiments
def _dim_values(dim):
    ctx_leads = DB.load_leads(uid())
    groups, names = PR.group(ctx_leads, dim)
    return [(str(k), names[k]) for k in sorted(groups, key=lambda k: names[k]) if k != "__none__"]


def _exp_form(exp=None):
    form = ExperimentForm(obj=exp)
    form.dimension.choices = [(d, PR.DIMENSIONS[d][0]) for d in COMPARE_DIMS]
    dim = request.values.get("dimension") or (exp.arms[0]["dimension"] if exp and exp.arms else "channel")
    if dim not in COMPARE_DIMS:
        dim = "channel"
    form.dimension.data = dim
    form.arm_values.choices = _dim_values(dim)
    form.primary_metric.choices = [(k, v[0]) for k, v in EX.PRIMARY_METRICS.items()]
    form.secondary.choices = [(k, l) for k, l, _, b, _ in PR.METRICS if b]
    if exp and request.method == "GET":
        form.arm_values.data = [str(a["value"]) for a in exp.arms]
        form.secondary.data = exp.secondary
        form.decision.data = exp.decision or "undecided"
    return form, dim


@bp.route("/experiments")
def experiments():
    exps = Experiment.query.filter_by(user_id=uid()).order_by(Experiment.start_date.desc()).all()
    ctx = build_ctx()
    out = []
    for e in exps:
        arms, verdict, detail, pval = EX.evaluate(ctx, e)
        out.append((e, arms, verdict, detail))
    return render_template("analytics/experiments.html", subtabs=_tabs(), exps=out)


@bp.route("/experiments/new", methods=["GET", "POST"])
@bp.route("/experiments/<int:eid>/edit", methods=["GET", "POST"])
def experiment_form(eid=None):
    exp = owned(Experiment, eid) if eid else None
    form, dim = _exp_form(exp)
    if request.method == "GET" and not exp:
        form.start_date.data = local_today()
    if request.method == "POST" and request.form.get("refresh"):
        return render_template("analytics/experiment_form.html", subtabs=_tabs(), form=form, exp=exp)
    if form.validate_on_submit():
        labels = dict(form.arm_values.choices)
        vals = [v for v in form.arm_values.data if v in labels]
        if len(vals) < 2:
            form.arm_values.errors.append("Choose at least two arms to compare.")
        else:
            e = exp or Experiment(user_id=uid())
            for f in ("name", "hypothesis", "start_date", "end_date", "budget", "target_sample", "primary_metric",
                      "status", "results", "conclusion", "decision"):
                setattr(e, f, getattr(form, f).data)
            e.arms_json = json.dumps([{"label": labels[v], "dimension": dim, "value": v} for v in vals])
            e.secondary_json = json.dumps([s for s in form.secondary.data if s in dict(form.secondary.choices)])
            db.session.add(e)
            db.session.flush()
            audit.log("save", "experiment", e.id)
            db.session.commit()
            flash("Experiment saved.", "success")
            return redirect(url_for("analytics.experiment_detail", eid=e.id))
    return render_template("analytics/experiment_form.html", subtabs=_tabs(), form=form, exp=exp)


@bp.route("/experiments/<int:eid>")
def experiment_detail(eid):
    e = owned(Experiment, eid)
    ctx = build_ctx()
    arms, verdict, detail, pval = EX.evaluate(ctx, e)
    metric_keys = [e.primary_metric] + [m for m in e.secondary if m != e.primary_metric]
    metric_defs = {k: (l, f, b, t) for k, l, f, b, t in PR.METRICS}
    spent = sum((a["acq_total"] for a in arms), ZERO)
    snapshots = []
    for s in e.snapshots:
        try:
            snapshots.append((s, json.loads(s.data_json)))
        except ValueError:
            pass
    return render_template("analytics/experiment_detail.html", subtabs=_tabs(), e=e, arms=arms, verdict=verdict,
                           detail=detail, pval=pval, metric_keys=metric_keys, metric_defs=metric_defs,
                           primary=EX.PRIMARY_METRICS, spent=spent, snapshots=snapshots[-10:])


@bp.post("/experiments/<int:eid>/snapshot")
def experiment_snapshot(eid):
    e = owned(Experiment, eid)
    ctx = build_ctx()
    arms, verdict, detail, pval = EX.evaluate(ctx, e)
    data = {"verdict": verdict, "p": pval, "arms": [
        {"label": a["label"], "n": a["n"], "primary": float(PR.metric_value(a, e.primary_metric))
         if PR.metric_value(a, e.primary_metric) is not None else None} for a in arms]}
    db.session.add(ExperimentResult(experiment_id=e.id, data_json=json.dumps(data), note=request.form.get("note", "")[:255]))
    db.session.commit()
    flash("Snapshot saved.", "success")
    return redirect(url_for("analytics.experiment_detail", eid=e.id))


@bp.post("/experiments/<int:eid>/delete")
def experiment_delete(eid):
    e = owned(Experiment, eid)
    db.session.delete(e)
    audit.log("delete", "experiment", eid)
    db.session.commit()
    flash("Experiment deleted.", "success")
    return redirect(url_for("analytics.experiments"))
