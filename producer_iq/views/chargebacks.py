from collections import defaultdict

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import ChargebackForm
from ..models import ChargebackTransaction, Policy, Task
from ..money import D, ZERO, q2
from ..services import audit
from ..services import dashboard as DB
from ..services import finance as F
from ..services import funnel as FN
from ..services import ledger as L
from ..services import risk as R
from . import private_bp
from .common import lookup_choices, owned, policy_choices, uid

bp = private_bp("chargebacks", url_prefix="/chargebacks")

GROUPS = [
    ("carrier", "Carrier", lambda p: p.carrier.name if p.carrier else None),
    ("product", "Product", lambda p: p.product.name if p.product else None),
    ("source", "Lead source", lambda p: p.lead.source.name if p.lead and p.lead.source else None),
    ("channel", "Lead classification", lambda p: p.lead.channel.name if p.lead and p.lead.channel else None),
    ("method", "Acquisition method", lambda p: p.lead.method.name if p.lead and p.lead.method else None),
    ("sales_method", "Sales method", lambda p: p.lead.sales_method.name if p.lead and p.lead.sales_method else None),
    ("reason", "Cancellation reason", lambda p: p.cancel_reason.name if p.cancel_reason else None),
]


def _age_bucket(p):
    term = L.termination_date(p) or (p.chargebacks[0].txn_date if p.chargebacks else None)
    if not term:
        return None
    m = L.policy_month(p, term)
    return "Month 1–3" if m <= 3 else "Month 4–6" if m <= 6 else "Month 7–9" if m <= 9 else "Month 10–12" if m <= 12 else "After month 12"


def breakdown(rows, keyfunc):
    """Policy-based and dollar-based chargeback rates per group (placed policies only)."""
    g = defaultdict(lambda: {"eligible": 0, "charged": 0, "cb": ZERO, "gross": ZERO, "exposure": ZERO})
    for p, m in rows:
        if not m.placed:
            continue
        k = keyfunc(p) or "Unassigned"
        x = g[k]
        x["eligible"] += 1
        x["charged"] += 1 if m.chargebacks > 0 else 0
        x["cb"] += m.chargebacks
        x["gross"] += m.gross_paid
        x["exposure"] += m.exposure
    out = []
    for k, x in g.items():
        out.append({"key": k, **x, "policy_rate": FN.ratio(x["charged"], x["eligible"]),
                    "dollar_rate": (x["cb"] * 100 / x["gross"]) if x["gross"] else None})
    out.sort(key=lambda r: -r["cb"])
    return out


