"""SQLite backup and restore. Uses the sqlite3 online-backup API so copies are consistent
even while the web app is running."""
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from flask import current_app

from ..config import BASE_DIR

REQUIRED_TABLES = {"users", "leads", "policies", "commission_transactions", "alembic_version"}


def db_path():
    uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if not uri.startswith("sqlite:///"):
        raise RuntimeError("Backup/restore from the app is only available for SQLite databases.")
    return Path(uri.replace("sqlite:///", "", 1))


def backup_to_file(dest_dir=None):
    dest_dir = Path(dest_dir or BASE_DIR / "backups")
    dest_dir.mkdir(exist_ok=True)
    os.chmod(dest_dir, 0o700)
    dest = dest_dir / f"produceriq-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(str(db_path()))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    os.chmod(dest, 0o600)
    return dest


def validate_backup(path):
    """Accept only a real SQLite file that contains ProducerIQ's tables."""
    with open(path, "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise ValueError("That file is not a SQLite database.")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("The backup failed its integrity check.")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = REQUIRED_TABLES - tables
        if missing:
            raise ValueError("Not a ProducerIQ backup (missing: " + ", ".join(sorted(missing)) + ").")
    finally:
        con.close()


def restore_from(upload_path):
    """Validate, keep a safety copy of the current database, then swap the backup in."""
    from ..extensions import db
    validate_backup(upload_path)
    safety = backup_to_file()
    db.session.remove()
    db.engine.dispose()
    target = db_path()
    src = sqlite3.connect(str(upload_path))
    dst = sqlite3.connect(str(target))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    return safety
