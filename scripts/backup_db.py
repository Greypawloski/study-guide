#!/usr/bin/env python3
"""Write a consistent copy of the ProducerIQ SQLite database to ./backups (or a folder you pass).

Usage (from the project folder, with the virtualenv active):
    python scripts/backup_db.py            # -> backups/produceriq-YYYYmmdd-HHMMSS.db
    python scripts/backup_db.py /path/dir  # -> /path/dir/produceriq-...db
Keep backups private: they contain client information.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from producer_iq import create_app  # noqa: E402
from producer_iq.services.backup import backup_to_file  # noqa: E402

if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        print(backup_to_file(sys.argv[1] if len(sys.argv) > 1 else None))
