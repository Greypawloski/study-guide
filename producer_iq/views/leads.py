import json
import os
import secrets
from datetime import datetime, timedelta

from flask import Response, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy.orm import selectinload

from .. import local_today, to_utc_naive
from ..extensions import db
from ..forms import (MORTGAGE_FIELDS, AppointmentForm, ApplicationForm, AttemptForm, BatchForm, CampaignForm,
                     ImportForm, LeadForm, RoundForm, TerritoryForm)
from ..models import (PIPELINE_STAGES, POLICY_STATUS_LABELS, STAGE_LABELS, Appointment, Campaign, Lead, LeadBatch,
                      LeadSource, LeadVendor, Lookup, MailingRound, MortgageInfo, Tag, Task, Territory)
from ..money import D
from ..services import acquisition as ACQ
from ..services import audit, csvio, ops
from . import private_bp
from .common import (carrier_product_choices, choices, lead_form_choices, lookup_choices, owned, uid)

bp = private_bp("leads", url_prefix="/leads")

LEAD_FIELDS = ["first_name", "last_name", "phone", "email", "city", "state", "zip", "county", "age", "age_range",
               "acquired_date", "source_id", "vendor_id", "campaign_id", "batch_id", "mailing_round_id", "cost",
               "category_id", "method_id", "channel_id", "solicitation_round", "freshness", "sales_method_id",
               "territory_id", "lead_age_days", "exclusive", "preferred_contact", "contact_permission", "dnc",
               "next_followup", "notes"]
PAGE = 200


def _subnav():
    return [("leads.index", "All leads", "index"), ("leads.batches", "Lead batches", "batches"),
            ("leads.campaigns", "Campaigns & mailers", "campaigns"), ("leads.territories", "Territories", "territories"),
            ("leads.duplicates", "Duplicates", "duplicates"), ("leads.import_csv", "Import", "import")]


def _filtered_query():
    a = request.args
    q = Lead.query.filter(Lead.user_id == uid())
    s = (a.get("q") or "").strip()
    if s:
        like = f"%{s}%"
        digits = "".join(c for c in s if c.isdigit())
        conds = [Lead.first_name.ilike(like), Lead.last_name.ilike(like), Lead.code.ilike(like),
                 Lead.city.ilike(like), Lead.zip.ilike(like), (Lead.first_name + " " + Lead.last_name).ilike(like)]
        if len(digits) >= 3:
            conds.append(Lead.phone_norm.like(f"%{digits}%"))
        q = q.filter(db.or_(*conds))
    for arg, col in (("source", Lead.source_id), ("category", Lead.category_id), ("channel", Lead.channel_id),
                     ("batch", Lead.batch_id), ("vendor", Lead.vendor_id), ("campaign", Lead.campaign_id),
                     ("sales_method", Lead.sales_method_id), ("territory", Lead.territory_id)):
        v = a.get(arg)
        if v and v.isdigit():
            q = q.filter(col == int(v))
    if a.get("stage") in STAGE_LABELS:
        q = q.filter(Lead.status == a["stage"])
    view = a.get("view")
    today = local_today()
    if view == "unworked":
        q = q.filter(Lead.contact_attempts == 0, Lead.status == "new")
    elif view == "followup":
        q = q.filter(Lead.next_followup.isnot(None), Lead.next_followup <= today, Lead.dnc.is_(False))
    elif view == "dnc":
        q = q.filter(Lead.dnc.is_(True))
    elif view == "prospecting":
        q = q.filter(Lead.dnc.is_(False), Lead.status.in_(["new", "attempted", "contacted", "qualified", "followup"]))
    tag = a.get("tag")
    if tag:
        q = q.filter(Lead.tags.any(Tag.name == tag))
    return q


@bp.route("/")
def index():
    q = _filtered_query()
    total = q.count()
    page = max(1, int(request.args.get("page", 1) or 1)) if str(request.args.get("page", "1")).isdigit() else 1
    sort = request.args.get("sort", "recent")
    order = {"recent": Lead.acquired_date.desc(), "name": Lead.last_name, "followup": Lead.next_followup,
             "stage": Lead.status}.get(sort, Lead.acquired_date.desc())
    leads = (q.options(selectinload(Lead.source), selectinload(Lead.channel), selectinload(Lead.tags))
             .order_by(order, Lead.id.desc()).offset((page - 1) * PAGE).limit(PAGE).all())
    filters = {
        "stage": [("", "All stages")] + [(k, l) for k, l, _ in PIPELINE_STAGES],
        "source": choices(LeadSource, blank="All sources"), "channel": lookup_choices("lead_channel", "All classifications"),
        "category": lookup_choices("lead_category", "All categories"),
        "batch": choices(LeadBatch, blank="All batches", order=LeadBatch.purchase_date.desc()),
    }
    tags = Tag.query.filter_by(user_id=uid()).order_by(Tag.name).all()
    return render_template("leads/index.html", leads=leads, total=total, page=page, pages=(total + PAGE - 1) // PAGE,
                           filters=filters, tags=tags, stage_labels=STAGE_LABELS, subnav=_subnav(), active="index",
                           stages=PIPELINE_STAGES, lost_reasons=ops.lookups(uid(), "lost_reason"),
                           sales_methods=ops.lookups(uid(), "sales_method"))


