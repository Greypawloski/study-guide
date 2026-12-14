from collections import defaultdict

from flask import Response, flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import ExpenseForm
from ..models import Campaign, Carrier, Expense, Lead, LeadBatch, LeadSource, Lookup, Policy, Territory
from ..money import D, ZERO, q2
from ..services import audit, csvio
from ..services import dashboard as DB
from ..services import funnel as FN
from ..services import ledger as L
from ..services.periods import PRESETS, within
from . import private_bp
from .common import choices, lookup_choices, owned, period_from_request, policy_choices, uid

bp = private_bp("expenses", url_prefix="/expenses")


def _form_choices(form):
    form.category_id.choices = lookup_choices("expense_category", "Select category")
    form.lead_source_id.choices = choices(LeadSource)
    form.campaign_id.choices = choices(Campaign)
    form.batch_id.choices = choices(LeadBatch, order=LeadBatch.purchase_date.desc())
    form.carrier_id.choices = choices(Carrier)
    form.policy_id.choices = policy_choices("—")
    form.territory_id.choices = choices(Territory)


def _validate_refs(form):
    for f, model in (("lead_source_id", LeadSource), ("campaign_id", Campaign), ("batch_id", LeadBatch),
                     ("carrier_id", Carrier), ("policy_id", Policy), ("territory_id", Territory)):
        v = getattr(form, f).data
        if v:
            owned(model, v)
    owned(Lookup, form.category_id.data)


@bp.route("/", methods=["GET", "POST"])
def index():
    form = ExpenseForm(date=local_today())
    _form_choices(form)
    if form.validate_on_submit():
        _validate_refs(form)
        e = Expense(user_id=uid())
        form.populate_obj(e)
        if e.is_direct and not (e.lead_source_id or e.campaign_id or e.batch_id):
            flash("Direct expenses should be tagged to a lead source, campaign or batch so they can be attributed.", "warning")
        db.session.add(e)
        db.session.flush()
        audit.log("create", "expense", e.id, {"amount": e.amount})
        db.session.commit()
        flash("Expense recorded.", "success")
        return redirect(url_for("expenses.index", **request.args))
    preset, start, end, _ = period_from_request("this_month")
    exps = Expense.query.filter_by(user_id=uid()).order_by(Expense.date.desc()).all()
    rows = [e for e in exps if within(e.date, start, end)]
    cat = request.args.get("category")
    if cat and cat.isdigit():
        rows = [e for e in rows if e.category_id == int(cat)]
    kind = request.args.get("kind")
    if kind == "direct":
        rows = [e for e in rows if e.is_direct]
    elif kind == "operating":
        rows = [e for e in rows if not e.is_direct]
    counted = [e for e in rows if not (e.category and e.category.meta == "acq_mirror")]
    mirror = [e for e in rows if e.category and e.category.meta == "acq_mirror"]
    leads = Lead.query.filter_by(user_id=uid()).all()
    lead_spend = sum((D(l.cost) for l in leads if within(l.acquired_date, start, end)), ZERO)
    direct = sum((D(e.amount) for e in counted if e.is_direct), ZERO)
    operating = sum((D(e.amount) for e in counted if not e.is_direct), ZERO)
    pols = DB.load_policies(uid())
    paid_in = sum(1 for p in pols if FN.paid_policy(p) and within(p.first_payment_date, start, end))
    net_comm = sum((D(t.amount) if t.kind != "deduction" else -abs(D(t.amount)) for p in pols for t in p.commissions
                    if within(t.txn_date, start, end)), ZERO) - sum((t.signed for p in pols for t in p.chargebacks
                                                                     if within(t.txn_date, start, end)), ZERO)
    asof = end or local_today()
    earned = sum((L.policy_money(p, asof).earned for p in pols if p.issue_date), ZERO)
    if start:
        from datetime import timedelta
        earned -= sum((L.policy_money(p, start - timedelta(days=1)).earned for p in pols if p.issue_date), ZERO)
    total = lead_spend + direct + operating
    by_cat = defaultdict(lambda: ZERO)
    for e in counted:
        by_cat[e.category.name if e.category else "Uncategorized"] += D(e.amount)
    if lead_spend:
        by_cat["Lead costs (on leads)"] += lead_spend
    cat_chart = {"type": "bar", "horizontal": True, "money": True, "labels": [k for k, _ in sorted(by_cat.items(), key=lambda kv: -kv[1])],
                 "datasets": [{"label": "Spend", "data": [float(v) for _, v in sorted(by_cat.items(), key=lambda kv: -kv[1])], "color": "primary"}]}
    months = DB.month_keys(local_today(), 12)
    m_exp, m_comm = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    for e in exps:
        if not (e.category and e.category.meta == "acq_mirror"):
            m_exp[e.date.strftime("%Y-%m")] += D(e.amount)
    for l in leads:
        m_exp[l.acquired_date.strftime("%Y-%m")] += D(l.cost)
    for p in pols:
        for t in p.commissions:
            m_comm[t.txn_date.strftime("%Y-%m")] += D(t.amount) if t.kind != "deduction" else -abs(D(t.amount))
        for t in p.chargebacks:
            m_comm[t.txn_date.strftime("%Y-%m")] -= t.signed
    flow = {"type": "bar", "money": True, "labels": months,
            "datasets": [{"label": "Net commission", "data": [float(m_comm[m]) for m in months], "color": "good"},
                         {"label": "Expenses", "data": [-float(m_exp[m]) for m in months], "color": "bad"},
                         {"label": "Cash flow", "data": [float(m_comm[m] - m_exp[m]) for m in months], "kind": "line", "color": "primary"}]}
    summary = {"lead_spend": lead_spend, "direct": direct, "operating": operating, "total": total,
               "cpa": q2((lead_spend + direct) / paid_in) if paid_in else None, "paid": paid_in,
               "net_comm": net_comm, "cash_profit": net_comm - total, "earned": earned, "earned_profit": earned - total,
               "mirror": sum((D(e.amount) for e in mirror), ZERO)}
    return render_template("expenses/index.html", form=form, rows=rows, summary=summary, cat_chart=cat_chart,
                           flow=flow, preset=preset, presets=PRESETS, start=start, end=end,
                           categories=lookup_choices("expense_category", "All categories"))


