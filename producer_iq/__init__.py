"""ProducerIQ — CRM and performance intelligence for an independent life insurance producer."""
import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, g, render_template, request
from flask_login import current_user

from .config import BASE_DIR, Config, INSTANCE_DIR
from .extensions import csrf, db, login_manager, migrate

load_dotenv(BASE_DIR / ".env")


def create_app(config_object=None):
    app = Flask(__name__, instance_path=str(INSTANCE_DIR))
    app.config.from_object(config_object or Config())
    INSTANCE_DIR.mkdir(exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.session_protection = "strong"

    from . import models  # noqa: F401  (register models)

    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        @event.listens_for(Engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _rec):
            if type(dbapi_conn).__module__.startswith("sqlite3"):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()

    from .views import register_blueprints
    register_blueprints(app)

    from . import filters
    filters.register(app)

    from .cli import register_cli
    register_cli(app)

    @app.before_request
    def _session_lifetime():
        from flask import session
        session.permanent = True

    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'",
        )
        if request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if current_user.is_authenticated:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(404)
    def _404(e):
        return render_template("errors/error.html", code=404, title="Not found",
                               message="That page or record doesn't exist."), 404

    @app.errorhandler(403)
    def _403(e):
        return render_template("errors/error.html", code=403, title="Not allowed",
                               message="You don't have access to that."), 403

    @app.errorhandler(413)
    def _413(e):
        return render_template("errors/error.html", code=413, title="File too large",
                               message="Uploads are limited to 25 MB."), 413

    @app.errorhandler(500)
    def _500(e):
        db.session.rollback()
        return render_template("errors/error.html", code=500, title="Something went wrong",
                               message="The error was logged. Your data was not changed."), 500

    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def _csrf(e):
        return render_template("errors/error.html", code=400, title="Form expired",
                               message="Your session expired or the form was stale. Go back, refresh and try again."), 400

    return app


def user_tz():
    if current_user.is_authenticated and current_user.settings:
        try:
            return ZoneInfo(current_user.settings.timezone)
        except Exception:
            pass
    return ZoneInfo("America/Phoenix")


def local_today():
    return datetime.now(timezone.utc).astimezone(user_tz()).date()


def local_now():
    return datetime.now(timezone.utc).astimezone(user_tz())


def to_utc_naive(local_dt: datetime):
    """Interpret a naive local datetime in the user's timezone and convert to naive UTC."""
    return local_dt.replace(tzinfo=user_tz()).astimezone(timezone.utc).replace(tzinfo=None)