def _apply_form(lead, form):
    for f in LEAD_FIELDS:
        if f == "cost" and form.cost.data is None:
            continue
        setattr(lead, f, getattr(form, f).data if getattr(form, f).data != "" else None)
    lead.cost = form.cost.data if form.cost.data is not None else (lead.cost or 0)
    lead.last_name = lead.last_name or ""
    lead.exclusive = bool(form.exclusive.data)
    lead.dnc = bool(form.dnc.data)
    if lead.dnc:
        lead.contact_permission = "revoked" if lead.contact_permission == "unknown" else lead.contact_permission
    ops.normalize_contact(lead)
    # tags
    names = [t.strip()[:40] for t in (form.tags.data or "").split(",") if t.strip()]
    tags = []
    for n in dict.fromkeys(names):
        t = Tag.query.filter_by(user_id=uid(), name=n).first() or Tag(user_id=uid(), name=n)
        db.session.add(t)
        tags.append(t)
    lead.tags = tags
    # mortgage protection details (only stored when any value is present)
    vals = {f: getattr(form, "m_" + f).data for f in MORTGAGE_FIELDS}
    has_any = any(v not in (None, "") for v in vals.values())
    if has_any:
        m = lead.mortgage or MortgageInfo()
        for f, v in vals.items():
            setattr(m, f, v if v != "" else None)
        lead.mortgage = m
    elif lead.mortgage:
        db.session.delete(lead.mortgage)
    ops.custom_fields_save(lead, current_user.settings.custom_fields, request.form)


def _fill_form(form, lead):
    if lead.mortgage:
        for f in MORTGAGE_FIELDS:
            getattr(form, "m_" + f).data = getattr(lead.mortgage, f)
    form.tags.data = ", ".join(t.name for t in lead.tags)


@bp.route("/new", methods=["GET", "POST"])
def new():
    form = LeadForm()
    lead_form_choices(form)
    if request.method == "GET":
        form.acquired_date.data = local_today()
        for arg in ("batch_id", "campaign_id", "source_id"):
            if request.args.get(arg, "").isdigit():
                getattr(form, arg).data = int(request.args[arg])
    dups = []
    if form.validate_on_submit():
        dups = ops.find_duplicates(uid(), form.phone.data, form.email.data)
        if dups and not request.form.get("confirm_duplicate"):
            flash("Possible duplicate found. Review below, then save again to keep both.", "warning")
            return render_template("leads/form.html", form=form, lead=None, dups=dups, subnav=_subnav())
        lead = Lead(user_id=uid(), code=ops.next_code(uid()))
        _apply_form(lead, form)
        if dups:
            lead.duplicate_of_id = dups[0].id
        db.session.add(lead)
        db.session.flush()
        if lead.source and not form.cost.data and lead.source.default_cost and not (lead.batch_id or lead.mailing_round_id):
            lead.cost = lead.source.default_cost
        ops.assign_territory(lead, Territory.query.filter_by(user_id=uid()).all())
        ops.auto_classify(lead)
        db.session.add(ops.LeadStageHistory(lead=lead, from_stage=None, to_stage="new"))
        ACQ.rebalance_for([lead])
        from ..services import tasks as T
        T.on_lead_created(lead, current_user.settings.task_rules)
        audit.log("create", "lead", lead.id, {"source_id": lead.source_id})
        db.session.commit()
        flash(f"Lead {lead.code} added.", "success")
        if request.form.get("save_and_new"):
            return redirect(url_for("leads.new", batch_id=lead.batch_id or "", source_id=lead.source_id or ""))
        return redirect(url_for("leads.detail", lead_id=lead.id))
    return render_template("leads/form.html", form=form, lead=None, dups=dups, subnav=_subnav())


@bp.route("/<int:lead_id>/edit", methods=["GET", "POST"])
def edit(lead_id):
    lead = owned(Lead, lead_id)
    form = LeadForm(obj=lead)
    lead_form_choices(form)
    if request.method == "GET":
        _fill_form(form, lead)
    if form.validate_on_submit():
        before = audit.snapshot(lead, LEAD_FIELDS)
        old_batch, old_round = lead.batch_id, lead.mailing_round_id
        _apply_form(lead, form)
        ops.auto_classify(lead)
        db.session.flush()
        # re-spread acquisition costs for old and new batch / round
        if old_batch != lead.batch_id or old_round != lead.mailing_round_id:
            for b in filter(None, {old_batch, lead.batch_id}):
                ACQ.rebalance_batch(db.session.get(LeadBatch, b))
            for r in filter(None, {old_round, lead.mailing_round_id}):
                ACQ.rebalance_round(db.session.get(MailingRound, r))
        audit.log("update", "lead", lead.id, audit.diff(lead, LEAD_FIELDS, before))
        db.session.commit()
        flash("Lead updated.", "success")
        return redirect(url_for("leads.detail", lead_id=lead.id))
    return render_template("leads/form.html", form=form, lead=lead, dups=[], subnav=_subnav())


