from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DATETIME_FMT = "%Y-%m-%d %H:%M:%S"
DATE_FMT = "%Y-%m-%d"
DEFAULT_FALLBACK_TZ = "Asia/Shanghai"

_OFFSET_RE = re.compile(
    r"^(?:(?:UTC|GMT)\s*)?([+-])\s*(\d{1,2})(?::?(\d{2}))?$",
    re.IGNORECASE,
)


def parse_timezone(tz_name: str | None) -> tuple[tzinfo, str]:
    """Parse an IANA timezone name or UTC/GMT offset string into (tzinfo, label)."""
    raw = (tz_name or "").strip()
    if not raw or raw.lower() == "auto":
        return _resolve_fallback_tz()

    upper = raw.upper()
    if upper in {"UTC", "GMT", "Z"}:
        return timezone.utc, "UTC"

    match = _OFFSET_RE.match(raw)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        if hours <= 14 and minutes < 60:
            offset = timedelta(hours=hours, minutes=minutes) * sign
            label = f"UTC{match.group(1)}{hours:02d}:{minutes:02d}"
            return timezone(offset, name=label), label

    try:
        zi = ZoneInfo(raw)
        return zi, raw
    except ZoneInfoNotFoundError:
        # Common China fallback when tzdata is somehow unavailable
        if raw in {"Asia/Shanghai", "Asia/Chongqing", "Asia/Harbin", "PRC", "CTT"}:
            return timezone(timedelta(hours=8), name="UTC+08:00"), "Asia/Shanghai (UTC+08:00)"
        return _resolve_fallback_tz()


def _resolve_fallback_tz() -> tuple[tzinfo, str]:
    env_tz = (os.environ.get("TZ") or "").strip()
    if env_tz and env_tz.lower() != "auto":
        try:
            return ZoneInfo(env_tz), env_tz
        except ZoneInfoNotFoundError:
            pass
    try:
        return ZoneInfo(DEFAULT_FALLBACK_TZ), DEFAULT_FALLBACK_TZ
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8), name="UTC+08:00"), "UTC+08:00"


class TimeProvider:
    """Unified timezone-aware clock that follows plugin config or AstrBot global config."""

    def __init__(self, configured_tz: str = "auto", context: Any = None):
        self._configured_tz = (configured_tz or "auto").strip()
        self._context = context
        self._tzinfo, self._tz_label = self._resolve()

    def _get_astrbot_timezone(self) -> str | None:
        if self._context is None:
            return None
        try:
            conf = self._context.get_config()
            if hasattr(conf, "get"):
                tz_val = conf.get("timezone")
                if isinstance(tz_val, str) and tz_val.strip():
                    return tz_val.strip()
        except Exception:
            pass
        return None

    def _resolve(self) -> tuple[tzinfo, str]:
        if self._configured_tz and self._configured_tz.lower() != "auto":
            return parse_timezone(self._configured_tz)

        astrbot_tz = self._get_astrbot_timezone()
        if astrbot_tz:
            return parse_timezone(astrbot_tz)

        return _resolve_fallback_tz()

    @property
    def tzinfo(self) -> tzinfo:
        return self._tzinfo

    @property
    def tz_name(self) -> str:
        return self._tz_label

    def now(self) -> datetime:
        """Return current time in the resolved timezone (as naive local wall-clock datetime)."""
        return datetime.now(timezone.utc).astimezone(self._tzinfo).replace(tzinfo=None)

    def now_str(self) -> str:
        return self.now().strftime(DATETIME_FMT)

    def today(self) -> date:
        return self.now().date()

    def today_str(self) -> str:
        return self.today().strftime(DATE_FMT)


def format_dt(dt: datetime) -> str:
    return dt.strftime(DATETIME_FMT)


def format_dt_short(dt_str: str | None) -> str:
    """Format 'YYYY-MM-DD HH:MM:SS' as 'MM-DD HH:MM' for concise replies."""
    if not dt_str:
        return "-"
    text = str(dt_str).strip()
    if len(text) >= 16:
        return text[5:16]
    return text
