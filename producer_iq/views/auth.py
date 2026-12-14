import hashlib
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db, login_manager
from ..forms import LoginForm, PasswordForm
from ..models import LoginAttempt, User, utcnow
from ..services import audit

bp = Blueprint("auth", __name__)


@login_manager.user_loader
def load_user(token):
    try:
        uid, ver = token.split(":")
        u = db.session.get(User, int(uid))
    except (ValueError, AttributeError):
        return None
    if u and str(u.session_version) == ver and u.is_active:
        return u
    return None


def _key(email):
    ip = request.headers.get("X-Real-IP") or request.remote_addr or ""
    return hashlib.sha256(f"{email.lower()}|{ip}".encode()).hexdigest()


def _locked(email):
    window = utcnow() - timedelta(minutes=current_app.config["LOGIN_WINDOW_MINUTES"])
    fails = LoginAttempt.query.filter(LoginAttempt.key == _key(email), LoginAttempt.at >= window,
                                      LoginAttempt.success.is_(False)).count()
    return fails >= current_app.config["LOGIN_MAX_FAILS"]


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("overview.index"))
    form = LoginForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if _locked(email):
            flash(f"Too many failed attempts. Try again in {current_app.config['LOGIN_WINDOW_MINUTES']} minutes.", "danger")
            return render_template("auth/login.html", form=form), 429
        user = User.query.filter_by(email=email).first()
        ok = user is not None and user.is_active and user.check_password(form.password.data)
        db.session.add(LoginAttempt(key=_key(email), success=ok))
        # prune old attempts
        LoginAttempt.query.filter(LoginAttempt.at < utcnow() - timedelta(days=7)).delete()
        if ok:
            user.last_login_at = utcnow()
            audit.log("login", "user", user.id, user_id=user.id)
            db.session.commit()
            login_user(user, remember=form.remember.data)
            nxt = request.args.get("next", "")
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("overview.index")
            return redirect(nxt)
        db.session.commit()
        flash("Email or password is incorrect.", "danger")
    return render_template("auth/login.html", form=form)


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You're signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def password():
    form = PasswordForm()
    if form.validate_on_submit():
        if not current_user.check_password(form.current.data):
            form.current.errors.append("Current password is incorrect.")
        else:
            current_user.set_password(form.new.data)
            current_user.session_version += 1
            audit.log("password_change", "user", current_user.id)
            db.session.commit()
            login_user(current_user._get_current_object())
            flash("Password changed. Other devices were signed out.", "success")
            return redirect(url_for("settings.index"))
    return render_template("auth/password.html", form=form)
