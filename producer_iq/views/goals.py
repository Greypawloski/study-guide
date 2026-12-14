import json
from datetime import date

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..models import GOAL_FIELDS, AllocationScenario, DailyActivity, Goal
from ..money import D, ZERO, q2
from ..services import audit
from ..services import dashboard as DB
from ..services import forecast as FC
from ..services import profitability as PR
from ..services.periods import within
from . import private_bp
from .analytics import build_ctx
from .common import owned, uid

bp = private_bp("goals", url_prefix="/goals")
STRETCH = [20000, 25000, 30000, 40000, 50000]


def _tabs():
    return [("goals.index", "Goals & pace", "index"), ("goals.break_even", "Lead purchase break-even", "breakeven"),
            ("goals.allocation", "Capital allocation", "allocation")]


def current_goal():
    month = local_today().replace(day=1)
    g = DB.goal_for(uid(), month)
    if not g:
        g = Goal(user_id=uid(), effective_month=month)
        db.session.add(g)
        db.session.commit()
    return g


def observed(min_sample=30):
    """Historical funnel and economics with the sample each figure rests on."""
    ctx = build_ctx()
    m = PR.cohort_metrics(ctx.leads, ctx)
    acts = DailyActivity.query.filter_by(user_id=uid()).all()
    calls = sum(a.calls for a in acts)
    contacts = sum(a.contacts for a in acts)
    def r(key):
        v = m[key]
        return (v["rate"], v["n"]) if isinstance(v, dict) else (v, m["n"])
    out = {
        "contact_rate": r("contact_rate"), "booking_rate": r("booking_rate"), "show_rate": r("show_rate"),
        "close_rate": r("closing_rate"), "placement_rate": r("placement_rate"),
        "avg_ap": (m["avg_ap"], m["issued_conversion"]["k"]), "cost_per_lead": (m["cost_per_lead"], m["n"]),
        "contacts_per_call": ((D(contacts) * 100 / calls) if calls else None, calls),
        "fy_rate": (m["avg_fy_rate"], m["placed"]),
        "chargeback_rate": (m["cb_rate_policy"]["rate"], m["cb_rate_policy"]["n"]),
        "app_rate": None,
    }
    held = m["appt_done"]["k"] if isinstance(m.get("appt_done"), dict) else None
    return out, m, ctx


def assumptions(goal, min_sample):
    """Use observed values when the sample is large enough; otherwise saved manual assumptions."""
    obs, m, ctx = observed(min_sample)
    manual = dict(FC.DEFAULT_ASSUMPTIONS)
    try:
        manual.update({k: D(v) for k, v in json.loads(goal.assume_json or "{}").items() if k in manual})
    except (ValueError, ArithmeticError):
        pass
    final, sources = {}, {}
    for k, default in manual.items():
        o = obs.get(k)
        if o and o[0] is not None and (o[1] or 0) >= (min_sample if k != "avg_ap" else 5):
            final[k], sources[k] = D(o[0]), ("history", o[1])
        else:
            final[k], sources[k] = D(default), ("manual", o[1] if o else 0)
    return final, sources, m, ctx


