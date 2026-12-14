"""Printable / CSV reports. Reports identify leads by lead ID, never by name or contact details."""
import io
import csv
from collections import defaultdict
from datetime import timedelta

from flask import Response, abort, render_template, request
from flask_login import current_user

from .. import local_today, user_tz
from ..extensions import db
from ..models import Carrier, Expense, POLICY_STATUS_LABELS
from ..money import D, ZERO, q2
from ..services import audit, csvio
from ..services import dashboard as DB
from ..services import finance as F
from ..services import forecast as FC
from ..services import funnel as FN
from ..services import kpi as K
from ..services import ledger as L
from ..services import persistency as P
from ..services import profitability as PR
from ..services.periods import PRESETS, within
from . import private_bp
from .common import period_from_request, uid

bp = private_bp("reports", url_prefix="/reports")

REPORTS = [
    ("daily", "Daily production report", "Today’s dials, pickups, presentations, closes and applications.", "this_week"),
    ("weekly", "Weekly performance report", "KPIs for the week with a day-by-day breakdown.", "this_week"),
    ("monthly", "Monthly business review", "Production, commissions, expenses, profit and goal progress.", "this_month"),
    ("carrier", "Carrier performance report", "Placement, chargebacks, persistency and commission by carrier.", "year"),
    ("lead_source", "Lead source profitability report", "Chargeback-adjusted profitability by lead classification and source.", "all"),
    ("commission", "Commission reconciliation report", "Expected vs. received commission per policy.", "all"),
    ("chargeback", "Chargeback exposure report", "Unearned advances, pending chargebacks and reserve scenarios.", "all"),
    ("persistency", "Persistency report", "Cohort persistency overall and by carrier and lead source.", "all"),
    ("expense", "Expense report", "Expenses by category with the full register.", "this_month"),
    ("goal", "Goal progress report", "Month-to-date production against goals with projected month-end.", "this_month"),
]
RMAP = {r[0]: r for r in REPORTS}


@bp.route("/")
def index():
    return render_template("reports/index.html", reports=REPORTS)


def _sec(title, cols, rows, note=None):
    return {"title": title, "cols": cols, "rows": rows, "note": note}


def m(v):
    return f"{D(v):,.2f}" if v is not None else "N/A"


def p(v):
    if isinstance(v, dict):
        v = v.get("rate")
    return f"{float(v):.1f}%" if v is not None else "N/A"


