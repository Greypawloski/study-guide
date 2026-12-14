"""Jinja filters and globals: money, percentages, local times, icons."""
from datetime import date, datetime, timezone
from decimal import Decimal

from flask import url_for
from markupsafe import Markup, escape

from .money import D


def money(v, cents=False, dash="—"):
    if v is None:
        return dash
    v = D(v)
    neg = v < 0
    s = f"{abs(v):,.2f}" if cents else f"{abs(v):,.0f}"
    return f"−${s}" if neg else f"${s}"


def money2(v):
    return money(v, cents=True)


def pct(v, places=1, dash="N/A"):
    if v is None:
        return dash
    if isinstance(v, dict):
        v = v.get("rate")
        if v is None:
            return dash
    return f"{float(v):.{places}f}%"


def num(v, places=0, dash="—"):
    if v is None:
        return dash
    return f"{float(v):,.{places}f}"


def localdt(dt, fmt="%b %d, %Y %I:%M %p"):
    if dt is None:
        return ""
    from . import user_tz
    if isinstance(dt, datetime):
        return dt.replace(tzinfo=timezone.utc).astimezone(user_tz()).strftime(fmt).replace(" 0", " ")
    return dt.strftime(fmt)


def fdate(d, fmt="%b %d, %Y"):
    if not d:
        return ""
    return d.strftime(fmt).replace(" 0", " ")


def icon(name, size=18, cls=""):
    href = url_for("static", filename="icons.svg") + f"#i-{escape(name)}"
    return Markup(f'<svg class="icon {escape(cls)}" width="{size}" height="{size}" aria-hidden="true">'
                  f'<use href="{href}"></use></svg>')


def delta(v):
    """Rendered percentage change badge (text + arrow, never colour alone)."""
    if v is None:
        return Markup('<span class="delta neutral" title="No comparable prior period">—</span>')
    v = float(v)
    cls = "up" if v > 0.05 else ("down" if v < -0.05 else "neutral")
    arrow = "▲" if v > 0.05 else ("▼" if v < -0.05 else "■")
    return Markup(f'<span class="delta {cls}"><span aria-hidden="true">{arrow}</span> {abs(v):.1f}%'
                  f'<span class="visually-hidden"> {"increase" if v > 0 else "decrease"} vs prior period</span></span>')


def register(app):
    app.jinja_env.filters.update(money=money, money2=money2, pct=pct, num=num, localdt=localdt, fdate=fdate,
                                 delta=delta)
    app.jinja_env.globals.update(icon=icon)
    app.jinja_env.add_extension("jinja2.ext.do")
