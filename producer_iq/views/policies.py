import json
from datetime import timedelta

from flask import Response, flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import ChargebackForm, CommissionForm, PaymentForm, PolicyEditForm, StatusForm
from ..models import (POLICY_STATUS_LABELS, POLICY_STATUSES, Carrier, Lookup, Policy, PremiumPayment, Product, Task)
from ..money import D
from ..services import audit, csvio, ops
from ..services import dashboard as DB
from ..services import finance as F
from ..services import ledger as L
from ..services import risk as R
from . import private_bp
from .common import carrier_product_choices, choices, lookup_choices, owned, uid

bp = private_bp("policies", url_prefix="/policies")

VIEWS = [
    ("all", "All business"), ("submitted", "Submitted / pending"), ("issued", "Issued (unpaid)"),
    ("active", "Paid & in force"), ("risk", "At risk"), ("terminated", "Terminated"), ("declined", "Declined / withdrawn"),
]


def _in_view(p, view):
    if view == "submitted":
        return p.status in ("pending", "approved")
    if view == "issued":
        return p.status == "issued_unpaid"
    if view == "active":
        return p.status in ("active", "reinstated")
    if view == "risk":
        return p.status in ("overdue", "pending_lapse") or (p.status == "issued_unpaid")
    if view == "terminated":
        return p.status in ("lapsed", "cancelled", "death_claim")
    if view == "declined":
        return p.status in ("declined", "withdrawn")
    return True


@bp.route("/")
def index():
    view = request.args.get("view", "all")
    asof = local_today()
    pols = [p for p in DB.load_policies(uid()) if _in_view(p, view)]
    car = request.args.get("carrier")
    if car and car.isdigit():
        pols = [p for p in pols if p.carrier_id == int(car)]
    rows = [(p, L.policy_money(p, asof)) for p in pols]
    rows.sort(key=lambda r: (r[0].app_date or asof), reverse=True)
    totals = {"ap": sum((m.ap for _, m in rows), D(0)), "unearned": sum((m.unearned for _, m in rows), D(0)),
              "exposure": sum((m.exposure for _, m in rows), D(0)), "net": sum((m.net_cash for _, m in rows), D(0))}
    return render_template("policies/index.html", rows=rows, view=view, views=VIEWS, labels=POLICY_STATUS_LABELS,
                           totals=totals, carriers=choices(Carrier, blank="All carriers"))


@bp.route("/<int:policy_id>")
def detail(policy_id):
    p = owned(Policy, policy_id)
    asof = local_today()
    m = L.policy_money(p, asof)
    t = F.Terms.from_obj(p)
    overdue_ids = {x.policy_id for x in Task.query.filter(Task.user_id == uid(), Task.status == "open",
                                                          Task.due_date < asof, Task.policy_id.isnot(None))}
    flags = R.flags_for(p, m, current_user.settings.risk, overdue_ids, asof)
    sf = StatusForm(effective_date=asof)
    sf.reason_id.choices = lookup_choices("cancel_reason", "Reason (lapse/cancel/decline)") + \
        [(l.id, "Decline: " + l.name) for l in ops.lookups(uid(), "decline_reason")]
    pf = PaymentForm(paid_date=asof, amount=p.modal_premium, months=F.months_per_payment(p.frequency, p.payments_per_year))
    cf = CommissionForm(txn_date=asof)
    cf.policy_id.choices = [(p.id, p.label)]
    cbf = ChargebackForm(txn_date=asof)
    cbf.policy_id.choices = [(p.id, p.label)]
    cbf.reason_id.choices = lookup_choices("cancel_reason")
    # contractual schedule for display
    cp = D(p.commissionable_premium)
    schedule = {
        "fyc": F.first_year_commission(cp, t), "advance": F.advance_amount(cp, t),
        "deferred": F.deferred_total(cp, t), "monthly": (F.first_year_commission(cp, t) / t.earning_months) if t.earning_months else None,
        "renewal_annual": (cp * t.renewal_rate / 100) if t.renewal_years else None,
    }
    return render_template("policies/detail.html", p=p, m=m, t=t, flags=flags, flag_info=R.FLAG_INFO, sf=sf, pf=pf,
                           cf=cf, cbf=cbf, labels=POLICY_STATUS_LABELS, schedule=schedule,
                           cb_table=json.loads(p.chargeback_table or "[]"))