@bp.route("/<int:lead_id>")
def detail(lead_id):
    lead = owned(Lead, lead_id)
    events = []
    for a in lead.attempts:
        events.append((a.at, "phone", f"{dict(ops.OUTCOMES).get(a.outcome, a.outcome)} ({a.channel.replace('_', ' ')})", a.notes))
    for h in lead.stage_history:
        events.append((h.at, "arrow-right", f"Stage → {STAGE_LABELS.get(h.to_stage, h.to_stage)}",
                       h.reason.name if h.reason else None))
    for ap in lead.appointments:
        events.append((ap.created_at, "calendar", f"Appointment {ap.status.replace('_', ' ')} for "
                       f"{ap.scheduled_at:%Y-%m-%d %H:%M} UTC", ap.notes))
    for p in lead.policies:
        for h in p.history:
            events.append((datetime.combine(h.effective_date, datetime.min.time()), "shield",
                           f"{p.product.name if p.product else 'Policy'}: {POLICY_STATUS_LABELS.get(h.status, h.status)}", h.note))
    events.sort(key=lambda e: e[0], reverse=True)
    tasks = Task.query.filter_by(user_id=uid(), lead_id=lead.id).order_by(Task.status.desc(), Task.due_date).all()
    from ..forms import AppointmentForm
    return render_template("leads/detail.html", lead=lead, events=events[:80], tasks=tasks,
                           stage_labels=STAGE_LABELS, status_labels=POLICY_STATUS_LABELS,
                           attempt_form=_attempt_form(), appt_form=AppointmentForm(),
                           timings=ACQ.mortgage_timings(lead, local_today()), subnav=_subnav(),
                           stages=PIPELINE_STAGES, consent_ok=lead.contact_permission in
                           ("express_written", "verbal", "inbound", "existing_client"),
                           appt_cancel=ops.lookups(uid(), "appt_cancel_reason"))


def _attempt_form():
    f = AttemptForm()
    f.outcome.choices = ops.OUTCOMES
    return f


@bp.post("/<int:lead_id>/attempt")
def attempt(lead_id):
    lead = owned(Lead, lead_id)
    form = _attempt_form()
    if lead.dnc:
        flash("This lead is flagged Do Not Contact; outbound attempts are blocked.", "danger")
        return redirect(url_for("leads.detail", lead_id=lead.id))
    if form.validate_on_submit():
        consent = lead.contact_permission in ("express_written", "verbal", "inbound", "existing_client")
        if not consent and not form.consent_ok.data and form.outcome.data != "dnc_request":
            flash("Confirm you verified consent and applicable rules before contacting this lead.", "warning")
            return redirect(url_for("leads.detail", lead_id=lead.id))
        ops.log_attempt(lead, form.outcome.data, current_user.settings.task_rules, channel=form.channel.data,
                        notes=form.notes.data or None, followup=form.followup.data, local_today=local_today())
        audit.log("contact_attempt", "lead", lead.id, {"outcome": form.outcome.data})
        db.session.commit()
        flash("Contact attempt logged.", "success")
    else:
        flash("Check the attempt form.", "danger")
    return redirect(url_for("leads.detail", lead_id=lead.id))


@bp.post("/<int:lead_id>/appointment")
def appointment(lead_id):
    lead = owned(Lead, lead_id)
    form = AppointmentForm()
    if form.validate_on_submit():
        a = ops.schedule_appointment(lead, to_utc_naive(form.scheduled_at.data), form.kind.data,
                                     current_user.settings.task_rules, form.notes.data or None)
        audit.log("create", "appointment", a.id)
        db.session.commit()
        flash("Appointment scheduled.", "success")
    else:
        flash("Enter a valid appointment time.", "danger")
    return redirect(url_for("leads.detail", lead_id=lead.id))


@bp.post("/appointments/<int:appt_id>/status")
def appointment_status(appt_id):
    a = owned(Appointment, appt_id)
    status = request.form.get("status")
    if status not in ("completed", "no_show", "cancelled", "scheduled"):
        abort(400)
    reason = request.form.get("reason_id")
    ops.complete_appointment(a, status, int(reason) if reason and reason.isdigit() else None, local_today())
    audit.log("update", "appointment", a.id, {"status": status})
    db.session.commit()
    flash("Appointment updated.", "success")
    return redirect(request.form.get("next") or url_for("leads.detail", lead_id=a.lead_id))


@bp.post("/<int:lead_id>/delete")
def delete(lead_id):
    lead = owned(Lead, lead_id)
    if lead.policies:
        flash("This lead has policies. Delete or reassign the policies first so commission history stays intact.", "danger")
        return redirect(url_for("leads.detail", lead_id=lead.id))
    batch, rnd = lead.batch_id, lead.mailing_round_id
    audit.log("delete", "lead", lead.id)
    Task.query.filter_by(lead_id=lead.id).delete()
    db.session.delete(lead)
    db.session.flush()
    if batch:
        ACQ.rebalance_batch(db.session.get(LeadBatch, batch))
    if rnd:
        ACQ.rebalance_round(db.session.get(MailingRound, rnd))
    db.session.commit()
    flash("Lead deleted.", "success")
    return redirect(url_for("leads.index"))