@bp.route("/<int:eid>/edit", methods=["GET", "POST"])
def edit(eid):
    e = owned(Expense, eid)
    form = ExpenseForm(obj=e)
    _form_choices(form)
    if form.validate_on_submit():
        _validate_refs(form)
        before = audit.snapshot(e, ["amount", "date", "category_id", "is_direct"])
        form.populate_obj(e)
        audit.log("update", "expense", e.id, audit.diff(e, list(before), before))
        db.session.commit()
        flash("Expense updated.", "success")
        return redirect(url_for("expenses.index"))
    return render_template("leads/simple_form.html", form=form, title="Edit expense", back=url_for("expenses.index"), subnav=None)


@bp.post("/<int:eid>/delete")
def delete(eid):
    e = owned(Expense, eid)
    audit.log("delete", "expense", e.id, {"amount": e.amount})
    db.session.delete(e)
    db.session.commit()
    flash("Expense deleted.", "success")
    return redirect(url_for("expenses.index"))


@bp.route("/export.csv")
def export():
    preset, start, end, _ = period_from_request("all")
    rows = []
    for e in Expense.query.filter_by(user_id=uid()).order_by(Expense.date).all():
        if within(e.date, start, end):
            rows.append([e.date, e.category.name if e.category else "", e.amount, e.payee or "", e.description or "",
                         "direct" if e.is_direct else "operating", e.lead_source.name if e.lead_source else "",
                         e.campaign.name if e.campaign else "", e.carrier.name if e.carrier else "", e.allocation,
                         "mirror (excluded from analytics)" if e.category and e.category.meta == "acq_mirror" else ""])
    audit.log("export", "expense", None, {"count": len(rows)})
    db.session.commit()
    return Response(csvio.to_csv(["date", "category", "amount", "payee", "description", "type", "lead_source", "campaign",
                                  "carrier", "allocation", "note"], rows), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=expenses-{local_today()}.csv"})