@bp.route("/", methods=["GET", "POST"])
def index():
    s = current_user.settings
    g = current_goal()
    if request.method == "POST" and request.form.get("form") == "goal":
        try:
            for key, _, kind in GOAL_FIELDS:
                v = request.form.get(key, "").replace(",", "").replace("$", "").strip()
                if v == "":
                    continue
                val = int(D(v)) if kind == "int" else D(v)
                if D(val) < 0:
                    raise ValueError
                setattr(g, key, val)
            eff = request.form.get("effective_month")
            if eff:
                month = date.fromisoformat(eff + "-01")
                if month != g.effective_month:
                    clone = Goal.query.filter_by(user_id=uid(), effective_month=month).first() or Goal(user_id=uid(), effective_month=month)
                    for key, _, _ in GOAL_FIELDS:
                        setattr(clone, key, getattr(g, key))
                    clone.assume_json = g.assume_json
                    db.session.add(clone)
                    db.session.expire(g)
        except (ValueError, ArithmeticError):
            db.session.rollback()
            flash("Enter valid, non-negative numbers.", "danger")
            return redirect(url_for("goals.index"))
        audit.log("update", "goal", g.id)
        db.session.commit()
        flash("Goals saved.", "success")
        return redirect(url_for("goals.index"))
    if request.method == "POST" and request.form.get("form") == "assume":
        data = {}
        for k in FC.DEFAULT_ASSUMPTIONS:
            v = request.form.get(k, "").strip()
            if v:
                try:
                    data[k] = str(D(v))
                except ValueError:
                    pass
        g.assume_json = json.dumps(data)
        db.session.commit()
        flash("Manual assumptions saved (used wherever history is too thin).", "success")
        return redirect(url_for("goals.index"))
    if request.method == "POST" and request.form.get("form") == "calendar":
        days = "".join(sorted(set(c for c in request.form.getlist("workdays") if c in "0123456")))
        s.working_days = days or "01234"
        hol = []
        for part in request.form.get("holidays", "").replace("\n", ",").split(","):
            part = part.strip()
            if part:
                try:
                    hol.append(date.fromisoformat(part).isoformat())
                except ValueError:
                    flash(f"Ignored invalid holiday date: {part}", "warning")
        s.holidays_json = json.dumps(sorted(set(hol)))
        db.session.commit()
        flash("Working calendar saved.", "success")
        return redirect(url_for("goals.index"))

    today = local_today()
    first, last = FC.month_bounds(today)
    pols = DB.load_policies(uid())
    mtd = {
        "submitted": sum((D(p.annual_premium) for p in pols if p.app_date and first <= p.app_date <= today), ZERO),
        "issued": sum((D(p.annual_premium) for p in pols if p.issue_date and p.status not in ("declined", "withdrawn", "pending", "approved") and first <= p.issue_date <= today), ZERO),
        "paid": sum((D(p.annual_premium) for p in pols if p.first_payment_date and p.issue_date and first <= p.first_payment_date <= today), ZERO),
    }
    comm = sum((D(t.amount) for p in pols for t in p.commissions if first <= t.txn_date <= today and t.kind != "deduction"), ZERO)
    pace = {k: FC.pace(v, today, s.working_days, s.holidays) for k, v in mtd.items()}
    acts = [a for a in DailyActivity.query.filter_by(user_id=uid()).all() if first <= a.date <= today]
    act_tot = {"calls": sum(a.calls for a in acts), "contacts": sum(a.contacts for a in acts),
               "appts": sum(a.appts_booked for a in acts), "apps": sum(a.apps_submitted for a in acts),
               "hours": sum((D(a.hours_worked) for a in acts), ZERO)}
    target = D(request.args.get("target") or g.issued_ap or 20000)
    a, sources, m, ctx = assumptions(g, s.min_sample)
    wd_month = FC.working_days(first, last, s.working_days, s.holidays)
    remaining_wd = pace["issued"]["remaining"]
    opex = _avg_monthly_opex()
    plans = FC.plan_scenarios(target, a, working_days_in_month=wd_month, weekly_hours=g.weekly_hours or 45, opex=opex)
    remaining_target = max(ZERO, target - mtd["issued"])
    remaining_plan = FC.production_plan(remaining_target, a, working_days_in_month=max(remaining_wd, 1), opex=0) if remaining_target else None
    return render_template("goals/index.html", subtabs=_tabs(), g=g, fields=GOAL_FIELDS, mtd=mtd, pace=pace, comm=comm,
                           act=act_tot, target=target, stretch=STRETCH, plans=plans, a=a, sources=sources,
                           defaults=FC.DEFAULT_ASSUMPTIONS, wd_month=wd_month, remaining_plan=remaining_plan,
                           remaining_target=remaining_target, s=s, opex=opex, holidays=", ".join(s.holidays))


def _avg_monthly_opex():
    from ..models import Expense
    today = local_today()
    start = date(today.year - (1 if today.month <= 3 else 0), (today.month - 3 - 1) % 12 + 1, 1)
    exps = [e for e in Expense.query.filter_by(user_id=uid()).all()
            if start <= e.date < today.replace(day=1) and not (e.category and e.category.meta == "acq_mirror") and not e.is_direct]
    return q2(sum((D(e.amount) for e in exps), ZERO) / 3)


# ---------------------------------------------------------------- break-even
def _history_for(dim, key, ctx):
    groups, names = PR.group(ctx.leads, dim)
    for k, ls in groups.items():
        if str(k) == str(key):
            return PR.cohort_metrics(ls, ctx, key=k, label=names[k])
    return None