@bp.route("/<int:lead_id>/application", methods=["GET", "POST"])
def application(lead_id):
    lead = owned(Lead, lead_id)
    form = ApplicationForm()
    prods = carrier_product_choices(form)
    if request.method == "GET":
        form.app_date.data = local_today()
    if form.validate_on_submit():
        from ..models import Product
        prod = db.session.get(Product, form.product_id.data)
        if not prod or prod.user_id != uid() or prod.carrier_id != form.carrier_id.data:
            form.product_id.errors.append("Choose a product offered by the selected carrier.")
        else:
            pol = ops.submit_application(lead, {
                "carrier_id": form.carrier_id.data, "product_id": form.product_id.data, "app_date": form.app_date.data,
                "face_amount": form.face_amount.data, "modal_premium": form.modal_premium.data,
                "frequency": form.frequency.data, "payments_per_year": form.payments_per_year.data,
                "commissionable_premium": form.commissionable_premium.data,
                "policy_number_last4": form.policy_number_last4.data or None}, current_user.settings.task_rules)
            audit.log("create", "application", pol.application_id, {"policy_id": pol.id})
            db.session.commit()
            flash(f"Application recorded. Annualized premium {pol.annual_premium:,.2f}.", "success")
            return redirect(url_for("policies.detail", policy_id=pol.id))
    prod_map = {p.id: p.carrier_id for p in prods}
    return render_template("leads/application.html", form=form, lead=lead, prod_map=prod_map, subnav=_subnav())


# ---------------------------------------------------------------- bulk actions
@bp.post("/bulk")
def bulk():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    leads = Lead.query.filter(Lead.user_id == uid(), Lead.id.in_(ids)).all() if ids else []
    action = request.form.get("action")
    if not leads:
        flash("Select at least one lead.", "warning")
        return redirect(request.referrer or url_for("leads.index"))
    n = 0
    if action == "stage" and request.form.get("stage") in STAGE_LABELS:
        r = request.form.get("reason_id")
        for l in leads:
            n += ops.move_stage(l, request.form["stage"], reason_id=int(r) if r and r.isdigit() else None)
    elif action == "tag" and request.form.get("tag", "").strip():
        name = request.form["tag"].strip()[:40]
        t = Tag.query.filter_by(user_id=uid(), name=name).first() or Tag(user_id=uid(), name=name)
        db.session.add(t)
        for l in leads:
            if t not in l.tags:
                l.tags.append(t)
                n += 1
    elif action == "sales_method" and request.form.get("sales_method_id", "").isdigit():
        sm = owned(Lookup, int(request.form["sales_method_id"]))
        for l in leads:
            l.sales_method_id = sm.id
            n += 1
    elif action == "dnc":
        for l in leads:
            l.dnc = True
            l.contact_permission = "revoked"
            n += 1
    elif action == "cost" and request.form.get("total_cost"):
        try:
            total = D(request.form["total_cost"])
        except ValueError:
            flash("Enter a valid total cost.", "danger")
            return redirect(request.referrer or url_for("leads.index"))
        if any(l.batch_id or l.mailing_round_id for l in leads):
            flash("Some selected leads belong to a batch or mailing round; their cost comes from that record.", "warning")
        free = [l for l in leads if not (l.batch_id or l.mailing_round_id)]
        ACQ._spread(total, free)
        n = len(free)
    elif action == "delete":
        blocked = [l for l in leads if l.policies]
        touched = [l for l in leads if not l.policies]
        rebalance = {(l.batch_id, l.mailing_round_id) for l in touched}
        for l in touched:
            Task.query.filter_by(lead_id=l.id).delete()
            db.session.delete(l)
            n += 1
        db.session.flush()
        for b, r in rebalance:
            if b:
                ACQ.rebalance_batch(db.session.get(LeadBatch, b))
            if r:
                ACQ.rebalance_round(db.session.get(MailingRound, r))
        if blocked:
            flash(f"{len(blocked)} lead(s) with policies were not deleted.", "warning")
    else:
        flash("Choose a bulk action.", "warning")
        return redirect(request.referrer or url_for("leads.index"))
    audit.log("bulk_" + action, "lead", None, {"count": n})
    db.session.commit()
    flash(f"Updated {n} lead(s).", "success")
    return redirect(request.referrer or url_for("leads.index"))


