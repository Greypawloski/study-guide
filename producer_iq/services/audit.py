"""Audit trail. Details never include contact information (names, phones, emails, addresses)."""
import json

from flask_login import current_user

from ..extensions import db
from ..models import AuditLog

SENSITIVE = {"first_name", "last_name", "phone", "phone_norm", "email", "email_norm", "city", "zip",
             "notes", "password", "password_hash", "custom_json", "previous_coverage"}


def clean(details):
    if not details:
        return {}
    out = {}
    for k, v in details.items():
        if k in SENSITIVE:
            out[k] = "[changed]"
        else:
            out[k] = v if isinstance(v, (int, float, bool, type(None))) else str(v)[:120]
    return out


def log(action, entity, entity_id=None, details=None, user_id=None):
    uid = user_id
    if uid is None:
        try:
            uid = current_user.id if current_user and current_user.is_authenticated else None
        except Exception:  # outside request context
            uid = None
    db.session.add(AuditLog(user_id=uid, action=action, entity=entity, entity_id=entity_id,
                            details=json.dumps(clean(details))))


def diff(obj, fields, before):
    """Fields that changed vs. a ``before`` dict snapshot."""
    out = {}
    for f in fields:
        old, new = before.get(f), getattr(obj, f, None)
        if old != new:
            out[f] = {"from": None if f in SENSITIVE else str(old), "to": None if f in SENSITIVE else str(new)} \
                if f not in SENSITIVE else "[changed]"
    return out


def snapshot(obj, fields):
    return {f: getattr(obj, f, None) for f in fields}
