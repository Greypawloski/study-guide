from flask import render_template, request
from flask_login import current_user
from sqlalchemy.orm import selectinload

from ..models import PIPELINE_STAGES, STAGE_LABELS, Lead, LeadSource
from ..services import dashboard as DB
from ..services import funnel as FN
from ..models import utcnow
from . import private_bp
from .common import choices, lookup_choices, uid

bp = private_bp("pipeline", url_prefix="/pipeline")
PER_COLUMN = 60


@bp.route("/")
def index():
    show_closed = request.args.get("closed") == "1"
    q = Lead.query.filter(Lead.user_id == uid()).options(selectinload(Lead.source), selectinload(Lead.policies))
    src = request.args.get("source")
    if src and src.isdigit():
        q = q.filter(Lead.source_id == int(src))
    ch = request.args.get("channel")
    if ch and ch.isdigit():
        q = q.filter(Lead.channel_id == int(ch))
    leads = q.order_by(Lead.stage_changed_at.desc()).all()
    cols = []
    for key, label, kind in PIPELINE_STAGES:
        if kind == "closed" and not show_closed:
            continue
        items = [l for l in leads if l.status == key]
        cols.append({"key": key, "label": label, "kind": kind, "count": len(items), "cards": items[:PER_COLUMN]})
    closed_count = sum(1 for l in leads if dict((k, t) for k, _, t in PIPELINE_STAGES).get(l.status) == "closed")
    return render_template("pipeline/board.html", cols=cols, show_closed=show_closed, closed_count=closed_count,
                           stages=PIPELINE_STAGES, now=utcnow(), sources=choices(LeadSource, blank="All sources"),
                           channels=lookup_choices("lead_channel", "All classifications"),
                           reasons={"lost": lookup_choices("lost_reason", "No reason"),
                                    "declined": lookup_choices("decline_reason", "No reason")})


@bp.route("/analytics")
def analytics():
    leads = DB.load_leads(uid())
    now = utcnow()
    durations = FN.stage_durations(leads, now)
    conv = FN.stage_conversion(leads)
    cycle = FN.cycle_times(leads)
    reasons = FN.reasons(leads)
    return render_template("pipeline/analytics.html", durations=durations, conv=conv, cycle=cycle, reasons=reasons,
                           labels=STAGE_LABELS, stages=PIPELINE_STAGES)
