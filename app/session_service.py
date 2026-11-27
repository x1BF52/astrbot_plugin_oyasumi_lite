from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .config import PluginSettings
from .repository import OyasumiRepository
from .trigger_matcher import EVENT_GOOD_MORNING, EVENT_GOOD_NIGHT
from .tz_utils import DATETIME_FMT, TimeProvider, format_dt


@dataclass
class EventProcessResult:
    event_id: int
    event_type: str
    action: str
    session_id: int | None
    sleep_time: str | None
    wake_time: str | None
    duration_minutes: int | None
    internal_note: str
    orphaned: bool = False
    auto_filled: bool = False
    open_session_count: int = 0
    abandoned_count: int = 0


class SessionService:
    def __init__(
        self,
        repository: OyasumiRepository,
        settings: PluginSettings,
        time_provider: TimeProvider,
    ):
        self.repository = repository
        self.settings = settings
        self.time_provider = time_provider

    async def process_event(
        self,
        *,
        user_id: str,
        event_type: str,
        event_time: datetime,
        raw_message: str,
        matched_pattern: str,
    ) -> EventProcessResult:
        if event_type == EVENT_GOOD_NIGHT:
            return await self._process_good_night(
                user_id=user_id,
                event_time=event_time,
                raw_message=raw_message,
                matched_pattern=matched_pattern,
            )
        return await self._process_good_morning(
            user_id=user_id,
            event_time=event_time,
            raw_message=raw_message,
            matched_pattern=matched_pattern,
        )

    async def _process_good_night(
        self,
        *,
        user_id: str,
        event_time: datetime,
        raw_message: str,
        matched_pattern: str,
    ) -> EventProcessResult:
        async with self.repository.transaction() as conn:
            abandoned_count = await self.repository.abandon_timeout_open_sessions(
                user_id,
                event_time - timedelta(hours=self.settings.max_open_session_hours),
                conn=conn,
            )
            open_session = await self.repository.get_latest_open_session(user_id, conn=conn)

            action = "night_open_created"
            event_status = "processed"
            internal_note = "晚安事件已记录。"
            session_id: int | None = None

            if open_session is None:
                session_id = await self.repository.create_open_session(
                    user_id=user_id,
                    sleep_time=event_time,
                    source="regex",
                    conn=conn,
                )
                sleep_time = format_dt(event_time)
            else:
                session_id = int(open_session["id"])
                policy = self.settings.duplicate_night_policy
                if policy == "ignore":
                    action = "night_duplicate_ignored"
                    event_status = "ignored"
                    internal_note = "检测到重复晚安，已忽略。"
                    sleep_time = str(open_session.get("sleep_time") or "")
                elif policy == "update_open":
                    await self.repository.update_open_session_sleep_time(
                        session_id,
                        event_time,
                        conn=conn,
                    )
                    action = "night_duplicate_updated_open"
                    internal_note = "检测到重复晚安，已更新入睡时间。"
                    sleep_time = format_dt(event_time)
                else:
                    session_id = await self.repository.create_open_session(
                        user_id=user_id,
                        sleep_time=event_time,
                        source="regex",
                        conn=conn,
                    )
                    action = "night_duplicate_created_new"
                    internal_note = "检测到重复晚安，已新建进行中会话。"
                    sleep_time = format_dt(event_time)

            event_id = await self.repository.insert_event(
                user_id=user_id,
                event_type=EVENT_GOOD_NIGHT,
                event_time=event_time,
                matched_pattern=matched_pattern,
                raw_message=raw_message,
                session_id=session_id,
                event_status=event_status,
                metadata={"action": action},
                conn=conn,
            )
            open_session_count = await self.repository.get_open_session_count(
                user_id=user_id, conn=conn
            )

        return EventProcessResult(
            event_id=event_id,
            event_type=EVENT_GOOD_NIGHT,
            action=action,
            session_id=session_id,
            sleep_time=sleep_time,
            wake_time=None,
            duration_minutes=None,
            internal_note=internal_note,
            open_session_count=open_session_count,
            abandoned_count=abandoned_count,
        )

    async def _process_good_morning(
        self,
        *,
        user_id: str,
        event_time: datetime,
        raw_message: str,
        matched_pattern: str,
    ) -> EventProcessResult:
        async with self.repository.transaction() as conn:
            abandoned_count = await self.repository.abandon_timeout_open_sessions(
                user_id,
                event_time - timedelta(hours=self.settings.max_open_session_hours),
                conn=conn,
            )
            open_session = await self.repository.get_latest_open_session(user_id, conn=conn)

            session_id: int | None = None
            sleep_time: str | None = None
            wake_time = format_dt(event_time)
            duration_minutes: int | None = None
            orphaned = False
            auto_filled = False
            event_status = "processed"

            if open_session is not None and open_session.get("sleep_time"):
                sleep_dt = datetime.strptime(str(open_session["sleep_time"]), DATETIME_FMT)
                if event_time <= sleep_dt:
                    action = "morning_invalid_order"
                    event_status = "ignored"
                    internal_note = "醒来时间早于入睡时间，未闭合会话。"
                    session_id = int(open_session["id"])
                    sleep_time = str(open_session["sleep_time"])
                else:
                    session_id = int(open_session["id"])
                    await self.repository.close_session(session_id, event_time, conn=conn)
                    sleep_time = str(open_session["sleep_time"])
                    duration_minutes = int(round((event_time - sleep_dt).total_seconds() / 60))
                    action = "morning_closed_open"
                    internal_note = "已闭合进行中的睡眠会话。"
            elif self.settings.orphan_morning_policy == "create_closed_session":
                default_hours = self.settings.auto_fill_default_hours
                inferred_sleep_dt = event_time - timedelta(hours=default_hours)
                session_id = await self.repository.create_closed_session(
                    user_id=user_id,
                    sleep_time=inferred_sleep_dt,
                    wake_time=event_time,
                    source="auto_fill",
                    is_auto_filled=True,
                    auto_fill_reason=f"orphan_morning_auto_fill_{default_hours}h",
                    conn=conn,
                )
                sleep_time = format_dt(inferred_sleep_dt)
                duration_minutes = default_hours * 60
                auto_filled = True
                action = "morning_orphan_auto_filled"
                internal_note = f"未找到进行中晚安记录，已按默认 {default_hours} 小时自动补全。"
            else:
                orphaned = True
                event_status = "orphaned"
                action = "morning_orphan_warn"
                internal_note = "未找到可闭合的晚安记录。"

            event_id = await self.repository.insert_event(
                user_id=user_id,
                event_type=EVENT_GOOD_MORNING,
                event_time=event_time,
                matched_pattern=matched_pattern,
                raw_message=raw_message,
                session_id=session_id,
                event_status=event_status,
                metadata={"action": action, "auto_filled": auto_filled},
                conn=conn,
            )
            open_session_count = await self.repository.get_open_session_count(
                user_id=user_id, conn=conn
            )

        return EventProcessResult(
            event_id=event_id,
            event_type=EVENT_GOOD_MORNING,
            action=action,
            session_id=session_id,
            sleep_time=sleep_time,
            wake_time=wake_time,
            duration_minutes=duration_minutes,
            internal_note=internal_note,
            orphaned=orphaned,
            auto_filled=auto_filled,
            open_session_count=open_session_count,
            abandoned_count=abandoned_count,
        )

    async def update_session_by_command(
        self,
        *,
        actor_user_id: str,
        is_admin: bool,
        session_id: int,
        sleep_time_str: str | None,
        wake_time_str: str | None,
    ) -> str:
        session = await self.repository.get_session_by_id(session_id)
        if session is None:
            return f"未找到会话 #{session_id}。"

        owner_id = str(session["user_id"])
        if owner_id != actor_user_id and not is_admin:
            return "无权修改他人的睡眠会话。"
        if owner_id == actor_user_id and not is_admin and not self.settings.allow_user_edit_self:
            return "当前配置不允许普通用户修改自己的会话。"

        if not sleep_time_str and not wake_time_str:
            return "请至少提供入睡时间或醒来时间，例如：/作息 修正 12 2026-03-01T23:30 2026-03-02T07:30"

        try:
            new_sleep = _parse_datetime_like(sleep_time_str) if sleep_time_str else None
            new_wake = _parse_datetime_like(wake_time_str) if wake_time_str else None
        except ValueError:
            return "时间格式错误，请使用 YYYY-MM-DDTHH:MM 或 YYYY-MM-DDTHH:MM:SS（可用 - 表示保持原值）。"

        old_sleep = _parse_datetime_like(session.get("sleep_time"))
        old_wake = _parse_datetime_like(session.get("wake_time"))

        final_sleep = new_sleep if sleep_time_str and sleep_time_str != "-" else old_sleep
        final_wake = new_wake if wake_time_str and wake_time_str != "-" else old_wake

        if final_sleep is None and final_wake is None:
            return "修正后的入睡时间与醒来时间不能同时为空。"
        if final_sleep and final_wake and final_wake <= final_sleep:
            return "修正失败：醒来时间必须晚于入睡时间。"

        final_status = "closed" if (final_sleep and final_wake) else "open"

        async with self.repository.transaction() as conn:
            await self.repository.update_session_times(
                session_id=session_id,
                sleep_time=final_sleep,
                wake_time=final_wake,
                status=final_status,
                conn=conn,
            )
            await self.repository.insert_event(
                user_id=owner_id,
                event_type="manual_edit",
                event_time=self.time_provider.now(),
                matched_pattern=None,
                raw_message=f"manual_edit by {actor_user_id}",
                session_id=session_id,
                event_status="processed",
                metadata={
                    "actor_user_id": actor_user_id,
                    "sleep_time": format_dt(final_sleep) if final_sleep else None,
                    "wake_time": format_dt(final_wake) if final_wake else None,
                },
                conn=conn,
            )

        return (
            f"已修正会话 #{session_id}（状态：{final_status}）\n"
            f"入睡：{format_dt(final_sleep) if final_sleep else '-'}\n"
            f"醒来：{format_dt(final_wake) if final_wake else '-'}"
        )

    async def delete_session_by_command(
        self,
        *,
        actor_user_id: str,
        is_admin: bool,
        session_id: int,
    ) -> str:
        session = await self.repository.get_session_by_id(session_id)
        if session is None:
            return f"未找到会话 #{session_id}。"

        owner_id = str(session["user_id"])
        if owner_id != actor_user_id and not is_admin:
            return "无权删除他人的睡眠会话。"
        if owner_id == actor_user_id and not is_admin and not self.settings.allow_user_edit_self:
            return "当前配置不允许普通用户删除自己的会话。"

        deleted = await self.repository.delete_session(session_id)
        if not deleted:
            return f"删除会话 #{session_id} 失败。"
        return f"已删除会话 #{session_id}。"


def _parse_datetime_like(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == "-":
        return None
    candidates = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
    ]
    for fmt in candidates:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unsupported datetime format: {text}")