@bp.route("/break-even")
def break_even():
    s = current_user.settings
    ctx = build_ctx()
    groups, names = PR.group(ctx.leads, "channel")
    options = sorted(((str(k), names[k], len(v)) for k, v in groups.items() if k != "__none__"), key=lambda x: -x[2])
    default_key = next((k for k, l, n in options if "second-chance" in l.lower()), options[0][0] if options else "")
    hist_key = request.args.get("history", default_key)
    hist = _history_for("channel", hist_key, ctx) if hist_key else None
    inputs = {k: D(v) for k, _, v in FC.BE_FIELDS}
    suggested, note = {}, None
    if hist and hist["n"] >= 1:
        def rate(name):
            v = hist[name]
            return v["rate"] if isinstance(v, dict) else v
        held = hist["appt_done"]["k"] if isinstance(hist.get("appt_done"), dict) else None
        sug = {"cpl": hist["cost_per_lead"], "contact_rate": rate("contact_rate"), "booking_rate": rate("booking_rate"),
               "show_rate": rate("show_rate"), "app_rate": rate("closing_rate"), "placement_rate": rate("placement_rate"),
               "avg_ap": hist["avg_ap"], "fy_rate": hist["avg_fy_rate"],
               "chargeback_rate": hist["cb_rate_policy"]["rate"]}
        suggested = {k: q2(v) for k, v in sug.items() if v is not None}
        enough = hist["n"] >= s.min_sample
        note = (f"Suggested from {hist['n']} historical “{hist['label']}” leads"
                + ("" if enough else f" — fewer than {s.min_sample}, so treat as rough") + ". Override any value.")
        if not request.args.get("leads"):
            inputs.update(suggested)
    for k, _, _ in FC.BE_FIELDS:
        v = request.args.get(k)
        if v not in (None, ""):
            try:
                inputs[k] = D(v)
            except ValueError:
                pass
    errors = [label for k, label, _ in FC.BE_FIELDS if inputs[k] < 0]
    scen = FC.be_scenarios(inputs) if not errors else {}
    curve_chart = None
    if scen:
        curve_chart = {"type": "line", "labels": [f"M{m}" for m, _ in scen["custom"]["curve"]], "money": True,
                       "datasets": [{"label": n.capitalize(), "data": [float(v) for _, v in scen[n]["curve"]],
                                     "color": {"conservative": "bad", "baseline": "primary", "optimistic": "good", "custom": "accent"}[n]}
                                    for n in ("conservative", "baseline", "optimistic", "custom")]}
    return render_template("goals/break_even.html", subtabs=_tabs(), fields=FC.BE_FIELDS, inputs=inputs, scen=scen,
                           options=options, hist_key=hist_key, note=note, suggested=suggested, errors=errors,
                           curve_chart=curve_chart)


# ---------------------------------------------------------------- capital allocation
def _channels(ctx, dim, form):
    s = current_user.settings
    groups, names = PR.group(ctx.leads, dim)
    chans = []
    for k, ls in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if k == "__none__":
            continue
        m = PR.cohort_metrics(ls, ctx, key=k, label=names[k])
        key = str(k)
        if form.get(f"{key}__exclude"):
            continue
        hist_ok = m["n"] >= 10 and m["cost_per_lead"]
        def val(field, default):
            v = form.get(f"{key}__{field}")
            if v not in (None, ""):
                try:
                    return D(v)
                except ValueError:
                    return D(default)
            return D(default)
        pr = m["paid_conversion"]
        hours = (m["hours"] / m["n"]) if m["hours"] and m["n"] else D("1.2")
        chans.append(FC.Channel(
            key, names[k], cpl=val("cpl", m["cost_per_lead"] or 30), paid_rate=val("paid_rate", pr["rate"] or 5),
            avg_ap=val("avg_ap", m["avg_ap"] or 1000), fy_rate=val("fy_rate", m["avg_fy_rate"] or 100),
            advance_pct=val("advance_pct", 75), cb_rate=val("cb_rate", m["cb_rate_policy"]["rate"] if m["cb_rate_policy"]["rate"] is not None else 15),
            cb_share=val("cb_share", 65), hours_per_lead=val("hours", q2(hours)), available=int(val("available", 200)),
            min_qty=int(val("min_qty", 10)), sample=m["n"], ci=pr["ci"], decay=val("decay", "0.25"),
            source="history" if hist_ok else "manual"))
    return chans


