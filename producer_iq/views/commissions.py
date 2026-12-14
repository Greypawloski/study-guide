import json

from flask import Response, flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import CarrierForm, CommissionForm, ProductForm, ScheduleForm
from ..models import (COMMISSION_KINDS, Carrier, CommissionSchedule, CommissionTransaction, Policy, Product)
from ..money import D
from ..services import audit, csvio
from ..services import dashboard as DB
from ..services import finance as F
from ..services import ledger as L
from ..services.periods import PRESETS, within
from . import private_bp
from .common import choices, lookup_choices, owned, period_from_request, policy_choices, uid

bp = private_bp("commissions", url_prefix="/commissions")


def _tabs():
    return [("commissions.index", "Overview & ledger", "index"), ("commissions.reconcile", "Reconciliation", "reconcile"),
            ("commissions.schedules", "Commission schedules", "schedules"), ("commissions.carriers", "Carriers & products", "carriers")]


@bp.route("/")
def index():
    preset, start, end, _ = period_from_request("all")
    asof = local_today()
    pols = DB.load_policies(uid())
    totals, rows = L.portfolio(pols, asof)
    txns = CommissionTransaction.query.filter_by(user_id=uid()).order_by(CommissionTransaction.txn_date.desc(),
                                                                         CommissionTransaction.id.desc()).all()
    kind = request.args.get("kind")
    txns = [t for t in txns if within(t.txn_date, start, end) and (not kind or t.kind == kind)]
    period_sum = {k: sum((D(t.amount) for t in txns if t.kind == k), D(0)) for k, _ in COMMISSION_KINDS}
    form = CommissionForm(txn_date=asof)
    form.policy_id.choices = policy_choices()
    return render_template("commissions/index.html", totals=totals, txns=txns[:500], form=form, subtabs=_tabs(),
                           kinds=COMMISSION_KINDS, preset=preset, presets=PRESETS, start=start, end=end,
                           period_sum=period_sum, n_txns=len(txns))