def _table_from_text(text):
    rows = []
    for part in (text or "").replace(";", ",").split(","):
        if ":" in part:
            a, b = part.split(":", 1)
            rows.append([int(a.strip()), str(D(b.strip().rstrip("%")))])
    return json.dumps(sorted(rows))


def _table_to_text(js):
    try:
        return ", ".join(f"{a}:{b}" for a, b in json.loads(js or "[]"))
    except ValueError:
        return ""


@bp.route("/<int:policy_id>/edit", methods=["GET", "POST"])
def edit(policy_id):
    p = owned(Policy, policy_id)
    form = PolicyEditForm(obj=p)
    prods = carrier_product_choices(form)
    if request.method == "GET":
        form.commissionable_premium.data = p.commissionable_premium if p.commissionable_override else None
        form.chargeback_table.data = _table_to_text(p.chargeback_table)
    if form.validate_on_submit():
        prod = db.session.get(Product, form.product_id.data)
        try:
            table = _table_from_text(form.chargeback_table.data)
        except (ValueError, ArithmeticError):
            form.chargeback_table.errors.append("Use month:percent pairs like 6:100, 12:50")
            table = None
        if not prod or prod.user_id != uid() or prod.carrier_id != form.carrier_id.data:
            form.product_id.errors.append("Choose a product offered by the selected carrier.")
        elif table is not None:
            before = audit.snapshot(p, ["modal_premium", "frequency", "fy_rate", "advance_pct", "status"])
            for f in ("carrier_id", "product_id", "app_date", "face_amount", "modal_premium", "frequency",
                      "approval_date", "issue_date", "effective_date", "next_premium_date", "notes", "fy_rate",
                      "advance_pct", "advance_months", "earning_months", "renewal_rate", "renewal_years",
                      "chargeback_months", "chargeback_method", "deduction_pct", "payment_delay_days",
                      "policy_number_last4"):
                setattr(p, f, getattr(form, f).data)
            p.face_amount = p.face_amount or 0
            p.chargeback_table = table
            terms_errors = F.Terms.from_obj(p).validate()
            if terms_errors:
                for e in terms_errors:
                    flash(e, "danger")
                db.session.rollback()
                return redirect(url_for("policies.edit", policy_id=policy_id))
            p.commissionable_override = form.commissionable_premium.data is not None
            if p.commissionable_override:
                p.commissionable_premium = form.commissionable_premium.data
            ops.recompute_premium(p, form.payments_per_year.data)
            if p.application:
                p.application.carrier_id, p.application.product_id = p.carrier_id, p.product_id
            audit.log("update", "policy", p.id, audit.diff(p, list(before), before))
            db.session.commit()
            flash("Policy updated. Terms on this policy are a policy-specific override.", "success")
            return redirect(url_for("policies.detail", policy_id=p.id))
    return render_template("policies/edit.html", form=form, p=p, prod_map={x.id: x.carrier_id for x in prods})


@bp.post("/<int:policy_id>/status")
def status(policy_id):
    p = owned(Policy, policy_id)
    form = StatusForm()
    form.reason_id.choices = []
    if form.validate_on_submit():
        if form.reason_id.data:
            owned(Lookup, form.reason_id.data)
        if form.status.data in ("issued_unpaid", "active") and not p.issue_date:
            p.issue_date = form.effective_date.data
        old = p.status
        if ops.set_status(p, form.status.data, form.effective_date.data, current_user.settings.task_rules,
                          note=form.note.data or None, reason_id=form.reason_id.data):
            audit.log("status", "policy", p.id, {"from": old, "to": p.status})
            db.session.commit()
            msg = f"Status changed to {POLICY_STATUS_LABELS[p.status]}."
            if p.status in ("lapsed", "cancelled"):
                m = L.policy_money(p, local_today())
                if m.pending_chargeback > 0:
                    msg += f" Expected chargeback: ${m.pending_chargeback:,.2f} — record it when the carrier posts it."
            flash(msg, "success")
        else:
            flash("Status unchanged.", "info")
    else:
        flash("Choose a status and date.", "danger")
    return redirect(url_for("policies.detail", policy_id=p.id))