@bp.route("/allocation", methods=["GET", "POST"])
def allocation():
    form = request.values
    ctx = build_ctx()
    dim = form.get("dimension", "channel")
    if dim not in ("channel", "source", "vendor", "batch", "medium", "round"):
        dim = "channel"
    budget = D(form.get("budget") or 2500)
    if form.get("custom_budget"):
        try:
            budget = D(form["custom_budget"])
        except ValueError:
            pass
    objective = form.get("objective", "profit")
    if objective not in FC.OBJECTIVES:
        objective = "profit"
    reserve_pct = D(form.get("reserve_pct") or 20)
    max_hours = form.get("max_hours")
    max_hours = D(max_hours) if max_hours not in (None, "") else None
    chans = _channels(ctx, dim, form)
    results = []
    if chans and budget > 0:
        opt = FC.optimize(chans, budget, objective, reserve_pct, max_hours)
        results.append(("Optimized — " + FC.OBJECTIVES[objective], FC.evaluate(chans, opt, max_hours), opt))
        manual = {c.key: D(form.get(f"{c.key}__pct") or 0) for c in chans}
        if sum(manual.values()) > 0:
            q = FC.allocation_from_pct(chans, budget, manual, reserve_pct)
            results.append(("Your manual split", FC.evaluate(chans, q, max_hours), q))
        for c in chans[:4]:
            q = FC.allocation_from_pct(chans, budget, {c.key: 100}, reserve_pct)
            results.append((f"100% {c.label}", FC.evaluate(chans, q, max_hours), q))
        if len(chans) >= 2:
            q = FC.allocation_from_pct(chans, budget, {chans[0].key: 50, chans[1].key: 50}, reserve_pct)
            results.append((f"50/50 {chans[0].label} + {chans[1].label}", FC.evaluate(chans, q, max_hours), q))
            eq = {c.key: D(100) / len(chans) for c in chans}
            q = FC.allocation_from_pct(chans, budget, eq, reserve_pct)
            results.append(("Diversified (equal split)", FC.evaluate(chans, q, max_hours), q))
    if request.method == "POST" and form.get("save") and results:
        name = (form.get("name") or f"{FC.OBJECTIVES[objective]} · ${budget:,.0f}")[:120]
        best = results[0]
        sc = AllocationScenario(user_id=uid(), name=name, budget=budget, objective=objective,
                                inputs_json=json.dumps({k: v for k, v in form.items() if k != "csrf_token"}),
                                result_json=json.dumps({"label": best[0], "leads": best[2], "profit": str(best[1]["profit"]),
                                                        "low": str(best[1]["profit_low"]), "high": str(best[1]["profit_high"]),
                                                        "cost": str(best[1]["cost"])}))
        db.session.add(sc)
        db.session.commit()
        flash("Scenario saved.", "success")
    saved = AllocationScenario.query.filter_by(user_id=uid()).order_by(AllocationScenario.created_at.desc()).limit(12).all()
    chart = None
    if results:
        chart = {"type": "bar", "labels": [r[0][:38] for r in results], "money": True, "horizontal": True,
                 "datasets": [{"label": "Expected profit", "data": [float(r[1]["profit"]) for r in results], "color": "primary"},
                              {"label": "Low case", "data": [float(r[1]["profit_low"]) for r in results], "color": "warn"},
                              {"label": "High case", "data": [float(r[1]["profit_high"]) for r in results], "color": "good"}]}
    saved_rows = []
    for sc in saved:
        try:
            saved_rows.append((sc, json.loads(sc.result_json)))
        except ValueError:
            pass
    return render_template("goals/allocation.html", subtabs=_tabs(), chans=chans, results=results, budget=budget,
                           budgets=[250, 500, 1000, 2500, 5000, 10000], objective=objective, objectives=FC.OBJECTIVES,
                           reserve_pct=reserve_pct, max_hours=max_hours, dim=dim, chart_data=chart, saved=saved_rows,
                           form=form)


@bp.post("/allocation/<int:sid>/delete")
def allocation_delete(sid):
    sc = owned(AllocationScenario, sid)
    db.session.delete(sc)
    db.session.commit()
    flash("Scenario deleted.", "success")
    return redirect(url_for("goals.allocation"))