@bp.post("/new")
def new():
    form = CommissionForm()
    form.policy_id.choices = policy_choices()
    nxt = request.form.get("next") or url_for("commissions.index")
    if not nxt.startswith("/"):
        nxt = url_for("commissions.index")
    if form.validate_on_submit():
        if form.policy_id.data:
            owned(Policy, form.policy_id.data)
        amt = form.amount.data
        if form.kind.data == "deduction" and amt > 0:
            amt = -amt  # deductions reduce cash
        t = CommissionTransaction(user_id=uid(), policy_id=form.policy_id.data, txn_date=form.txn_date.data,
                                  kind=form.kind.data, amount=amt, reference=form.reference.data or None,
                                  note=form.note.data or None)
        db.session.add(t)
        db.session.flush()
        audit.log("create", "commission", t.id, {"kind": t.kind, "amount": t.amount, "policy_id": t.policy_id})
        db.session.commit()
        flash("Commission transaction recorded.", "success")
    else:
        flash("Check the commission entry: " + "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()), "danger")
    return redirect(nxt)


@bp.route("/txn/<int:txn_id>/edit", methods=["GET", "POST"])
def edit(txn_id):
    t = owned(CommissionTransaction, txn_id)
    form = CommissionForm(obj=t)
    form.policy_id.choices = policy_choices()
    if form.validate_on_submit():
        before = audit.snapshot(t, ["txn_date", "kind", "amount", "policy_id", "reference"])
        form.populate_obj(t)
        if t.kind == "deduction" and D(t.amount) > 0:
            t.amount = -D(t.amount)
        audit.log("update", "commission", t.id, audit.diff(t, list(before), before))
        db.session.commit()
        flash("Transaction updated (change recorded in the audit log).", "success")
        return redirect(url_for("commissions.index"))
    return render_template("leads/simple_form.html", form=form, title="Edit commission transaction",
                           back=url_for("commissions.index"), subnav=None)


@bp.post("/txn/<int:txn_id>/reverse")
def reverse(txn_id):
    t = owned(CommissionTransaction, txn_id)
    r = CommissionTransaction(user_id=uid(), policy_id=t.policy_id, txn_date=local_today(), kind="correction",
                              amount=-D(t.amount), reference=t.reference, note=f"Reversal of transaction #{t.id}",
                              reverses_id=t.id)
    db.session.add(r)
    db.session.flush()
    audit.log("reverse", "commission", t.id, {"reversal_id": r.id})
    db.session.commit()
    flash("Reversing correction entry added.", "success")
    return redirect(url_for("commissions.index"))


@bp.post("/txn/<int:txn_id>/delete")
def delete(txn_id):
    t = owned(CommissionTransaction, txn_id)
    audit.log("delete", "commission", t.id, {"kind": t.kind, "amount": t.amount, "policy_id": t.policy_id})
    db.session.delete(t)
    db.session.commit()
    flash("Transaction deleted (recorded in the audit log).", "success")
    return redirect(url_for("commissions.index"))


@bp.route("/reconcile")
def reconcile():
    asof = local_today()
    pols = [p for p in DB.load_policies(uid()) if p.issue_date]
    rows = [(p, L.policy_money(p, asof)) for p in pols]
    status = request.args.get("status")
    if status:
        rows = [r for r in rows if r[1].recon_status == status]
    rows.sort(key=lambda r: r[1].variance)
    counts = {}
    for _, m in [(p, L.policy_money(p, asof)) for p in pols]:
        counts[m.recon_status] = counts.get(m.recon_status, 0) + 1
    return render_template("commissions/reconcile.html", rows=rows, subtabs=_tabs(), counts=counts, status=status)


@bp.route("/export.csv")
def export():
    txns = CommissionTransaction.query.filter_by(user_id=uid()).order_by(CommissionTransaction.txn_date).all()
    rows = [[t.id, t.txn_date, t.kind, t.amount, t.policy_id or "", (t.policy.carrier.name if t.policy and t.policy.carrier else ""),
             t.reference or "", t.note or "", t.reverses_id or ""] for t in txns]
    audit.log("export", "commission", None, {"count": len(rows)})
    db.session.commit()
    return Response(csvio.to_csv(["id", "date", "type", "amount", "policy_id", "carrier", "reference", "note", "reverses"], rows),
                    mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=commission-ledger-{local_today()}.csv"})


# ---------------------------------------------------------------- schedules
@bp.route("/schedules")
def schedules():
    rows = CommissionSchedule.query.filter_by(user_id=uid()).order_by(CommissionSchedule.active.desc(),
                                                                      CommissionSchedule.name).all()
    return render_template("commissions/schedules.html", rows=rows, subtabs=_tabs())


def _table_text(js):
    try:
        return ", ".join(f"{a}:{b}" for a, b in json.loads(js or "[]"))
    except ValueError:
        return ""


@bp.route("/schedules/new", methods=["GET", "POST"])
@bp.route("/schedules/<int:sid>/edit", methods=["GET", "POST"])
def schedule_form(sid=None):
    s = owned(CommissionSchedule, sid) if sid else None
    form = ScheduleForm(obj=s)
    form.carrier_id.choices = choices(Carrier, blank="Select carrier")
    prods = Product.query.filter_by(user_id=uid()).join(Carrier).order_by(Carrier.name, Product.name).all()
    form.product_id.choices = [("", "All products of the carrier")] + [(p.id, f"{p.carrier.name} — {p.name}") for p in prods]
    if request.method == "GET" and s:
        form.chargeback_table.data = _table_text(s.chargeback_table)
    if form.validate_on_submit():
        from .policies import _table_from_text
        try:
            table = _table_from_text(form.chargeback_table.data)
        except (ValueError, ArithmeticError):
            form.chargeback_table.errors.append("Use month:percent pairs like 6:100, 12:50")
            table = None
        if form.product_id.data:
            prod = owned(Product, form.product_id.data)
            if prod.carrier_id != form.carrier_id.data:
                form.product_id.errors.append("That product belongs to another carrier.")
                table = None
        if table is not None:
            new_s = s or CommissionSchedule(user_id=uid())
            form.populate_obj(new_s)
            new_s.chargeback_table = table
            errs = F.Terms.from_obj(new_s).validate()
            if errs:
                for e in errs:
                    flash(e, "danger")
                db.session.rollback()
            else:
                db.session.add(new_s)
                db.session.flush()
                audit.log("save", "commission_schedule", new_s.id, {"fy_rate": new_s.fy_rate, "advance_pct": new_s.advance_pct})
                db.session.commit()
                flash("Schedule saved. Existing policies keep the terms they were written under.", "success")
                return redirect(url_for("commissions.schedules"))
    return render_template("commissions/schedule_form.html", form=form, s=s, subtabs=_tabs())


@bp.post("/schedules/<int:sid>/delete")
def schedule_delete(sid):
    s = owned(CommissionSchedule, sid)
    Policy.query.filter_by(schedule_id=s.id).update({"schedule_id": None})
    db.session.delete(s)
    audit.log("delete", "commission_schedule", sid)
    db.session.commit()
    flash("Schedule deleted. Policies keep their snapshot terms.", "success")
    return redirect(url_for("commissions.schedules"))


# ---------------------------------------------------------------- carriers & products
@bp.route("/carriers", methods=["GET", "POST"])
def carriers():
    cform, pform = CarrierForm(prefix="c"), ProductForm(prefix="p")
    pform.carrier_id.choices = choices(Carrier, blank="Select carrier")
    pform.category_id.choices = lookup_choices("product_category")
    if request.method == "POST":
        if request.form.get("which") == "carrier" and cform.validate_on_submit():
            if Carrier.query.filter_by(user_id=uid(), name=cform.name.data.strip()).first():
                flash("That carrier already exists.", "warning")
            else:
                c = Carrier(user_id=uid(), name=cform.name.data.strip(), notes=cform.notes.data or None)
                db.session.add(c)
                db.session.flush()
                audit.log("create", "carrier", c.id)
                db.session.commit()
                flash("Carrier added. Add its products and a commission schedule next.", "success")
            return redirect(url_for("commissions.carriers"))
        if request.form.get("which") == "product" and pform.validate_on_submit():
            owned(Carrier, pform.carrier_id.data)
            if Product.query.filter_by(carrier_id=pform.carrier_id.data, name=pform.name.data.strip()).first():
                flash("That product already exists for this carrier.", "warning")
            else:
                p = Product(user_id=uid(), carrier_id=pform.carrier_id.data, name=pform.name.data.strip(),
                            category_id=pform.category_id.data, commissionable_pct=pform.commissionable_pct.data)
                db.session.add(p)
                db.session.commit()
                flash("Product added.", "success")
            return redirect(url_for("commissions.carriers"))
    rows = Carrier.query.filter_by(user_id=uid()).order_by(Carrier.name).all()
    return render_template("commissions/carriers.html", rows=rows, cform=cform, pform=pform, subtabs=_tabs())


@bp.post("/carriers/<int:cid>/toggle")
def carrier_toggle(cid):
    c = owned(Carrier, cid)
    c.active = not c.active
    db.session.commit()
    return redirect(url_for("commissions.carriers"))


@bp.post("/products/<int:pid>/toggle")
def product_toggle(pid):
    p = owned(Product, pid)
    p.active = not p.active
    db.session.commit()
    return redirect(url_for("commissions.carriers"))