# ---------------------------------------------------------------- export / duplicates
@bp.route("/export.csv")
def export():
    include_contact = request.args.get("contact") == "1"
    leads = _filtered_query().order_by(Lead.acquired_date).all()
    head = ["lead_id", "acquired_date", "stage", "source", "vendor", "campaign", "batch", "classification", "category",
            "method", "solicitation_round", "freshness", "sales_method", "exclusive", "cost", "attempts",
            "first_contact", "last_contact", "dnc", "state", "zip3", "territory", "tags"]
    if include_contact:
        head = head[:1] + ["first_name", "last_name", "phone", "email", "city", "zip"] + head[1:]
    rows = []
    for l in leads:
        base = [l.code, l.acquired_date, STAGE_LABELS.get(l.status), l.source.name if l.source else "",
                l.vendor.name if l.vendor else "", l.campaign.name if l.campaign else "", l.batch.name if l.batch else "",
                l.channel.name if l.channel else "", l.category.name if l.category else "",
                l.method.name if l.method else "", l.solicitation_round or "", l.freshness or "",
                l.sales_method.name if l.sales_method else "", "yes" if l.exclusive else "no", l.cost,
                l.contact_attempts, l.first_contact_date, l.last_contact_date, "yes" if l.dnc else "no", l.state or "",
                (l.zip or "")[:3], l.territory.name if l.territory else "", ";".join(t.name for t in l.tags)]
        if include_contact:
            base = base[:1] + [l.first_name, l.last_name, l.phone, l.email, l.city, l.zip] + base[1:]
        rows.append(base)
    audit.log("export", "lead", None, {"count": len(rows), "contact": include_contact})
    db.session.commit()
    return Response(csvio.to_csv(head, rows), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=leads-{local_today()}.csv"})


@bp.route("/duplicates")
def duplicates():
    leads = Lead.query.filter_by(user_id=uid()).all()
    groups = {}
    for l in leads:
        for key in filter(None, [("phone", l.phone_norm) if l.phone_norm else None,
                                 ("email", l.email_norm) if l.email_norm else None]):
            groups.setdefault(key, []).append(l)
    dup_groups = [(k, v) for k, v in groups.items() if len(v) > 1]
    return render_template("leads/duplicates.html", groups=dup_groups, stage_labels=STAGE_LABELS,
                           subnav=_subnav(), active="duplicates")


@bp.post("/<int:lead_id>/mark-duplicate")
def mark_duplicate(lead_id):
    lead = owned(Lead, lead_id)
    of = request.form.get("of")
    if of == "none":
        lead.duplicate_of_id = None
    elif of and of.isdigit() and int(of) != lead.id:
        lead.duplicate_of_id = owned(Lead, int(of)).id
    audit.log("update", "lead", lead.id, {"duplicate_of": lead.duplicate_of_id})
    db.session.commit()
    flash("Duplicate status updated.", "success")
    return redirect(url_for("leads.duplicates"))


# ---------------------------------------------------------------- CSV import
def _import_dir():
    d = os.path.join(current_app.instance_path, "imports")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


@bp.route("/import", methods=["GET", "POST"])
def import_csv():
    form = ImportForm()
    if form.validate_on_submit():
        raw = form.file.data.read()
        try:
            headers, rows = csvio.read_csv(raw)
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("leads.import_csv"))
        if not rows:
            flash("That file has no data rows.", "warning")
            return redirect(url_for("leads.import_csv"))
        token = secrets.token_hex(12)
        with open(os.path.join(_import_dir(), f"{uid()}-{token}.json"), "w") as f:
            json.dump({"headers": headers, "rows": rows}, f)
        session["import_token"] = token
        return redirect(url_for("leads.import_map"))
    return render_template("leads/import.html", form=form, subnav=_subnav(), active="import",
                           fields=list(csvio.IMPORT_FIELDS))


