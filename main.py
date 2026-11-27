from __future__ import annotations

from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.all import llm_tool
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register

from .app.config import PluginSettings, load_plugin_settings
from .app.duration_utils import format_duration_human
from .app.repository import OyasumiRepository
from .app.response_service import ResponseService
from .app.session_service import SessionService
from .app.stats_service import (
    StatsService,
    is_date_range_order_valid,
    validate_date_text,
)
from .app.trigger_matcher import TriggerMatcher
from .app.tz_utils import TimeProvider

PLUGIN_NAME = "astrbot_plugin_oyasumi_lite"


def _resolve_plugin_data_dir(plugin_name: str) -> Path:
    try:
        return Path(StarTools.get_data_dir(plugin_name))
    except Exception:
        from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

        return Path(get_astrbot_plugin_data_path()) / plugin_name


@register(
    PLUGIN_NAME,
    "0x1BF52",
    "精简优化版早安/晚安作息追踪插件，自动同步 AstrBot 时区，支持统计、修正与 LLM 个性化分析。",
    "v1.0.0",
)
class OyasumiLitePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | dict | None = None):
        super().__init__(context)
        self.context = context
        self.config = config if config is not None else {}

        plugin_data_dir = _resolve_plugin_data_dir(PLUGIN_NAME)
        sql_path = Path(__file__).parent / "app" / "sql" / "init.sql"
        self.settings: PluginSettings = load_plugin_settings(
            self.config,
            PLUGIN_NAME,
            plugin_data_dir=plugin_data_dir,
            sql_init_path=sql_path,
        )

        self.time_provider = TimeProvider(
            configured_tz=self.settings.timezone,
            context=self.context,
        )
        self.repository = OyasumiRepository(
            db_path=self.settings.db_path,
            init_sql_path=self.settings.sql_init_path,
            time_provider=self.time_provider,
        )
        self.trigger_matcher = TriggerMatcher(self.settings)
        self.session_service = SessionService(
            self.repository, self.settings, self.time_provider
        )
        self.stats_service = StatsService(
            self.repository, self.settings, self.time_provider
        )
        self.response_service = ResponseService(
            self.context, self.settings, self.repository, self.time_provider
        )

    async def initialize(self) -> None:
        await self.repository.initialize()
        logger.info(
            "[oyasumi_lite] initialized | tz=%s | now=%s | db=%s",
            self.time_provider.tz_name,
            self.time_provider.now_str(),
            self.settings.db_path,
        )

    async def terminate(self) -> None:
        logger.info("[oyasumi_lite] terminated")

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        if not self.settings.enabled:
            return

        text = (event.message_str or "").strip()
        if not text or text.startswith("/"):
            return

        match_result = self.trigger_matcher.match(text)
        if match_result is None:
            return

        user_id = str(event.get_sender_id())
        user_name = (event.get_sender_name() or user_id).strip() or user_id
        now = self.time_provider.now()
        umo = getattr(event, "unified_msg_origin", "") or user_id

        process_result = await self.session_service.process_event(
            user_id=user_id,
            event_type=match_result.event_type,
            event_time=now,
            raw_message=text,
            matched_pattern=match_result.matched_pattern,
        )

        reply = await self.response_service.build_event_reply(
            umo=umo,
            user_id=user_id,
            user_name=user_name,
            result=process_result,
        )
        if reply:
            yield event.plain_result(reply)

    @filter.command_group("作息", alias={"sleep", "oyasumi"})
    async def oyasumi(self, event: AstrMessageEvent):
        """作息插件帮助"""
        yield event.plain_result(
            "作息小助手 Lite 命令：\n"
            "/作息 状态 —— 查看运行状态与当前时区\n"
            "/作息 看板 [天数] —— 查看最近作息趋势（默认 7 天）\n"
            "/作息 统计 [开始日期] [结束日期] [目标用户ID]\n"
            "/作息 分析 [开始日期] [结束日期] [目标用户ID]\n"
            "/作息 会话 [条数] [目标用户ID] —— 查看最近睡眠会话\n"
            "/作息 修正 <会话ID> [入睡时间] [醒来时间]\n"
            "/作息 删除 <会话ID> —— 删除误触发的会话\n"
            "时间格式：YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]（修正时可用 - 保留原值）"
        )

    @oyasumi.command("状态", alias={"status"})
    async def status(self, event: AstrMessageEvent):
        """查看插件运行状态和生效时区"""
        open_count = await self.repository.get_open_session_count(
            user_id=str(event.get_sender_id())
        )
        yield event.plain_result(
            f"插件启用：{self.settings.enabled}\n"
            f"生效时区：{self.time_provider.tz_name}\n"
            f"当前时间：{self.time_provider.now_str()}\n"
            f"回复模式：{self.settings.reply_mode}\n"
            f"日界线小时：{self.settings.day_boundary_hour}:00\n"
            f"你当前的进行中会话：{open_count}"
        )

    @oyasumi.command("看板", alias={"dashboard"})
    async def dashboard(self, event: AstrMessageEvent, days: int = 7):
        """查看最近作息看板"""
        user_id = str(event.get_sender_id())
        days = max(1, min(days, 60))
        summary = await self.stats_service.build_dashboard(
            user_id=user_id, recent_days=days
        )
        lines = [
            f"作息看板（最近 {days} 天：{summary.start_date} ~ {summary.end_date}）",
            f"累计时长：{format_duration_human(summary.total_sleep_minutes)} | "
            f"平均时长：{format_duration_human(summary.avg_sleep_minutes) if summary.session_count else '-'}",
            f"平均入睡 / 醒来：{summary.avg_sleep_clock} / {summary.avg_wake_clock}",
            f"进行中会话：{summary.open_session_count}",
            "每日明细：",
        ]
        if not summary.daily:
            lines.append("- 暂无闭合记录")
        else:
            for row in summary.daily:
                lines.append(
                    f"- {row['stat_date']} | {format_duration_human(row['total_minutes'])}（{row['session_count']} 次）"
                )
        yield event.plain_result("\n".join(lines))

    @oyasumi.command("统计", alias={"stats"})
    async def stats(
        self,
        event: AstrMessageEvent,
        start_date: str = "",
        end_date: str = "",
        target_user_id: str = "",
    ):
        """查询睡眠统计"""
        resolved_start, resolved_end = self.stats_service.resolve_date_range(
            start_date, end_date
        )
        if not validate_date_text(resolved_start) or not validate_date_text(resolved_end):
            yield event.plain_result("日期格式错误，请使用 YYYY-MM-DD。")
            return
        if not is_date_range_order_valid(resolved_start, resolved_end):
            yield event.plain_result("日期区间错误：结束日期不能早于开始日期。")
            return

        target_user, allowed = self._resolve_target_user(event, target_user_id)
        if not allowed:
            yield event.plain_result("当前配置仅管理员可查询他人数据。")
            return

        summary = await self.stats_service.build_summary(
            user_id=target_user,
            start_date=resolved_start,
            end_date=resolved_end,
        )
        yield event.plain_result(summary.to_text())

    @oyasumi.command("分析", alias={"analysis"})
    async def analysis(
        self,
        event: AstrMessageEvent,
        start_date: str = "",
        end_date: str = "",
        target_user_id: str = "",
    ):
        """使用大模型生成个性化作息分析"""
        resolved_start, resolved_end = self.stats_service.resolve_date_range(
            start_date, end_date
        )
        if not validate_date_text(resolved_start) or not validate_date_text(resolved_end):
            yield event.plain_result("日期格式错误，请使用 YYYY-MM-DD。")
            return
        if not is_date_range_order_valid(resolved_start, resolved_end):
            yield event.plain_result("日期区间错误：结束日期不能早于开始日期。")
            return

        target_user, allowed = self._resolve_target_user(event, target_user_id)
        if not allowed:
            yield event.plain_result("当前配置仅管理员可查询他人数据。")
            return

        summary = await self.stats_service.build_summary(
            user_id=target_user,
            start_date=resolved_start,
            end_date=resolved_end,
        )
        sender_id = str(event.get_sender_id())
        user_name = (
            "全体成员"
            if target_user is None
            else (
                (event.get_sender_name() or sender_id).strip()
                if target_user == sender_id
                else target_user
            )
        )
        reply = await self.response_service.build_analysis_reply(
            umo=getattr(event, "unified_msg_origin", "") or sender_id,
            user_name=user_name,
            stats_text=summary.to_text(),
        )
        yield event.plain_result(reply)

    @oyasumi.command("会话", alias={"sessions"})
    async def sessions(
        self,
        event: AstrMessageEvent,
        limit: int = 10,
        target_user_id: str = "",
    ):
        """查看最近睡眠会话"""
        limit = max(1, min(limit, 50))
        target_user, allowed = self._resolve_target_user(event, target_user_id)
        if not allowed:
            yield event.plain_result("当前配置仅管理员可查询他人数据。")
            return

        rows = await self.repository.list_sessions(user_id=target_user, limit=limit)
        if not rows:
            yield event.plain_result("暂无睡眠会话记录。")
            return

        lines = [f"最近 {len(rows)} 条会话："]
        for row in rows:
            lines.append(
                f"#{row['id']} [{row['status']}] "
                f"入睡:{row['sleep_time'] or '-'} | 醒来:{row['wake_time'] or '-'} | "
                f"时长:{format_duration_human(row['duration_minutes'])}"
            )
        yield event.plain_result("\n".join(lines))

    @oyasumi.command("修正", alias={"fix", "update"})
    async def fix_session(
        self,
        event: AstrMessageEvent,
        session_id: int,
        sleep_time: str = "",
        wake_time: str = "",
    ):
        """修正指定会话的入睡/醒来时间"""
        reply = await self.session_service.update_session_by_command(
            actor_user_id=str(event.get_sender_id()),
            is_admin=self._is_admin(event),
            session_id=session_id,
            sleep_time_str=sleep_time or None,
            wake_time_str=wake_time or None,
        )
        yield event.plain_result(reply)

    @oyasumi.command("删除", alias={"delete", "del"})
    async def delete_session(self, event: AstrMessageEvent, session_id: int):
        """删除指定的睡眠会话"""
        reply = await self.session_service.delete_session_by_command(
            actor_user_id=str(event.get_sender_id()),
            is_admin=self._is_admin(event),
            session_id=session_id,
        )
        yield event.plain_result(reply)

    @llm_tool(name="oyasumi_sleep_stats")
    async def oyasumi_sleep_stats(
        self,
        event: AstrMessageEvent,
        start_date: str = "",
        end_date: str = "",
        target_user_id: str = "",
    ) -> str:
        """查询用户的睡眠作息统计数据（入睡/醒来均值、累计时长、熬夜次数等）。

        Args:
            start_date(string): 开始日期，格式 YYYY-MM-DD，留空默认近 7 天。
            end_date(string): 结束日期，格式 YYYY-MM-DD，留空默认今天。
            target_user_id(string): 可选，目标用户 ID（填 all 查询全体，非管理员仅可查自己）。
        """
        resolved_start, resolved_end = self.stats_service.resolve_date_range(
            start_date, end_date
        )
        if not validate_date_text(resolved_start) or not validate_date_text(resolved_end):
            return "日期格式错误，请使用 YYYY-MM-DD。"
        if not is_date_range_order_valid(resolved_start, resolved_end):
            return "日期区间错误：结束日期不能早于开始日期。"

        target_user, allowed = self._resolve_target_user(event, target_user_id)
        note = ""
        if not allowed:
            target_user = str(event.get_sender_id())
            note = "（无权查询他人数据，已自动回退为查询当前用户）\n"

        summary = await self.stats_service.build_summary(
            user_id=target_user,
            start_date=resolved_start,
            end_date=resolved_end,
        )
        return note + summary.to_text()

    @llm_tool(name="oyasumi_sleep_analysis")
    async def oyasumi_sleep_analysis(
        self,
        event: AstrMessageEvent,
        start_date: str = "",
        end_date: str = "",
        target_user_id: str = "",
    ) -> str:
        """基于睡眠统计数据生成个性化作息分析与建议。

        Args:
            start_date(string): 开始日期，格式 YYYY-MM-DD，留空默认近 7 天。
            end_date(string): 结束日期，格式 YYYY-MM-DD，留空默认今天。
            target_user_id(string): 可选，目标用户 ID（填 all 查询全体，非管理员仅可查自己）。
        """
        resolved_start, resolved_end = self.stats_service.resolve_date_range(
            start_date, end_date
        )
        if not validate_date_text(resolved_start) or not validate_date_text(resolved_end):
            return "日期格式错误，请使用 YYYY-MM-DD。"
        if not is_date_range_order_valid(resolved_start, resolved_end):
            return "日期区间错误：结束日期不能早于开始日期。"

        target_user, allowed = self._resolve_target_user(event, target_user_id)
        if not allowed:
            target_user = str(event.get_sender_id())

        summary = await self.stats_service.build_summary(
            user_id=target_user,
            start_date=resolved_start,
            end_date=resolved_end,
        )
        sender_id = str(event.get_sender_id())
        user_name = (
            "全体成员"
            if target_user is None
            else (
                (event.get_sender_name() or sender_id).strip()
                if target_user == sender_id
                else target_user
            )
        )
        return await self.response_service.build_analysis_reply(
            umo=getattr(event, "unified_msg_origin", "") or sender_id,
            user_name=user_name,
            stats_text=summary.to_text(),
        )

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    def _resolve_target_user(
        self, event: AstrMessageEvent, target_user_id: str
    ) -> tuple[str | None, bool]:
        sender_id = str(event.get_sender_id())
        cleaned = (target_user_id or "").strip()
        if not cleaned or cleaned == sender_id:
            return sender_id, True

        if self.settings.admin_only_global_query and not self._is_admin(event):
            return sender_id, False

        if cleaned.lower() in {"all", "*", "global", "全体"}:
            return None, True
        return cleaned, True
