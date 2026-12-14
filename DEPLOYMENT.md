# Deploying ProducerIQ on PythonAnywhere

These steps use the existing account **greypawloski2**, whose web app is at
`https://greypawloski2.pythonanywhere.com` and whose code lives in `~/mysite`. ProducerIQ replaces
the old study-guide site. That site is kept in git history under the tag `study-guide-final`.

## What the free (Beginner) tier allows

According to PythonAnywhere's help pages (checked December 2026), a free account includes:

- 1 web app with 1 web worker at `yourname.pythonanywhere.com`, with HTTPS.
- 512 MiB of disk and 2 consoles.
- 100 CPU-seconds per day for consoles and tasks. Web apps don't count against this.
- Outbound internet restricted to an allowlist. `pip` works, and ProducerIQ needs nothing else.
- Web apps on newer free accounts expire after **1 month** unless you log in and click
  **"Run until 1 month from today"** on the Web tab. PythonAnywhere emails a reminder first.
- Accounts created after mid-January 2026 have no scheduled tasks and no MySQL. Older free accounts
  keep 1 daily scheduled task and MySQL.

ProducerIQ needs none of the paid features. It uses SQLite, has no background workers and needs no
scheduled tasks: follow-up tasks are generated when you use the app, and backups are manual. A
paid plan is only needed for a custom domain, more CPU or disk, or MySQL/PostgreSQL.

---

## 1. Open a Bash console

PythonAnywhere → **Consoles** → **Bash**.

## 2. Get the code

The site folder is already linked to GitHub:

```bash
cd ~/mysite
git fetch origin
git reset --hard origin/main     # replaces the old study-guide files with ProducerIQ
git log --oneline -1             # should show the ProducerIQ commit
```

On a brand-new account, clone it instead with
`git clone https://github.com/Greypawloski/study-guide.git ~/mysite`.

The old study guide's `data/` folder isn't tracked by git, so it stays behind. You can delete it
with `rm -rf ~/mysite/data`.

## 3. Create a virtual environment

```bash
mkvirtualenv --python=/usr/bin/python3.13 produceriq
# later sessions: workon produceriq
```

## 4. Install dependencies

```bash
cd ~/mysite
pip install -r requirements.txt
```

The dependencies are pure Python and small, and they don’t need a compiler.

## 5. Configure environment variables

```bash
cd ~/mysite
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"   # copy the output
nano .env        # paste it after SECRET_KEY=, save with Ctrl+O, Enter, Ctrl+X
chmod 600 .env
```

`.env` is git-ignored and must never be committed. Keep `SESSION_COOKIE_SECURE=1`.

## 6–7. Create the database and run migrations

```bash
cd ~/mysite && workon produceriq
flask --app flask_app db upgrade
```

This creates `~/mysite/instance/produceriq.db`. The `instance/` folder is git-ignored. Run the same
command after every update; it applies any new migrations safely and keeps your data.

## 8. Create the administrator account

```bash
flask --app flask_app create-user
```

Enter your email, your name and a password of at least 10 characters with letters and numbers.
There is no public sign-up page. To explore with sample data first, run
`flask --app flask_app seed-demo`. Remove it later from **Settings → Demo data**.

## 9. Configure the web app (Web tab)

On the **Web** tab:

- **Source code**: `/home/greypawloski2/mysite`
- **Working directory**: `/home/greypawloski2/mysite`
- **Virtualenv**: `/home/greypawloski2/.virtualenvs/produceriq`
- **Python version**: 3.13 (matching the virtualenv)
- **Force HTTPS**: **Enabled**. This matters because the session cookies are HTTPS-only.

## 10. WSGI file

Click the WSGI configuration file link (`/var/www/greypawloski2_pythonanywhere_com_wsgi.py`).
Replace its contents with `deploy/pythonanywhere_wsgi.py` from this repo:

```python
import sys
project_home = "/home/greypawloski2/mysite"
if project_home not in sys.path:
    sys.path.insert(0, project_home)
from flask_app import app as application
```

## 11. Static files

Under **Static files**, add:

| URL | Directory |
|---|---|
| `/static/` | `/home/greypawloski2/mysite/producer_iq/static` |

Delete any mapping left over from the old site.

## 12. Reload

Click the green **Reload** button.

## 13. Verify

1. Open `https://greypawloski2.pythonanywhere.com`. You should be sent to the sign-in page.
2. Sign in, then add a lead and log a call. Open **Activity Tracker → Dialer**, start a session and
   refresh the page: the timer keeps running.
3. Sign out and check that `/leads/` sends you back to sign-in.
4. If anything fails, check the **error log** link on the Web tab.

## 14. Backup and restore

- **Download**: Settings → Backup & restore → **Download full backup**. This is a consistent SQLite
  copy, even while the app is running.
- **Console**: `cd ~/mysite && workon produceriq && python scripts/backup_db.py` writes to
  `~/mysite/backups/`. Download the file from the Files tab and keep it somewhere private and
  encrypted.
- **Restore**: Settings → Backup & restore. Upload a `.db` backup and type `RESTORE`. The file is
  checked (SQLite header, integrity check, ProducerIQ tables) and a safety copy of the current
  database is saved to `backups/` first. Reload the web app afterwards.
- Older free accounts with a daily scheduled task can schedule
  `/home/greypawloski2/.virtualenvs/produceriq/bin/python /home/greypawloski2/mysite/scripts/backup_db.py`.
- Watch the 512 MB disk limit (`du -sh ~/mysite/backups`) and delete old backups.

## 15. Deploying future updates safely

```bash
cd ~/mysite && workon produceriq
python scripts/backup_db.py           # 1. back up first
git pull                              # 2. get the new code
pip install -r requirements.txt       # 3. only if requirements changed
flask --app flask_app db upgrade      # 4. apply migrations (keeps your data)
```

Then click **Reload** on the Web tab. If something breaks, run `git log --oneline` and
`git checkout <previous-commit>`, restore the backup from step 1, and reload.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Form expired" on every form | Force HTTPS is off, or you used `http://`. Turn on Force HTTPS. |
| Signed out after every deploy | `SECRET_KEY` is missing from `.env`. Set it once and keep it. |
| `ModuleNotFoundError` | The Web tab's virtualenv path is wrong, or you skipped `pip install` inside `workon produceriq`. |
| Unstyled pages | Static files mapping is missing or wrong (step 11). |
| `no such table` | Run `flask --app flask_app db upgrade`, then reload. |
| Site stopped | The free web app expired. Log in and extend it on the Web tab. |
