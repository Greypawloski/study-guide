"""Command-line tools (run in a PythonAnywhere Bash console from the project folder):

  flask --app flask_app create-user          create the administrator account (prompts)
  flask --app flask_app reset-password       change a password
  flask --app flask_app seed-demo            load the synthetic demonstration dataset
  flask --app flask_app clear-demo           remove demonstration data (keeps account and settings)
  flask --app flask_app backup               write a consistent copy of the database to backups/
"""
import getpass
import re

import click

from .extensions import db
from .models import User


def _password_ok(pw):
    return len(pw) >= 10 and re.search(r"[A-Za-z]", pw) and re.search(r"\d", pw)


def register_cli(app):
    @app.cli.command("create-user")
    @click.option("--email", prompt="Email")
    @click.option("--name", prompt="Your name")
    def create_user(email, name):
        from .services.ops import seed_defaults
        email = email.strip().lower()
        if User.query.filter_by(email=email).first():
            raise click.ClickException("A user with that email already exists.")
        pw = getpass.getpass("Password (10+ characters, letters and numbers): ")
        if not _password_ok(pw):
            raise click.ClickException("Password must be at least 10 characters and include letters and numbers.")
        if getpass.getpass("Repeat password: ") != pw:
            raise click.ClickException("Passwords did not match.")
        u = User(email=email, name=name.strip(), is_admin=User.query.count() == 0)
        u.set_password(pw)
        db.session.add(u)
        db.session.flush()
        seed_defaults(u.id)
        db.session.commit()
        click.echo(f"Created {email}. You can sign in now.")

    @app.cli.command("reset-password")
    @click.option("--email", prompt="Email")
    def reset_password(email):
        u = User.query.filter_by(email=email.strip().lower()).first()
        if not u:
            raise click.ClickException("No such user.")
        pw = getpass.getpass("New password: ")
        if not _password_ok(pw):
            raise click.ClickException("Password must be at least 10 characters and include letters and numbers.")
        u.set_password(pw)
        u.session_version += 1
        db.session.commit()
        click.echo("Password changed. Other sessions were signed out.")

    @app.cli.command("seed-demo")
    @click.option("--email", default=None, help="Account to load demo data into (default: first user)")
    def seed_demo(email):
        from .services import demo
        u = User.query.filter_by(email=email.lower()).first() if email else User.query.order_by(User.id).first()
        if not u:
            raise click.ClickException("Create a user first: flask --app flask_app create-user")
        stats = demo.generate(u.id)
        click.echo("Demo data loaded: " + ", ".join(f"{k}={v}" for k, v in stats.items()))

    @app.cli.command("clear-demo")
    @click.option("--email", default=None)
    def clear_demo(email):
        from .services import demo
        u = User.query.filter_by(email=email.lower()).first() if email else User.query.order_by(User.id).first()
        if not u:
            raise click.ClickException("No user.")
        n = demo.clear(u.id)
        click.echo(f"Removed {n} demonstration records.")

    @app.cli.command("backup")
    def backup():
        from .services.backup import backup_to_file
        path = backup_to_file()
        click.echo(f"Backup written to {path}")
