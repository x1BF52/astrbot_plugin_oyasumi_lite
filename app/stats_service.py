from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .config import PluginSettings
from .duration_utils import format_clock_minutes, format_duration_human
from .repository import OyasumiRepository
from .tz_utils import DATE_FMT, DATETIME_FMT, TimeProvider


@dataclass
class SleepStatsSummary:
    user_id: str | None
    start_date: str
    end_date: str
    session_count: int
    total_sleep_minutes: int
    avg_sleep_minutes: float
    min_sleep_minutes: int | None
    max_sleep_minutes: int | None
    avg_sleep_clock: str
    avg_wake_clock: str
    late_sleep_count: int
    auto_fill_count: int
    orphan_morning_count: int
    open_session_count: int
    daily: list[dict[str, Any]]

    def to_text(self) -> str:
        target = self.user_id or "全体成员"
        lines = [
            f"统计对象：{target}",
            f"统计区间：{self.start_date} ~ {self.end_date}",
            f"有效闭合会话：{self.session_count} 次（其中自动补全 {self.auto_fill_count} 次）",
            f"累计睡眠时长：{format_duration_human(self.total_sleep_minutes)}（{self.total_sleep_minutes} 分钟）",
            f"平均单次睡眠：{format_duration_human(self.avg_sleep_minutes) if self.session_count else '-'}",
            f"最短 / 最长：{format_duration_human(self.min_sleep_minutes)} / {format_duration_human(self.max_sleep_minutes)}",
            f"平均入睡 / 醒来：{self.avg_sleep_clock} / {self.avg_wake_clock}",
            f"熬夜次数（00:00 后入睡）：{self.late_sleep_count} 次",
            f"孤立早安次数：{self.orphan_morning_count} 次 | 当前进行中会话：{self.open_session_count}",
        ]
        return "\n".join(lines)


class StatsService:
    def __init__(
        self,
        repository: OyasumiRepository,
        settings: PluginSettings,
        time_provider: TimeProvider,
    ):
        self.repository = repository
        self.settings = settings
        self.time_provider = time_provider

    def resolve_date_range(
        self, start_date: str = "", end_date: str = "", default_days: int = 7
    ) -> tuple[str, str]:
        today = self.time_provider.today()
        start_clean = (start_date or "").strip()
        end_clean = (end_date or "").strip()

        if not start_clean and not end_clean:
            start = today - timedelta(days=max(1, default_days) - 1)
            return start.strftime(DATE_FMT), today.strftime(DATE_FMT)
        if start_clean and not end_clean:
            return start_clean, today.strftime(DATE_FMT)
        if not start_clean and end_clean:
            try:
                end_obj = datetime.strptime(end_clean, DATE_FMT).date()
                start = end_obj - timedelta(days=max(1, default_days) - 1)
                return start.strftime(DATE_FMT), end_clean
            except ValueError:
                return start_clean, end_clean
        return start_clean, end_clean

    async def build_summary(
        self,
        *,
        user_id: str | None,
        start_date: str,
        end_date: str,
    ) -> SleepStatsSummary:
        rows = await self.repository.query_closed_sessions_for_stats(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
            day_boundary_hour=self.settings.day_boundary_hour,
            include_auto_fill=self.settings.include_auto_fill_in_stats,
        )
        orphan_count = await self.repository.count_orphan_morning_events(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
            day_boundary_hour=self.settings.day_boundary_hour,
        )
        open_count = await self.repository.get_open_session_count(user_id=user_id)

        durations: list[int] = []
        sleep_clock_mins: list[int] = []
        wake_clock_mins: list[int] = []
        late_sleep_count = 0
        auto_fill_count = 0
        daily_map: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total_minutes": 0, "session_count": 0}
        )

        boundary_hour = self.settings.day_boundary_hour
        for row in rows:
            dur = int(row.get("duration_minutes") or 0)
            if dur <= 0:
                continue
            durations.append(dur)
            if row.get("is_auto_filled"):
                auto_fill_count += 1

            stat_date = str(row["stat_date"])
            daily_map[stat_date]["total_minutes"] += dur
            daily_map[stat_date]["session_count"] += 1

            sleep_dt = datetime.strptime(str(row["sleep_time"]), DATETIME_FMT)
            wake_dt = datetime.strptime(str(row["wake_time"]), DATETIME_FMT)

            # Shift hours before day_boundary_hour by +24h so 23:30 and 00:30 average to 00:00
            sleep_hour = sleep_dt.hour + (24 if sleep_dt.hour < boundary_hour else 0)
            sleep_clock_mins.append(sleep_hour * 60 + sleep_dt.minute)
            if sleep_dt.hour < boundary_hour:
                late_sleep_count += 1

            wake_hour = wake_dt.hour + (24 if wake_dt.hour < boundary_hour else 0)
            wake_clock_mins.append(wake_hour * 60 + wake_dt.minute)

        session_count = len(durations)
        total_minutes = sum(durations)
        avg_minutes = (total_minutes / session_count) if session_count else 0.0
        avg_sleep_clock = (
            format_clock_minutes(sum(sleep_clock_mins) / len(sleep_clock_mins))
            if sleep_clock_mins
            else "-"
        )
        avg_wake_clock = (
            format_clock_minutes(sum(wake_clock_mins) / len(wake_clock_mins))
            if wake_clock_mins
            else "-"
        )

        daily_list = [
            {
                "stat_date": day,
                "total_minutes": info["total_minutes"],
                "session_count": info["session_count"],
            }
            for day, info in sorted(daily_map.items())
        ]

        return SleepStatsSummary(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
            session_count=session_count,
            total_sleep_minutes=total_minutes,
            avg_sleep_minutes=avg_minutes,
            min_sleep_minutes=min(durations) if durations else None,
            max_sleep_minutes=max(durations) if durations else None,
            avg_sleep_clock=avg_sleep_clock,
            avg_wake_clock=avg_wake_clock,
            late_sleep_count=late_sleep_count,
            auto_fill_count=auto_fill_count,
            orphan_morning_count=orphan_count,
            open_session_count=open_count,
            daily=daily_list,
        )

    async def build_dashboard(
        self,
        *,
        user_id: str,
        recent_days: int = 7,
    ) -> SleepStatsSummary:
        start_date, end_date = self.resolve_date_range(default_days=recent_days)
        return await self.build_summary(
            user_id=user_id,
            start_date=start_date,
            end_date=end_date,
        )


def validate_date_text(value: str) -> bool:
    try:
        datetime.strptime(value, DATE_FMT)
        return True
    except ValueError:
        return False


def is_date_range_order_valid(start_date: str, end_date: str) -> bool:
    try:
        start = datetime.strptime(start_date, DATE_FMT).date()
        end = datetime.strptime(end_date, DATE_FMT).date()
        return start <= end
    except ValueError:
        return False