@bp.post("/<int:policy_id>/payment")
def payment(policy_id):
    p = owned(Policy, policy_id)
    form = PaymentForm()
    if form.validate_on_submit():
        if not p.issue_date and form.status.data == "paid":
            flash("Mark the policy issued before recording premium payments.", "warning")
            return redirect(url_for("policies.detail", policy_id=p.id))
        pay = ops.record_payment(p, form.paid_date.data, form.amount.data, current_user.settings.task_rules,
                                 status=form.status.data, due_date=form.due_date.data, months=form.months.data,
                                 note=form.note.data or None)
        audit.log("payment", "policy", p.id, {"status": form.status.data, "amount": form.amount.data})
        db.session.commit()
        flash("Premium payment recorded." if pay.status == "paid" else "Failed payment recorded; a follow-up task was created.",
              "success" if pay.status == "paid" else "warning")
    else:
        flash("Check the payment details.", "danger")
    return redirect(url_for("policies.detail", policy_id=p.id))


@bp.post("/payments/<int:pay_id>/delete")
def payment_delete(pay_id):
    pay = db.session.get(PremiumPayment, pay_id)
    if not pay or pay.policy.user_id != uid():
        return redirect(url_for("policies.index"))
    p = pay.policy
    db.session.delete(pay)
    db.session.flush()
    paid = sorted([x for x in p.payments if x.status == "paid" and x.id != pay_id], key=lambda x: x.paid_date)
    p.first_payment_date = paid[0].paid_date if paid else None
    p.last_paid_date = paid[-1].paid_date if paid else None
    audit.log("delete", "payment", pay_id, {"policy_id": p.id})
    db.session.commit()
    flash("Payment removed. Review the policy status if needed.", "success")
    return redirect(url_for("policies.detail", policy_id=p.id))


@bp.post("/<int:policy_id>/delete")
def delete(policy_id):
    p = owned(Policy, policy_id)
    if p.commissions or p.chargebacks:
        flash("This policy has commission or chargeback transactions. Remove those first to keep the ledger reconcilable.", "danger")
        return redirect(url_for("policies.detail", policy_id=p.id))
    lead_id = p.lead_id
    app = p.application
    Task.query.filter_by(policy_id=p.id).delete()
    db.session.delete(p)
    if app:
        db.session.delete(app)
    audit.log("delete", "policy", policy_id)
    db.session.commit()
    flash("Policy and its application were deleted.", "success")
    return redirect(url_for("leads.detail", lead_id=lead_id) if lead_id else url_for("policies.index"))


@bp.route("/export.csv")
def export():
    asof = local_today()
    rows = []
    for p in DB.load_policies(uid()):
        m = L.policy_money(p, asof)
        rows.append([p.id, p.lead.code if p.lead else "", p.carrier.name if p.carrier else "", p.product.name if p.product else "",
                     POLICY_STATUS_LABELS[p.status], p.app_date, p.issue_date, p.effective_date, p.first_payment_date,
                     p.frequency, p.modal_premium, p.annual_premium, p.commissionable_premium, m.fyc, m.advance,
                     m.advance_received, m.gross_paid, m.earned, m.unearned, m.chargebacks, m.exposure, m.net_cash,
                     m.recon_status])
    head = ["policy_id", "lead_id", "carrier", "product", "status", "app_date", "issue_date", "effective_date",
            "first_payment", "frequency", "modal_premium", "annualized_premium", "commissionable_premium", "fyc",
            "contract_advance", "advance_received", "gross_commission_paid", "earned", "unearned_advance",
            "chargebacks", "exposure", "net_cash", "reconciliation"]
    audit.log("export", "policy", None, {"count": len(rows)})
    db.session.commit()
    return Response(csvio.to_csv(head, rows), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=policies-{asof}.csv"})
