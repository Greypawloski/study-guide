from flask import render_template, request
from flask_login import current_user

from .. import local_today
from ..models import Carrier, LeadSource, Lookup, Product, Task
from ..money import D
from ..services import dashboard as DB
from ..services import tasks as T
from ..services.periods import PRESETS
from . import private_bp
from .common import choices, lookup_choices, period_from_request

bp = private_bp("overview")

KPI_DEFS = [
    # key, label, fmt, tooltip, tone_good ('up'/'down'/None)
    ("leads", "Leads received", "int", "Leads whose acquisition date falls in the period.", "up"),
    ("contacted", "Leads contacted", "int", "Leads acquired in the period that have been reached (any time to date).", "up"),
    ("contact_rate", "Contact rate", "ratio", "Leads contacted ÷ leads received in the period.", "up"),
    ("appointments", "Appointments booked", "int", "Appointments scheduled for dates in the period.", "up"),
    ("show_rate", "Appointment show rate", "ratio", "Completed ÷ (completed + no-show + cancelled) appointments in the period.", "up"),
    ("applications", "Applications submitted", "int", "Applications with a submission date in the period.", "up"),
    ("issued", "Policies issued", "int", "Policies with an issue date in the period.", "up"),
    ("paid", "Issued & paid", "int", "Issued policies whose first premium was collected in the period.", "up"),
    ("submitted_ap", "Submitted AP", "money", "Annualized premium on applications submitted in the period (premium × payments per year).", "up"),
    ("issued_ap", "Issued AP", "money", "Annualized premium on policies issued in the period.", "up"),
    ("paid_ap", "Paid AP", "money", "Annualized premium on policies whose first premium was collected in the period.", "up"),
    ("projected", "Gross projected commission", "money", "First-year commission on policies issued in the period (earned amount only for policies that already terminated). A projection, not income.", "up"),
    ("advances", "Advances received", "money", "Advance payments deposited in the period. Advances are not fully earned income.", None),
    ("earned", "Earned commission", "money", "Commission that vested during the period as premium months were paid (first-year vesting + renewals).", "up"),
    ("unearned", "Unearned advances", "money", "Advance dollars on in-force policies not yet earned by paid premium months (as of period end).", "down"),
    ("exposure", "Chargeback exposure", "money", "Unearned advances inside the chargeback period plus expected chargebacks on terminated policies not yet charged back (as of period end).", "down"),
    ("chargebacks", "Actual chargebacks", "money", "Chargebacks recorded in the period, net of reversals.", "down"),
    ("net_cash", "Net cash commission", "money", "Commission payments − chargebacks − agency deductions, by deposit date in the period.", "up"),
    ("acq", "Lead acquisition cost", "money", "Cost of leads acquired in the period (incl. batch and mailer costs) + direct expenses tagged to lead sources.", "down"),
    ("total_exp", "Total operating expenses", "money", "Lead acquisition cost + all other business expenses dated in the period (acquisition mirror categories excluded to avoid double counting).", "down"),
    ("profit", "Net cash profit (pre-tax)", "money", "Net cash commission − total operating expenses. Cash basis; not accounting or tax advice.", "up"),
    ("per_hour", "Earned per working hour", "money", "Earned commission ÷ hours worked (activity tracker) in the period.", "up"),
    ("avg_ap", "Avg AP per policy", "money", "Issued AP ÷ policies issued in the period.", "up"),
    ("placement_rate", "Placement rate", "ratio", "Applications submitted in the period that are now issued and paid ÷ applications submitted in the period.", "up"),
    ("closing_rate", "Closing rate", "ratio", "Leads with an application ÷ leads who received a presentation (completed appointment or application), for leads received in the period.", "up"),
    ("persistency", "Policy persistency", "persist", "Share of eligible placed policies still in force and paid at 365 days (90 days when no policy is a year old yet). Cohort-based; see Persistency for the method.", "up"),
]
PRIMARY = ["issued_ap", "net_cash", "profit", "exposure"]


@bp.route("/")
def index():
    preset, start, end, (pstart, pend) = period_from_request()
    args = request.args
    asof = local_today()
    s = current_user.settings
    leads = DB.load_leads(current_user.id, args)
    policies = [p for p in DB.load_policies(current_user.id) if DB.policy_matches(p, args)]
    k = DB.kpis(current_user.id, start, end, args, asof, leads, policies, s)
    prev = DB.kpis(current_user.id, pstart, pend, args, asof, leads, policies, s) if pstart else None
    deltas = DB.with_deltas(k, prev) if prev else {}
    goal = DB.goal_for(current_user.id, asof.replace(day=1))
    chart = DB.charts(current_user.id, policies, leads, asof, start, end, goal.issued_ap if goal else 0, s)
    T.sync_all(current_user.id, s.task_rules, asof)
    from ..extensions import db
    db.session.commit()
    tasks = (Task.query.filter(Task.user_id == current_user.id, Task.status == "open", Task.due_date <= asof)
             .order_by(Task.due_date, Task.priority).limit(6).all())
    filters = {
        "source": choices(LeadSource, blank="All sources"), "category": lookup_choices("lead_category", "All categories"),
        "carrier": choices(Carrier, blank="All carriers"), "product_type": lookup_choices("product_category", "All product types"),
        "sales_method": lookup_choices("sales_method", "All sales methods"),
        "channel": lookup_choices("lead_channel", "All classifications"),
    }
    active_filters = sum(1 for f in filters if args.get(f))
    return render_template("overview.html", k=k, deltas=deltas, defs=KPI_DEFS, primary=PRIMARY, preset=preset,
                           presets=PRESETS, start=start, end=end, ch=chart, keep={k: v for k, v in args.items() if k not in ('period', 'start', 'end')}, tasks=tasks, filters=filters,
                           active_filters=active_filters, goal=goal, has_data=bool(leads or policies))
