from flask import Blueprint, redirect, request, url_for
from flask_login import current_user


def private_bp(name, url_prefix=None):
    """Blueprint whose every route requires a signed-in user."""
    bp = Blueprint(name, __name__, url_prefix=url_prefix)

    @bp.before_request
    def _require_login():
        if not current_user.is_authenticated:
            if request.path.startswith("/api/") or request.is_json:
                return {"error": "authentication required"}, 401
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))

    return bp


def register_blueprints(app):
    from . import (activity, analytics, api, auth, calendar, chargebacks, commissions, expenses, goals, leads,
                   overview, persistency, pipeline, policies, reports, settings)
    for mod in (auth, overview, leads, pipeline, policies, commissions, chargebacks, analytics, persistency,
                goals, activity, expenses, calendar, reports, settings, api):
        app.register_blueprint(mod.bp)

    from ..models import Lookup, LeadSource, Carrier, Product

    @app.context_processor
    def _nav():
        from .. import local_today
        if not current_user.is_authenticated:
            return {}
        from ..models import Task
        overdue = Task.query.filter(Task.user_id == current_user.id, Task.status == "open",
                                    Task.due_date < local_today()).count()
        today_n = Task.query.filter(Task.user_id == current_user.id, Task.status == "open",
                                    Task.due_date == local_today()).count()
        return {"nav_overdue": overdue, "nav_today": today_n, "today": local_today(),
                "user_settings": current_user.settings}
