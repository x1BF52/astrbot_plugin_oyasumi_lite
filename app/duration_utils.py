from __future__ import annotations


def format_duration_human(minutes: int | float | None) -> str:
    if minutes is None:
        return "-"
    total = int(round(minutes))
    if total < 0:
        return "0 分钟"
    hours, mins = divmod(total, 60)
    if hours == 0:
        return f"{mins} 分钟"
    if mins == 0:
        return f"{hours} 小时"
    return f"{hours} 小时 {mins} 分钟"


def format_clock_minutes(avg_minutes_from_midnight: float | None) -> str:
    """Format circular mean minutes (may be >= 1440 for post-midnight) as HH:MM."""
    if avg_minutes_from_midnight is None:
        return "-"
    total = int(round(avg_minutes_from_midnight)) % (24 * 60)
    hours, mins = divmod(total, 60)
    return f"{hours:02d}:{mins:02d}"
