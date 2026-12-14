import calendar as cal
from datetime import date, datetime, timedelta, timezone

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import local_today, user_tz
from ..extensions import db
from ..forms import TaskForm
from ..models import Appointment, Lead, Task, utcnow
from ..services import audit
from ..services import tasks as T
from . import private_bp
from .common import owned, uid

bp = private_bp("calendar", url_prefix="/calendar")


@bp.route("/")
def index():
    today = local_today()
    T.sync_all(uid(), current_user.settings.task_rules, today)
    db.session.commit()
    pr = request.args.get("priority")
    base = Task.query.filter(Task.user_id == uid(), Task.status == "open")
    if pr and pr.isdigit():
        base = base.filter(Task.priority == int(pr))
    overdue = base.filter(Task.due_date < today).order_by(Task.due_date, Task.priority).all()
    due_today = base.filter(Task.due_date == today).order_by(Task.priority, Task.due_time).all()
    upcoming = base.filter(Task.due_date > today, Task.due_date <= today + timedelta(days=14)).order_by(Task.due_date, Task.priority).all()
    done = (Task.query.filter(Task.user_id == uid(), Task.status.in_(("done", "skipped")))
            .order_by(Task.completed_at.desc().nullslast()).limit(40).all())
    # month grid
    try:
        y, m = map(int, request.args.get("month", today.strftime("%Y-%m")).split("-"))
        first = date(y, m, 1)
    except ValueError:
        first = today.replace(day=1)
    weeks = cal.Calendar(firstweekday=6).monthdatescalendar(first.year, first.month)
    grid_start, grid_end = weeks[0][0], weeks[-1][-1]
    tasks = Task.query.filter(Task.user_id == uid(), Task.due_date >= grid_start, Task.due_date <= grid_end).all()
    tz = user_tz()
    lo = datetime.combine(grid_start, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    hi = datetime.combine(grid_end + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    appts = Appointment.query.filter(Appointment.user_id == uid(), Appointment.scheduled_at >= lo,
                                     Appointment.scheduled_at < hi, Appointment.status != "cancelled").all()
    events = {}
    for t in tasks:
        events.setdefault(t.due_date, []).append(("task", t))
    for a in appts:
        d = a.scheduled_at.replace(tzinfo=timezone.utc).astimezone(tz).date()
        events.setdefault(d, []).append(("appt", a))
    prev_m = (first - timedelta(days=1)).strftime("%Y-%m")
    next_m = (first + timedelta(days=32)).replace(day=1).strftime("%Y-%m")
    return render_template("calendar/index.html", overdue=overdue, due_today=due_today, upcoming=upcoming, done=done,
                           weeks=weeks, first=first, events=events, prev_m=prev_m, next_m=next_m)


@bp.route("/tasks/new", methods=["GET", "POST"])
@bp.route("/tasks/<int:task_id>/edit", methods=["GET", "POST"])
def task_new(task_id=None):
    t = owned(Task, task_id) if task_id else None
    form = TaskForm(obj=t)
    leads = Lead.query.filter_by(user_id=uid()).order_by(Lead.last_name, Lead.first_name).limit(2000).all()
    form.lead_id.choices = [("", "— none —")] + [(l.id, f"{l.name} ({l.code})") for l in leads]
    if request.method == "GET" and not t:
        form.due_date.data = local_today()
        if request.args.get("lead_id", "").isdigit():
            form.lead_id.data = int(request.args["lead_id"])
    if form.validate_on_submit():
        if form.lead_id.data:
            owned(Lead, form.lead_id.data)
        t = t or Task(user_id=uid(), kind="manual")
        form.populate_obj(t)
        db.session.add(t)
        db.session.flush()
        audit.log("save", "task", t.id)
        db.session.commit()
        flash("Task saved.", "success")
        return redirect(url_for("leads.detail", lead_id=t.lead_id) if t.lead_id and not task_id else url_for("calendar.index"))
    return render_template("leads/simple_form.html", form=form, title="Edit task" if t else "New task",
                           back=url_for("calendar.index"), subnav=None)


def _next():
    nxt = request.form.get("next") or url_for("calendar.index")
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("calendar.index")


@bp.post("/tasks/<int:task_id>/complete")
def complete(task_id):
    t = owned(Task, task_id)
    t.status = "done"
    t.completed_at = utcnow()
    audit.log("complete", "task", t.id)
    db.session.commit()
    flash("Task completed.", "success")
    return redirect(_next())


@bp.post("/tasks/<int:task_id>/skip")
def skip(task_id):
    t = owned(Task, task_id)
    t.status = "skipped"
    t.completed_at = utcnow()
    db.session.commit()
    flash("Task skipped.", "success")
    return redirect(_next())


@bp.post("/tasks/<int:task_id>/reopen")
def reopen(task_id):
    t = owned(Task, task_id)
    t.status = "open"
    t.completed_at = None
    db.session.commit()
    return redirect(_next())


@bp.post("/tasks/<int:task_id>/snooze")
def snooze(task_id):
    t = owned(Task, task_id)
    days = int(request.form.get("days", 1)) if str(request.form.get("days", "1")).isdigit() else 1
    t.due_date = max(t.due_date, local_today()) + timedelta(days=min(days, 60))
    db.session.commit()
    flash(f"Moved to {t.due_date:%b %d}.", "success")
    return redirect(_next())


@bp.post("/tasks/<int:task_id>/delete")
def delete(task_id):
    t = owned(Task, task_id)
    db.session.delete(t)
    db.session.commit()
    flash("Task deleted.", "success")
    return redirect(_next())