def _load_import():
    token = session.get("import_token")
    if not token or not token.isalnum():
        return None
    path = os.path.join(_import_dir(), f"{uid()}-{token}.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return path, json.load(f)


@bp.route("/import/map", methods=["GET", "POST"])
def import_map():
    loaded = _load_import()
    if not loaded:
        flash("Upload a CSV file first.", "warning")
        return redirect(url_for("leads.import_csv"))
    path, data = loaded
    headers, rows = data["headers"], data["rows"]
    mapping = csvio.auto_map(headers)
    opts = {"source": choices(LeadSource), "vendor": choices(LeadVendor), "campaign": choices(Campaign),
            "batch": choices(LeadBatch, order=LeadBatch.purchase_date.desc()),
            "category": lookup_choices("lead_category"), "method": lookup_choices("acq_method"),
            "channel": lookup_choices("lead_channel", "Auto-classify"), "sales_method": lookup_choices("sales_method")}
    if request.method == "POST":
        result = _do_import(rows, request.form, headers)
        os.remove(path)
        session.pop("import_token", None)
        return render_template("leads/import_done.html", result=result, subnav=_subnav(), active="import")
    return render_template("leads/import_map.html", headers=headers, rows=rows[:5], count=len(rows), mapping=mapping,
                           fields=list(csvio.IMPORT_FIELDS), opts=opts, subnav=_subnav(), active="import",
                           today=local_today())


def _do_import(rows, form, headers):
    colmap = {}
    for i, h in enumerate(headers):
        f = form.get(f"map_{i}")
        if f and f in csvio.IMPORT_FIELDS:
            colmap[h] = f
    def opt(name):
        v = form.get(name)
        return int(v) if v and v.isdigit() else None
    defaults = {k: opt(k) for k in ("source", "vendor", "campaign", "batch", "category", "method", "channel", "sales_method")}
    for k, model in (("source", LeadSource), ("vendor", LeadVendor), ("campaign", Campaign), ("batch", LeadBatch)):
        if defaults[k]:
            owned(model, defaults[k])
    for k in ("category", "method", "channel", "sales_method"):
        if defaults[k]:
            owned(Lookup, defaults[k])
    rnd = form.get("solicitation_round")
    fresh = form.get("freshness") if form.get("freshness") in ("fresh", "aged", "recycled") else None
    default_date = local_today()
    try:
        if form.get("acquired_date"):
            from datetime import date
            default_date = date.fromisoformat(form["acquired_date"])
    except ValueError:
        pass
    dup_mode = form.get("duplicates", "skip")
    territories = Territory.query.filter_by(user_id=uid()).all()
    created, skipped, errors, flagged = [], 0, [], 0
    seen = set()
    rules = current_user.settings.task_rules
    from ..services import tasks as T
    for n, r in enumerate(rows, start=2):
        rec = {f: r.get(h, "") for h, f in colmap.items()}
        try:
            first, last = rec.get("first_name", "").strip(), rec.get("last_name", "").strip()
            if not first and rec.get("full_name"):
                parts = rec["full_name"].strip().split()
                first, last = (parts[0], " ".join(parts[1:])) if parts else ("", "")
            if not first:
                raise ValueError("missing first name")
            phone, email = rec.get("phone", ""), rec.get("email", "")
            key = (csvio.norm_phone(phone), csvio.norm_email(email))
            dups = ops.find_duplicates(uid(), phone, email)
            in_file = (key[0] and ("p", key[0]) in seen) or (key[1] and ("e", key[1]) in seen)
            if (dups or in_file) and dup_mode == "skip":
                skipped += 1
                continue
            lead = Lead(user_id=uid(), code=ops.next_code(uid()), first_name=csvio.strip_formula(first)[:60],
                        last_name=csvio.strip_formula(last)[:60], phone=phone[:32] or None,
                        email=(email[:255] or None), city=csvio.strip_formula(rec.get("city", ""))[:80] or None,
                        state=(rec.get("state", "")[:2].upper() or None), zip=(rec.get("zip", "")[:10] or None),
                        county=csvio.strip_formula(rec.get("county", ""))[:60] or None,
                        acquired_date=csvio.parse_date(rec.get("acquired_date")) or default_date,
                        notes=csvio.strip_formula(rec.get("notes", ""))[:5000] or None,
                        source_id=defaults["source"], vendor_id=defaults["vendor"], campaign_id=defaults["campaign"],
                        batch_id=defaults["batch"], category_id=defaults["category"], method_id=defaults["method"],
                        channel_id=defaults["channel"], sales_method_id=defaults["sales_method"], freshness=fresh,
                        solicitation_round=int(rnd) if rnd and rnd.isdigit() else None)
            if rec.get("age", "").isdigit():
                lead.age = int(rec["age"]) if 18 <= int(rec["age"]) <= 110 else None
            for dim, kind, attr in (("source", None, "source_id"), ("category", "lead_category", "category_id"),
                                    ("method", "acq_method", "method_id")):
                if rec.get(dim) and not getattr(lead, attr):
                    if kind:
                        lk = ops.lookup_by_name(uid(), kind, rec[dim])
                        setattr(lead, attr, lk.id if lk else None)
                    else:
                        src = LeadSource.query.filter(LeadSource.user_id == uid(),
                                                      db.func.lower(LeadSource.name) == rec[dim].lower()).first()
                        lead.source_id = src.id if src else None
            if rec.get("solicitation_round", "").isdigit() and not lead.solicitation_round:
                lead.solicitation_round = int(rec["solicitation_round"])
            if rec.get("cost") and not lead.batch_id:
                lead.cost = D(rec["cost"])
            if lead.zip and not __import__("re").fullmatch(r"\d{5}(-\d{4})?", lead.zip):
                raise ValueError("invalid ZIP")
            if dups or in_file:
                lead.duplicate_of_id = dups[0].id if dups else None
                flagged += 1
            ops.normalize_contact(lead)
            m = {k: rec.get(k) for k in ("mortgage_amount", "origination_date", "mailer_date", "response_date")}
            if any(m.values()):
                lead.mortgage = MortgageInfo(original_amount=D(m["mortgage_amount"]) if m["mortgage_amount"] else None,
                                             origination_date=csvio.parse_date(m["origination_date"]),
                                             original_mailer_date=csvio.parse_date(m["mailer_date"]),
                                             response_date=csvio.parse_date(m["response_date"]))
            db.session.add(lead)
            db.session.flush()
            ops.assign_territory(lead, territories)
            ops.auto_classify(lead)
            db.session.add(ops.LeadStageHistory(lead=lead, from_stage=None, to_stage="new"))
            T.on_lead_created(lead, rules)
            created.append(lead)
            if key[0]:
                seen.add(("p", key[0]))
            if key[1]:
                seen.add(("e", key[1]))
        except (ValueError, ArithmeticError) as e:
            errors.append((n, str(e)))
    ACQ.rebalance_for(created)
    audit.log("import", "lead", None, {"created": len(created), "skipped": skipped, "errors": len(errors)})
    db.session.commit()
    return {"created": len(created), "skipped": skipped, "errors": errors[:50], "error_count": len(errors),
            "flagged": flagged}


# ---------------------------------------------------------------- batches
@bp.route("/batches")
def batches():
    rows = LeadBatch.query.filter_by(user_id=uid()).order_by(LeadBatch.purchase_date.desc()).all()
    counts = dict(db.session.query(Lead.batch_id, db.func.count(Lead.id)).filter(Lead.user_id == uid(),
                  Lead.batch_id.isnot(None)).group_by(Lead.batch_id).all())
    return render_template("leads/batches.html", batches=rows, counts=counts, subnav=_subnav(), active="batches")


def _batch_form_choices(form):
    form.vendor_id.choices = choices(LeadVendor)
    form.source_id.choices = choices(LeadSource)
    form.channel_id.choices = lookup_choices("lead_channel")


@bp.route("/batches/new", methods=["GET", "POST"])
@bp.route("/batches/<int:batch_id>/edit", methods=["GET", "POST"])
def batch_form(batch_id=None):
    b = owned(LeadBatch, batch_id) if batch_id else None
    form = BatchForm(obj=b)
    _batch_form_choices(form)
    if request.method == "GET" and not b:
        form.purchase_date.data = local_today()
    if form.validate_on_submit():
        b = b or LeadBatch(user_id=uid())
        form.populate_obj(b)
        b.cost_per_lead = form.cost_per_lead.data or 0
        b.credits = form.credits.data or 0
        b.total_cost = form.total_cost.data if form.total_cost.data is not None else ACQ.batch_total(b.quantity, b.cost_per_lead)
        if not form.cost_per_lead.data and b.quantity:
            b.cost_per_lead = (D(b.total_cost) / b.quantity).quantize(D("0.01"))
        b.freshness = b.freshness or None
        db.session.add(b)
        db.session.flush()
        ACQ.rebalance_batch(b)
        audit.log("save", "batch", b.id, {"quantity": b.quantity, "total_cost": b.total_cost})
        db.session.commit()
        flash("Batch saved. Lead costs in this batch were updated from the batch total.", "success")
        return redirect(url_for("analytics.batch_detail", batch_id=b.id))
    return render_template("leads/simple_form.html", form=form, title=("Edit batch" if b else "New lead batch"),
                           subnav=_subnav(), active="batches", back=url_for("leads.batches"),
                           intro="A batch is one purchase of leads. Its total cost (minus credits) is spread evenly across the leads you assign to it.")


@bp.post("/batches/<int:batch_id>/delete")
def batch_delete(batch_id):
    b = owned(LeadBatch, batch_id)
    Lead.query.filter_by(batch_id=b.id).update({"batch_id": None})
    audit.log("delete", "batch", b.id)
    db.session.delete(b)
    db.session.commit()
    flash("Batch deleted. Its leads were kept (their cost stays as last calculated).", "success")
    return redirect(url_for("leads.batches"))


# ---------------------------------------------------------------- campaigns & mailing rounds
@bp.route("/campaigns")
def campaigns():
    rows = Campaign.query.filter_by(user_id=uid()).order_by(Campaign.start_date.desc().nullslast(), Campaign.name).all()
    metrics = {c.id: ACQ.campaign_metrics(c)[1] for c in rows}
    lead_counts = dict(db.session.query(Lead.campaign_id, db.func.count(Lead.id)).filter(
        Lead.user_id == uid(), Lead.campaign_id.isnot(None)).group_by(Lead.campaign_id).all())
    return render_template("leads/campaigns.html", campaigns=rows, metrics=metrics, lead_counts=lead_counts,
                           subnav=_subnav(), active="campaigns")


@bp.route("/campaigns/new", methods=["GET", "POST"])
@bp.route("/campaigns/<int:campaign_id>/edit", methods=["GET", "POST"])
def campaign_form(campaign_id=None):
    c = owned(Campaign, campaign_id) if campaign_id else None
    form = CampaignForm(obj=c)
    form.source_id.choices = choices(LeadSource)
    form.vendor_id.choices = choices(LeadVendor)
    form.territory_id.choices = choices(Territory)
    if form.validate_on_submit():
        c = c or Campaign(user_id=uid())
        form.populate_obj(c)
        db.session.add(c)
        db.session.flush()
        audit.log("save", "campaign", c.id)
        db.session.commit()
        flash("Campaign saved.", "success")
        return redirect(url_for("leads.campaign_detail", campaign_id=c.id))
    return render_template("leads/simple_form.html", form=form, title=("Edit campaign" if c else "New campaign"),
                           subnav=_subnav(), active="campaigns", back=url_for("leads.campaigns"),
                           intro="Use a campaign for purchased-lead programs or your own mailers. Mailer details are optional and only needed when you run the mailing yourself.")


@bp.route("/campaigns/<int:campaign_id>")
def campaign_detail(campaign_id):
    c = owned(Campaign, campaign_id)
    rounds, tot = ACQ.campaign_metrics(c)
    leads = Lead.query.filter_by(user_id=uid(), campaign_id=c.id).order_by(Lead.acquired_date.desc()).limit(200).all()
    return render_template("leads/campaign_detail.html", c=c, rounds=rounds, tot=tot, leads=leads,
                           round_form=RoundForm(), stage_labels=STAGE_LABELS, subnav=_subnav(), active="campaigns")


@bp.route("/campaigns/<int:campaign_id>/rounds/new", methods=["POST"])
@bp.route("/rounds/<int:round_id>/edit", methods=["GET", "POST"])
def round_form(campaign_id=None, round_id=None):
    r = owned(MailingRound, round_id) if round_id else None
    c = r.campaign if r else owned(Campaign, campaign_id)
    form = RoundForm(obj=r)
    if form.validate_on_submit():
        clash = MailingRound.query.filter(MailingRound.campaign_id == c.id, MailingRound.round_no == form.round_no.data,
                                          MailingRound.id != (r.id if r else 0)).first()
        if clash:
            flash(f"Round {form.round_no.data} already exists for this campaign.", "danger")
            return redirect(url_for("leads.campaign_detail", campaign_id=c.id))
        r = r or MailingRound(user_id=uid(), campaign_id=c.id)
        form.populate_obj(r)
        db.session.add(r)
        db.session.flush()
        ACQ.rebalance_round(r)
        audit.log("save", "mailing_round", r.id)
        db.session.commit()
        flash("Mailing round saved. Costs were spread across the round's respondents.", "success")
        return redirect(url_for("leads.campaign_detail", campaign_id=c.id))
    if request.method == "POST":
        flash("Check the round details: " + "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()), "danger")
        return redirect(url_for("leads.campaign_detail", campaign_id=c.id))
    return render_template("leads/simple_form.html", form=form, title=f"Edit round {r.round_no} — {c.name}",
                           subnav=_subnav(), active="campaigns", back=url_for("leads.campaign_detail", campaign_id=c.id))


@bp.post("/rounds/<int:round_id>/delete")
def round_delete(round_id):
    r = owned(MailingRound, round_id)
    cid = r.campaign_id
    Lead.query.filter_by(mailing_round_id=r.id).update({"mailing_round_id": None})
    db.session.delete(r)
    audit.log("delete", "mailing_round", round_id)
    db.session.commit()
    flash("Round deleted.", "success")
    return redirect(url_for("leads.campaign_detail", campaign_id=cid))


@bp.post("/campaigns/<int:campaign_id>/delete")
def campaign_delete(campaign_id):
    c = owned(Campaign, campaign_id)
    Lead.query.filter_by(campaign_id=c.id).update({"campaign_id": None})
    for r in c.rounds:
        Lead.query.filter_by(mailing_round_id=r.id).update({"mailing_round_id": None})
    db.session.delete(c)
    audit.log("delete", "campaign", campaign_id)
    db.session.commit()
    flash("Campaign deleted. Leads were kept.", "success")
    return redirect(url_for("leads.campaigns"))


# ---------------------------------------------------------------- territories
@bp.route("/territories", methods=["GET", "POST"])
def territories():
    form = TerritoryForm()
    if form.validate_on_submit():
        t = Territory(user_id=uid())
        form.populate_obj(t)
        db.session.add(t)
        db.session.commit()
        flash("Territory added. Use “Assign by ZIP” to tag existing leads.", "success")
        return redirect(url_for("leads.territories"))
    rows = Territory.query.filter_by(user_id=uid()).order_by(Territory.name).all()
    counts = dict(db.session.query(Lead.territory_id, db.func.count(Lead.id)).filter(
        Lead.user_id == uid(), Lead.territory_id.isnot(None)).group_by(Lead.territory_id).all())
    return render_template("leads/territories.html", form=form, rows=rows, counts=counts, subnav=_subnav(),
                           active="territories")


@bp.route("/territories/<int:tid>/edit", methods=["GET", "POST"])
def territory_edit(tid):
    t = owned(Territory, tid)
    form = TerritoryForm(obj=t)
    if form.validate_on_submit():
        form.populate_obj(t)
        db.session.commit()
        flash("Territory saved.", "success")
        return redirect(url_for("leads.territories"))
    return render_template("leads/simple_form.html", form=form, title="Edit territory", subnav=_subnav(),
                           active="territories", back=url_for("leads.territories"))


@bp.post("/territories/<int:tid>/delete")
def territory_delete(tid):
    t = owned(Territory, tid)
    Lead.query.filter_by(territory_id=t.id).update({"territory_id": None})
    db.session.delete(t)
    db.session.commit()
    flash("Territory deleted.", "success")
    return redirect(url_for("leads.territories"))


@bp.post("/territories/assign")
def territory_assign():
    terrs = Territory.query.filter_by(user_id=uid()).all()
    n = 0
    for l in Lead.query.filter_by(user_id=uid(), territory_id=None).all():
        ops.assign_territory(l, terrs)
        n += 1 if l.territory_id else 0
    db.session.commit()
    flash(f"Assigned {n} lead(s) to territories by ZIP.", "success")
    return redirect(url_for("leads.territories"))
