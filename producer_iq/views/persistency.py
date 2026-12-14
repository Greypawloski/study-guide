from collections import Counter

from flask import render_template, request
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..services import dashboard as DB
from ..services import persistency as P
from . import private_bp
from .common import uid

bp = private_bp("persistency", url_prefix="/persistency")

GROUPS = [
    ("carrier", "Carrier", lambda p: p.carrier.name if p.carrier else None),
    ("source", "Lead source", lambda p: p.lead.source.name if p.lead and p.lead.source else None),
    ("channel", "Lead classification", lambda p: p.lead.channel.name if p.lead and p.lead.channel else None),
    ("method", "Acquisition method", lambda p: p.lead.method.name if p.lead and p.lead.method else None),
    ("product", "Product", lambda p: p.product.name if p.product else None),
    ("sales_method", "Sales method", lambda p: p.lead.sales_method.name if p.lead and p.lead.sales_method else None),
    ("medium", "Analog vs. digital", lambda p: p.lead.source.channel.title() if p.lead and p.lead.source else None),
    ("premium", "Premium range", lambda p: _premium_band(p)),
]


def _premium_band(p):
    m = float(p.annual_premium or 0) / 12
    return ("Under $50/mo" if m < 50 else "$50–99/mo" if m < 100 else "$100–149/mo" if m < 150 else "$150+/mo")


@bp.route("/", methods=["GET", "POST"])
def index():
    s = current_user.settings
    if request.method == "POST":
        s.persistency_include_unpaid = request.form.get("include_unpaid") == "1"
        if request.form.get("death_claims") in ("exclude", "persist", "lapse"):
            s.persistency_death_claims = request.form["death_claims"]
        try:
            s.grace_days = max(0, min(90, int(request.form.get("grace_days", s.grace_days))))
        except ValueError:
            pass
        db.session.commit()
    asof = local_today()
    m = P.Method.from_settings(s)
    pols = [p for p in DB.load_policies(uid()) if p.issue_date]
    overall = P.curve(pols, asof, m)
    group_key = request.args.get("by", "carrier")
    gdef = next((g for g in GROUPS if g[0] == group_key), GROUPS[0])
    grouped = P.by_group(pols, gdef[2], asof, m)
    heat = P.cohort_heatmap(pols, asof, m)
    timing = P.lapse_timing(pols)
    reasons = Counter(p.cancel_reason.name for p in pols if p.cancel_reason and p.status in ("lapsed", "cancelled"))
    curve_chart = {"type": "line", "labels": [f"{c['days']}d" for c in overall], "percent": True,
                   "datasets": [{"label": "All policies", "data": [float(c["rate"]) if c["rate"] is not None else None for c in overall], "color": "primary"}]
                   + [{"label": g, "data": [float(c["rate"]) if c["rate"] is not None else None for c in cs]} for g, cs in list(grouped.items())[:6]]}
    timing_chart = {"type": "bar", "labels": [f"Month {k}" for k in timing], "datasets": [{"label": "Terminations", "data": list(timing.values()), "color": "bad"}]}
    return render_template("persistency/index.html", overall=overall, grouped=grouped, heat=heat, groups=GROUPS,
                           group_key=group_key, group_label=gdef[1], method=m, reasons=reasons.most_common(),
                           curve_chart=curve_chart, timing_chart=timing_chart, checkpoints=P.CHECKPOINTS, s=s,
                           n_policies=len(pols))
