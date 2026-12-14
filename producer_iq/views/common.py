"""Shared view helpers: ownership checks, select choices, filters."""
from datetime import date

from flask import abort, request
from flask_login import current_user

from ..extensions import db
from ..models import (Campaign, Carrier, Lead, LeadBatch, LeadSource, LeadVendor, Lookup, MailingRound, Policy,
                      Product, Territory)
from ..services import ops
from ..services.periods import PRESET_LABELS, prior, resolve


def owned(model, obj_id):
    """Fetch a record that belongs to the current user or 404 (authorization check)."""
    obj = db.session.get(model, obj_id)
    if obj is None or getattr(obj, "user_id", None) != current_user.id:
        abort(404)
    return obj


def uid():
    return current_user.id


def settings():
    return current_user.settings


def choices(model, blank="—", label="name", order=None, **filters):
    q = model.query.filter_by(user_id=uid(), **filters)
    q = q.order_by(order if order is not None else getattr(model, label))
    out = [("", blank)] if blank is not None else []
    return out + [(o.id, getattr(o, label)) for o in q.all()]


def lookup_choices(kind, blank="—"):
    out = [("", blank)] if blank is not None else []
    return out + [(l.id, l.name) for l in ops.lookups(uid(), kind)]


def lead_form_choices(form):
    form.source_id.choices = choices(LeadSource)
    form.vendor_id.choices = choices(LeadVendor)
    form.campaign_id.choices = choices(Campaign)
    form.batch_id.choices = choices(LeadBatch, order=LeadBatch.purchase_date.desc())
    rounds = MailingRound.query.filter_by(user_id=uid()).join(Campaign).order_by(Campaign.name, MailingRound.round_no).all()
    form.mailing_round_id.choices = [("", "—")] + [(r.id, f"{r.campaign.name} · round {r.round_no}") for r in rounds]
    form.category_id.choices = lookup_choices("lead_category")
    form.method_id.choices = lookup_choices("acq_method")
    form.channel_id.choices = lookup_choices("lead_channel", blank="Auto-classify")
    form.sales_method_id.choices = lookup_choices("sales_method")
    form.territory_id.choices = choices(Territory, blank="Auto (by ZIP)")


def carrier_product_choices(form):
    form.carrier_id.choices = choices(Carrier, blank="Select carrier", active=True)
    prods = Product.query.filter_by(user_id=uid(), active=True).join(Carrier).order_by(Carrier.name, Product.name).all()
    form.product_id.choices = [("", "Select product")] + [(p.id, f"{p.carrier.name} — {p.name}") for p in prods]
    return prods


def policy_choices(blank="— none —"):
    pols = Policy.query.filter_by(user_id=uid()).order_by(Policy.app_date.desc()).all()
    return [("", blank)] + [(p.id, f"#{p.id} {p.label}") for p in pols]


def period_from_request(default="this_month"):
    from .. import local_today
    preset = request.args.get("period", default)
    if preset not in PRESET_LABELS:
        preset = default
    s = e = None
    try:
        if request.args.get("start"):
            s = date.fromisoformat(request.args["start"])
        if request.args.get("end"):
            e = date.fromisoformat(request.args["end"])
    except ValueError:
        s = e = None
    start, end = resolve(preset, local_today(), s, e)
    return preset, start, end, prior(start, end)


def int_arg(name):
    v = request.args.get(name)
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def lead_filters(q, args):
    """Apply dashboard dimension filters (lead source, category, carrier handled elsewhere)."""
    for arg, col in (("source", Lead.source_id), ("category", Lead.category_id), ("method", Lead.method_id),
                     ("sales_method", Lead.sales_method_id), ("channel", Lead.channel_id),
                     ("vendor", Lead.vendor_id), ("batch", Lead.batch_id)):
        v = args.get(arg)
        if v and v.isdigit():
            q = q.filter(col == int(v))
    return q
