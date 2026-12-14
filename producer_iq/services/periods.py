"""Date-range presets and comparable prior periods."""
from datetime import date, timedelta

PRESETS = [("today", "Today"), ("yesterday", "Yesterday"), ("this_week", "This week"),
           ("last_week", "Last week"), ("this_month", "This month"), ("last_month", "Last month"),
           ("quarter", "This quarter"), ("year", "This year"), ("all", "All time"), ("custom", "Custom")]
PRESET_LABELS = dict(PRESETS)


def resolve(preset, today: date, start=None, end=None):
    """Return (start, end) inclusive. ``None`` bounds mean unbounded (all time)."""
    p = preset or "this_month"
    if p == "today":
        return today, today
    if p == "yesterday":
        y = today - timedelta(days=1)
        return y, y
    if p == "this_week":
        s = today - timedelta(days=today.weekday())
        return s, today
    if p == "last_week":
        s = today - timedelta(days=today.weekday() + 7)
        return s, s + timedelta(days=6)
    if p == "this_month":
        return today.replace(day=1), today
    if p == "last_month":
        e = today.replace(day=1) - timedelta(days=1)
        return e.replace(day=1), e
    if p == "quarter":
        m = 3 * ((today.month - 1) // 3) + 1
        return date(today.year, m, 1), today
    if p == "year":
        return date(today.year, 1, 1), today
    if p == "all":
        return None, None
    if p == "custom":
        if start and end and start > end:
            start, end = end, start
        return start, end
    raise ValueError(f"Unknown period: {preset}")


def prior(start, end):
    """Immediately preceding period of equal length (None for unbounded ranges)."""
    if start is None or end is None:
        return None, None
    length = (end - start).days + 1
    pe = start - timedelta(days=1)
    return pe - timedelta(days=length - 1), pe


def within(d, start, end):
    if d is None:
        return False
    if hasattr(d, "date") and callable(d.date):
        d = d.date()
    return (start is None or d >= start) and (end is None or d <= end)


def change(cur, prev):
    """Percentage change; None when there is no comparable prior value."""
    if cur is None or prev is None:
        return None
    try:
        if prev == 0:
            return None
        return (cur - prev) * 100 / abs(prev)
    except TypeError:
        return None