def build(kind, start, end):
    asof = local_today()
    s = current_user.settings
    secs = []
    if kind in ("daily", "weekly"):
        d = K.load(uid(), user_tz(), s.windows)
        k = K.compute(d, K.Filters(start=start, end=end))
        secs.append(_sec("Activity", ["Metric", "Value"], [
            ["Dials", k["dials"]], ["Pickups", k["pickups"]], ["Pickup ratio", p(k["pickup_ratio"])],
            ["Appointments booked", k["appointments"]], ["Presentations", k["presentations"]], ["Closes", k["closes"]],
            ["Applications submitted", k["applications"]], ["Submitted AP", m(k["submitted_ap"])],
            ["Average submitted AP", m(k["avg_submitted_ap"])], ["Closing ratio", p(k["closing_ratio"])],
            ["Dialing hours", f"{k['dial_hours']:.2f}"], ["AP per dialing hour", m(k["ap_per_dial_hour"])]]))
        rows = []
        dcur = start or asof
        while dcur <= (end or asof):
            kk = K.compute(d, K.Filters(start=dcur, end=dcur))
            rows.append([dcur.strftime("%a %m/%d"), kk["dials"], kk["pickups"], kk["appointments"], kk["presentations"],
                         kk["closes"], kk["applications"], m(kk["submitted_ap"])])
            dcur += timedelta(days=1)
        secs.append(_sec("By day", ["Day", "Dials", "Pickups", "Appts", "Presentations", "Closes", "Apps", "Submitted AP"], rows))
        apps = [a for a in d.apps if a.submitted_date and within(a.submitted_date, start, end)]
        secs.append(_sec("Applications submitted", ["Date", "Lead ID", "Carrier", "Product", "AP", "Status"],
                         [[a.submitted_date, a.lead.code if a.lead else "", a.carrier.name if a.carrier else "",
                           a.product.name if a.product else "", m(a.annual_premium),
                           POLICY_STATUS_LABELS.get(a.policy.status, "") if a.policy else ""] for a in apps]))
    elif kind == "monthly":
        k = DB.kpis(uid(), start, end, {}, asof, settings=s)
        secs.append(_sec("Business summary", ["Metric", "Value"], [
            ["Leads received", k["leads"]], ["Contact rate", p(k["contact_rate"])], ["Applications", k["applications"]],
            ["Policies issued", k["issued"]], ["Issued & paid", k["paid"]], ["Submitted AP", m(k["submitted_ap"])],
            ["Issued AP", m(k["issued_ap"])], ["Paid AP", m(k["paid_ap"])], ["Advances received", m(k["advances"])],
            ["Earned commission", m(k["earned"])], ["Chargebacks", m(k["chargebacks"])], ["Net cash commission", m(k["net_cash"])],
            ["Lead acquisition cost", m(k["acq"])], ["Total operating expenses", m(k["total_exp"])],
            ["Net cash profit (pre-tax)", m(k["profit"])], ["Unearned advances (period end)", m(k["unearned"])],
            ["Chargeback exposure (period end)", m(k["exposure"])], ["Placement rate", p(k["placement_rate"])],
            ["Persistency", p(k["persistency"])]]))
        secs += build("lead_source", start, end)[:1]
        secs += build("goal", start, end)
    elif kind == "carrier":
        pols = [x for x in DB.load_policies(uid()) if x.issue_date and within(x.issue_date, start, end)]
        meth = P.Method.from_settings(s)
        g = defaultdict(list)
        for x in pols:
            g[x.carrier.name if x.carrier else "Unassigned"].append(x)
        rows = []
        for name, ps in sorted(g.items()):
            ms = [L.policy_money(x, asof) for x in ps]
            placed = [mm for mm in ms if mm.placed]
            rows.append([name, len(ps), len(placed), m(sum((x.annual_premium for x in ps), ZERO)),
                         p(FN.ratio(len(placed), len(ps))), p(FN.ratio(sum(1 for mm in placed if mm.chargebacks > 0), len(placed))),
                         p(P.rate(ps, 90, asof, meth)), p(P.rate(ps, 365, asof, meth)),
                         m(sum((mm.net_cash for mm in ms), ZERO)), m(sum((mm.exposure for mm in ms), ZERO))])
        secs.append(_sec("By carrier (policies issued in period)", ["Carrier", "Issued", "Paid", "Issued AP", "Paid rate",
                                                                    "Chargeback rate", "90-day persistency", "365-day persistency",
                                                                    "Net cash commission", "Exposure"], rows))
    elif kind == "lead_source":
        from .analytics import build_ctx
        ctx = build_ctx(start, end)
        for dim in ("channel", "source"):
            rows = []
            for r in PR.compare(ctx, dim):
                rows.append([r["label"], r["n"], m(r["acq_total"]), p(r["contact_rate"]), p(r["closing_rate"]),
                             p(r["paid_conversion"]), m(r["net_cash_commission"]), m(r["chargebacks"]), m(r["exposure"]),
                             m(r["net_profit"]), m(r["profit_per_lead"]), p(r["roi"]), r["maturity"][0]])
            secs.append(_sec(f"Profitability by {PR.DIMENSIONS[dim][0].lower()} (leads acquired in period)",
                             ["Cohort", "Leads", "Acq. cost", "Contact", "Closing", "Paid conv.", "Net cash comm.",
                              "Chargebacks", "Exposure", "Net profit", "Profit/lead", "ROI", "Maturity"], rows,
                             "Associations, not proof of cause. Immature cohorts have not yet had time to generate chargebacks."))
    elif kind == "commission":
        rows = []
        for x in DB.load_policies(uid()):
            if not x.issue_date or not within(x.issue_date, start, end):
                continue
            mm = L.policy_money(x, asof)
            rows.append([x.id, x.lead.code if x.lead else "", x.carrier.name if x.carrier else "", f"{mm.months_paid:.1f}",
                         m(mm.expected_to_date), m(mm.gross_paid), m(mm.chargebacks), m(mm.variance), mm.recon_status])
        secs.append(_sec("Reconciliation", ["Policy", "Lead ID", "Carrier", "Months paid", "Expected", "Received",
                                            "Chargebacks", "Variance", "Status"], rows))
    elif kind == "chargeback":
        pols = DB.load_policies(uid())
        totals, rows_ = L.portfolio(pols, asof)
        rows = [[x.id, x.lead.code if x.lead else "", x.carrier.name if x.carrier else "", POLICY_STATUS_LABELS[x.status],
                 m(mm.unearned), m(mm.pending_chargeback), m(mm.exposure)] for x, mm in rows_ if mm.exposure > 0]
        secs.append(_sec("Exposure by policy", ["Policy", "Lead ID", "Carrier", "Status", "Unearned advance",
                                                "Pending chargeback", "Exposure"], rows))
        secs.append(_sec("Scenarios", ["Assumed chargeback rate", "Estimated chargebacks", "Reserve after"],
                         [[f"{r}%", m(F.scenario_exposure(totals['exposure'], r)),
                           m(D(s.reserve_balance) - F.scenario_exposure(totals['exposure'], r))] for r in F.SENSITIVITY_RATES],
                         "Scenarios are assumptions, not predictions."))
    elif kind == "persistency":
        pols = [x for x in DB.load_policies(uid()) if x.issue_date and within(x.issue_date, start, end)]
        meth = P.Method.from_settings(s)
        secs.append(_sec("Overall", ["Checkpoint", "Eligible", "Persisted", "Rate"],
                         [[f"{c['days']} days", c["n"], c["persisted"], p(c["rate"])] for c in P.curve(pols, asof, meth)],
                         meth.describe()))
        for label, fn in (("carrier", lambda x: x.carrier.name if x.carrier else None),
                          ("lead source", lambda x: x.lead.source.name if x.lead and x.lead.source else None)):
            rows = [[g] + [p(c["rate"]) for c in cs] for g, cs in P.by_group(pols, fn, asof, meth).items()]
            secs.append(_sec(f"By {label}", [label.title()] + [f"{d}d" for d in P.CHECKPOINTS], rows))
    elif kind == "expense":
        exps = [e for e in Expense.query.filter_by(user_id=uid()).order_by(Expense.date).all() if within(e.date, start, end)]
        by = defaultdict(lambda: ZERO)
        for e in exps:
            by[(e.category.name if e.category else "Uncategorized") + (" (mirror, excluded)" if e.category and e.category.meta == "acq_mirror" else "")] += D(e.amount)
        secs.append(_sec("By category", ["Category", "Amount"], [[k_, m(v)] for k_, v in sorted(by.items(), key=lambda kv: -kv[1])]))
        secs.append(_sec("Register", ["Date", "Category", "Payee", "Description", "Type", "Amount"],
                         [[e.date, e.category.name if e.category else "", e.payee or "", e.description or "",
                           "direct" if e.is_direct else "operating", m(e.amount)] for e in exps],
                         "For business tracking; not accounting or tax advice."))
    elif kind == "goal":
        g = DB.goal_for(uid(), asof.replace(day=1))
        first, last = FC.month_bounds(asof)
        pols = DB.load_policies(uid())
        rows = []
        for label, val, goal in (
                ("Submitted AP", sum((D(x.annual_premium) for x in pols if x.app_date and first <= x.app_date <= asof), ZERO), g.submitted_ap if g else None),
                ("Issued AP", sum((D(x.annual_premium) for x in pols if FN.issued_policy(x) and first <= x.issue_date <= asof), ZERO), g.issued_ap if g else None),
                ("Paid AP", sum((D(x.annual_premium) for x in pols if FN.paid_policy(x) and first <= x.first_payment_date <= asof), ZERO), g.paid_ap if g else None)):
            pc = FC.pace(val, asof, s.working_days, s.holidays)
            rows.append([label, m(val), m(goal), p((val * 100 / goal) if goal else None), m(pc["projected"])])
        secs.append(_sec("Month-to-date vs goal", ["Measure", "Actual", "Goal", "% of goal", "Projected month-end"], rows,
                         "Projection = month-to-date ÷ working days elapsed × working days in month."))
    else:
        abort(404)
    return secs


@bp.route("/<kind>")
def view(kind):
    if kind not in RMAP:
        abort(404)
    preset, start, end, _ = period_from_request(RMAP[kind][3])
    secs = build(kind, start, end)
    if request.args.get("format") == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([RMAP[kind][1], f"{start or 'all'} to {end or local_today()}"])
        for sct in secs:
            w.writerow([])
            w.writerow([sct["title"]])
            w.writerow([csvio.safe_cell(c) for c in sct["cols"]])
            for r in sct["rows"]:
                w.writerow([csvio.safe_cell(c) for c in r])
        audit.log("export", "report", None, {"kind": kind})
        db.session.commit()
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={kind}-report-{local_today()}.csv"})
    return render_template("reports/view.html", kind=kind, meta=RMAP[kind], secs=secs, preset=preset, presets=PRESETS,
                           start=start, end=end)
