import json
import os
import re
import tempfile
from zoneinfo import available_timezones

from flask import current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user

from .. import local_today
from ..extensions import db
from ..forms import RestoreForm
from ..models import LOOKUP_KINDS, CHANNELS, AuditLog, LeadSource, LeadVendor, Lookup
from ..money import D
from ..services import audit, backup, demo, ops
from ..services.tasks import DEFAULT_RULES
from . import private_bp
from .common import owned, uid

bp = private_bp("settings", url_prefix="/settings")
US_TZS = ["America/Phoenix", "America/Los_Angeles", "America/Denver", "America/Chicago", "America/New_York",
          "America/Anchorage", "Pacific/Honolulu"]


@bp.route("/", methods=["GET", "POST"])
def index():
    s = current_user.settings
    if request.method == "POST":
        form = request.form.get("form")
        handler = HANDLERS.get(form)
        if not handler:
            flash("Unknown settings form.", "danger")
        else:
            msg = handler(s, request.form)
            if msg:
                db.session.commit()
                flash(msg, "success")
        return redirect(url_for("settings.index") + "#" + (form or ""))
    lookups = {k: ops.lookups(uid(), k, active_only=False) for k in LOOKUP_KINDS}
    sources = LeadSource.query.filter_by(user_id=uid()).order_by(LeadSource.name).all()
    vendors = LeadVendor.query.filter_by(user_id=uid()).order_by(LeadVendor.name).all()
    logs = AuditLog.query.filter_by(user_id=uid()).order_by(AuditLog.at.desc()).limit(150).all()
    demo_count = demo.count(uid())
    is_sqlite = current_app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite")
    return render_template("settings/index.html", s=s, lookups=lookups, kinds=LOOKUP_KINDS, sources=sources,
                           vendors=vendors, channels=CHANNELS, logs=logs, rules=s.task_rules, default_rules=DEFAULT_RULES,
                           tzs=US_TZS + sorted(t for t in available_timezones() if t not in US_TZS and "/" in t),
                           demo_count=demo_count, restore_form=RestoreForm(), is_sqlite=is_sqlite)


def _profile(s, f):
    name = (f.get("name") or "").strip()[:120]
    if name:
        current_user.name = name
    tz = f.get("timezone")
    if tz in available_timezones():
        s.timezone = tz
    if f.get("theme") in ("light", "dark"):
        s.theme = f["theme"]
    try:
        s.min_sample = max(5, min(500, int(f.get("min_sample") or 30)))
    except ValueError:
        pass
    audit.log("update", "settings", None, {"section": "profile"})
    return "Preferences saved."


def _source(s, f):
    name = (f.get("name") or "").strip()[:80]
    if not name:
        flash("Enter a name.", "danger")
        return None
    sid = f.get("id")
    src = owned(LeadSource, int(sid)) if sid and sid.isdigit() else LeadSource(user_id=uid())
    clash = LeadSource.query.filter(LeadSource.user_id == uid(), LeadSource.name == name, LeadSource.id != (src.id or 0)).first()
    if clash:
        flash("A source with that name exists.", "danger")
        return None
    src.name = name
    src.channel = f.get("channel") if f.get("channel") in dict(CHANNELS) else "other"
    try:
        src.default_cost = D(f.get("default_cost") or 0)
    except ValueError:
        src.default_cost = 0
    src.active = f.get("active", "1") == "1"
    db.session.add(src)
    return "Lead source saved."


def _vendor(s, f):
    name = (f.get("name") or "").strip()[:80]
    if not name:
        return None
    vid = f.get("id")
    v = owned(LeadVendor, int(vid)) if vid and vid.isdigit() else LeadVendor(user_id=uid())
    if LeadVendor.query.filter(LeadVendor.user_id == uid(), LeadVendor.name == name, LeadVendor.id != (v.id or 0)).first():
        flash("A vendor with that name exists.", "danger")
        return None
    v.name = name
    v.active = f.get("active", "1") == "1"
    db.session.add(v)
    return "Vendor saved."