@bp.route("/")
def index():
    asof = local_today()
    s = current_user.settings
    pols = DB.load_policies(uid())
    rows = [(p, L.policy_money(p, asof)) for p in pols if p.issue_date]
    totals, _ = L.portfolio([p for p, _ in rows], asof)
    cb_txns = ChargebackTransaction.query.filter_by(user_id=uid()).order_by(ChargebackTransaction.txn_date.desc()).all()
    n_cb = len({t.policy_id for t in cb_txns if t.kind == "chargeback"})
    max_exposure = totals["exposure"]
    overall = breakdown(rows, lambda p: "All placed policies")
    observed = overall[0]["policy_rate"]["rate"] if overall else None
    scen = s.reserve_scenario
    rate = D(s.custom_reserve_rate or 15) if scen == "custom" else F.RESERVE_SCENARIOS.get(scen, D(15))
    est = F.scenario_exposure(max_exposure, rate)
    reserve = D(s.reserve_balance)
    sensitivity = [(r, F.scenario_exposure(max_exposure, r), q2(reserve - F.scenario_exposure(max_exposure, r)))
                   for r in F.SENSITIVITY_RATES]
    groups = [(key, label, breakdown(rows, fn)) for key, label, fn in GROUPS]
    groups.append(("age", "Policy age at termination", breakdown(rows, _age_bucket)))
    overdue_ids = {x.policy_id for x in Task.query.filter(Task.user_id == uid(), Task.status == "open",
                                                          Task.due_date < asof, Task.policy_id.isnot(None))}
    flagged = []
    for p, m in rows:
        fl = R.flags_for(p, m, s.risk, overdue_ids, asof)
        if fl and any(R.FLAG_INFO[f][1] != "low" for f, _ in fl):
            flagged.append((p, m, fl, R.level(fl)))
    flagged.sort(key=lambda r: (-R.WEIGHT[r[3]], -r[1].unearned))
    # monthly trend
    months = DB.month_keys(asof, 12)
    by_m = defaultdict(lambda: ZERO)
    for t in cb_txns:
        by_m[t.txn_date.strftime("%Y-%m")] += t.signed
    form = ChargebackForm(txn_date=asof)
    form.policy_id.choices = policy_choices("Select policy")
    form.reason_id.choices = lookup_choices("cancel_reason")
    return render_template("chargebacks/index.html", totals=totals, n_cb=n_cb, max_exposure=max_exposure, est=est,
                           rate=rate, scen=scen, reserve=reserve, shortfall=q2(reserve - est), sensitivity=sensitivity,
                           groups=groups, overall=overall, observed=observed, flagged=flagged[:60],
                           flag_info=R.FLAG_INFO, cb_txns=cb_txns[:200], form=form,
                           trend={"months": months, "values": [float(by_m[m]) for m in months]},
                           scenarios=F.RESERVE_SCENARIOS, settings=s)


@bp.post("/new")
def new():
    form = ChargebackForm()
    form.policy_id.choices = policy_choices()
    form.reason_id.choices = lookup_choices("cancel_reason")
    nxt = request.form.get("next") or url_for("chargebacks.index")
    if not nxt.startswith("/"):
        nxt = url_for("chargebacks.index")
    if form.validate_on_submit() and form.policy_id.data:
        p = owned(Policy, form.policy_id.data)
        t = ChargebackTransaction(user_id=uid(), policy_id=p.id, txn_date=form.txn_date.data, kind=form.kind.data,
                                  amount=form.amount.data, reason_id=form.reason_id.data,
                                  reference=form.reference.data or None, note=form.note.data or None)
        db.session.add(t)
        db.session.flush()
        audit.log("create", "chargeback", t.id, {"kind": t.kind, "amount": t.amount, "policy_id": p.id})
        db.session.commit()
        flash("Chargeback reversal recorded." if t.kind == "reversal" else "Chargeback recorded.", "success")
    else:
        flash("Choose a policy and enter an amount.", "danger")
    return redirect(nxt)


@bp.post("/<int:txn_id>/delete")
def delete(txn_id):
    t = owned(ChargebackTransaction, txn_id)
    audit.log("delete", "chargeback", t.id, {"amount": t.amount, "policy_id": t.policy_id})
    db.session.delete(t)
    db.session.commit()
    flash("Chargeback entry deleted.", "success")
    return redirect(url_for("chargebacks.index"))


@bp.post("/reserve")
def reserve():
    s = current_user.settings
    try:
        s.reserve_balance = D(request.form.get("reserve_balance") or 0)
        sc = request.form.get("reserve_scenario")
        if sc in ("conservative", "moderate", "aggressive", "custom"):
            s.reserve_scenario = sc
        if request.form.get("custom_reserve_rate"):
            r = D(request.form["custom_reserve_rate"])
            if not (0 <= r <= 100):
                raise ValueError
            s.custom_reserve_rate = r
    except ValueError:
        flash("Enter valid numbers for the reserve.", "danger")
        return redirect(url_for("chargebacks.index"))
    audit.log("update", "reserve", None, {"scenario": s.reserve_scenario})
    db.session.commit()
    flash("Reserve settings saved.", "success")
    return redirect(url_for("chargebacks.index") + "#reserve")