def _lookup(s, f):
    kind = f.get("kind")
    if kind not in LOOKUP_KINDS:
        return None
    lid = f.get("id")
    name = (f.get("name") or "").strip()[:80]
    if lid and lid.isdigit():
        lk = owned(Lookup, int(lid))
        if f.get("toggle"):
            lk.active = not lk.active
            return f"“{lk.name}” {'enabled' if lk.active else 'hidden'}."
        if name:
            lk.name = name
        return "Renamed."
    if not name:
        return None
    if ops.lookup_by_name(uid(), kind, name):
        flash("That option already exists.", "warning")
        return None
    db.session.add(Lookup(user_id=uid(), kind=kind, name=name, sort=99))
    return "Option added."


def _risk(s, f):
    try:
        data = {"recent_days": int(f.get("recent_days", 90)), "unpaid_days": int(f.get("unpaid_days", 15)),
                "large_unearned": str(D(f.get("large_unearned", 500)))}
        if not (0 < data["recent_days"] <= 730 and 0 <= data["unpaid_days"] <= 120):
            raise ValueError
    except (ValueError, ArithmeticError):
        flash("Enter valid risk thresholds.", "danger")
        return None
    s.risk_json = json.dumps(data)
    return "Risk thresholds saved."


def _tasks(s, f):
    data = {}
    for key in DEFAULT_RULES:
        try:
            data[key] = {"enabled": f.get(f"{key}_enabled") == "1", "days": int(f.get(f"{key}_days", DEFAULT_RULES[key]["days"])),
                         "priority": int(f.get(f"{key}_priority", DEFAULT_RULES[key]["priority"]))}
        except ValueError:
            continue
    s.task_rules_json = json.dumps(data)
    return "Follow-up rules saved. They apply to new events from now on."


def _custom_fields(s, f):
    fields = []
    for line in (f.get("fields") or "").splitlines():
        label = line.strip()[:40]
        if label:
            key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:30]
            if key and key not in {x["key"] for x in fields}:
                fields.append({"key": key, "label": label})
    s.custom_fields_json = json.dumps(fields[:15])
    return "Custom fields saved."


def _demo_load(s, f):
    if demo.count(uid()):
        flash("Demo data is already loaded. Remove it first to regenerate.", "warning")
        return None
    stats = demo.generate(uid())
    audit.log("demo_load", "settings", None, stats)
    return f"Demo data loaded: {stats.get('leads', 0)} leads, {stats.get('policies', 0)} policies."


def _demo_clear(s, f):
    n = demo.clear(uid())
    audit.log("demo_clear", "settings", None, {"removed": n})
    return f"Removed {n} demonstration records. Your account and settings were kept."


HANDLERS = {"profile": _profile, "source": _source, "vendor": _vendor, "lookup": _lookup, "risk": _risk,
            "tasks": _tasks, "custom": _custom_fields, "demo_load": _demo_load, "demo_clear": _demo_clear}


@bp.route("/backup.db")
def download_backup():
    try:
        path = backup.backup_to_file(tempfile.mkdtemp())
    except RuntimeError as e:
        flash(str(e), "danger")
        return redirect(url_for("settings.index") + "#backup")
    audit.log("backup_download", "settings", None)
    db.session.commit()
    return send_file(path, as_attachment=True, download_name=f"produceriq-backup-{local_today()}.db",
                     mimetype="application/octet-stream")


@bp.post("/restore")
def restore():
    form = RestoreForm()
    if not form.validate_on_submit():
        for errs in form.errors.values():
            for e in errs:
                flash(e, "danger")
        return redirect(url_for("settings.index") + "#backup")
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    form.file.data.save(tmp)
    try:
        safety = backup.restore_from(tmp)
    except (ValueError, RuntimeError) as e:
        flash(f"Restore refused: {e}", "danger")
        return redirect(url_for("settings.index") + "#backup")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    flash(f"Backup restored. Your previous database was saved as {safety.name} in the backups folder. Sign in again if prompted.", "success")
    return redirect(url_for("overview.index"))
