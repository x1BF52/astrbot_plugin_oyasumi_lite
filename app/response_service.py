from __future__ import annotations

import asyncio
from typing import Any

from astrbot.api import logger
from astrbot.api.star import Context

from .config import PluginSettings
from .duration_utils import format_duration_human
from .repository import OyasumiRepository
from .session_service import EventProcessResult
from .trigger_matcher import EVENT_GOOD_NIGHT
from .tz_utils import TimeProvider, format_dt_short


class _SafeFormatDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class ResponseService:
    def __init__(
        self,
        context: Context,
        settings: PluginSettings,
        repository: OyasumiRepository,
        time_provider: TimeProvider,
    ):
        self.context = context
        self.settings = settings
        self.repository = repository
        self.time_provider = time_provider

    async def build_event_reply(
        self,
        *,
        umo: str,
        user_id: str,
        user_name: str,
        result: EventProcessResult,
    ) -> str:
        if self.settings.reply_mode == "llm":
            llm_reply = await self._generate_event_reply_llm(
                umo=umo,
                user_id=user_id,
                user_name=user_name,
                result=result,
            )
            if llm_reply:
                return llm_reply
            if not self.settings.llm_fallback_to_static:
                return "已记录事件，但大模型回复暂不可用。"
        return self._build_event_reply_static(user_name=user_name, result=result)

    async def build_analysis_reply(
        self,
        *,
        umo: str,
        user_name: str,
        stats_text: str,
    ) -> str:
        provider_id = self._resolve_provider_id(
            umo,
            self.settings.llm_analysis_provider_id or self.settings.llm_provider_id,
        )
        if not provider_id:
            return "未找到可用大模型，请检查 AstrBot 模型配置。"

        prompt = (
            f"分析对象：{user_name}\n"
            f"当前本地时间（{self.time_provider.tz_name}）：{self.time_provider.now_str()}\n"
            f"睡眠统计数据：\n{stats_text}\n\n"
            "请基于以上统计数据给出简明、实用、友好的中文作息分析，包含：\n"
            "1. 整体概览（结合关键数字）\n"
            "2. 作息规律与潜在问题点评\n"
            "3. 3 条具体可执行的改善建议"
        )
        system_prompt = await self._build_analysis_system_prompt(umo)
        llm_text = await self._call_llm(
            provider_id=provider_id,
            system_prompt=system_prompt,
            prompt=prompt,
            scene="analysis",
        )
        return llm_text or "大模型分析请求失败，请稍后重试。"

    def _build_event_reply_static(
        self,
        *,
        user_name: str,
        result: EventProcessResult,
    ) -> str:
        data = _SafeFormatDict(
            user_name=user_name,
            sleep_time=result.sleep_time or "-",
            sleep_time_short=format_dt_short(result.sleep_time),
            wake_time=result.wake_time or "-",
            wake_time_short=format_dt_short(result.wake_time),
            duration_human=format_duration_human(result.duration_minutes),
            duration_minutes=result.duration_minutes
            if result.duration_minutes is not None
            else "-",
            action=result.action,
            note=result.internal_note,
        )

        if result.event_type == EVENT_GOOD_NIGHT:
            if result.action.startswith("night_duplicate"):
                template = self.settings.duplicate_night_reply
            else:
                template = self.settings.night_static_reply
        else:
            if result.orphaned:
                template = self.settings.orphan_morning_reply
            else:
                template = self.settings.morning_static_reply

        return template.format_map(data).strip()

    async def _generate_event_reply_llm(
        self,
        *,
        umo: str,
        user_id: str,
        user_name: str,
        result: EventProcessResult,
    ) -> str | None:
        provider_id = self._resolve_provider_id(umo, self.settings.llm_provider_id)
        if not provider_id:
            return None

        if result.event_type == EVENT_GOOD_NIGHT:
            system_prompt = self.settings.llm_prompt_night
            action_text = "晚安事件"
        else:
            system_prompt = self.settings.llm_prompt_morning
            action_text = "早安事件"

        today_context = await self._build_today_context(user_id)
        prompt = (
            f"用户昵称：{user_name}\n"
            f"当前时间（{self.time_provider.tz_name}）：{self.time_provider.now_str()}\n"
            f"事件类型：{action_text}\n"
            f"处理结果：{result.internal_note}\n"
            f"入睡时间：{result.sleep_time or '-'}\n"
            f"醒来时间：{result.wake_time or '-'}\n"
            f"睡眠时长：{format_duration_human(result.duration_minutes)}\n"
            f"当日记录：\n{today_context}\n"
            "请输出 1-2 句简短温暖的中文回复，50 字以内，不要分点或换行。"
        )
        return await self._call_llm(
            provider_id=provider_id,
            system_prompt=system_prompt,
            prompt=prompt,
            scene="event_reply",
        )

    async def _build_today_context(self, user_id: str) -> str:
        today = self.time_provider.today_str()
        try:
            closed_rows = await self.repository.query_closed_sessions_for_stats(
                user_id=user_id,
                start_date=today,
                end_date=today,
                day_boundary_hour=self.settings.day_boundary_hour,
                include_auto_fill=self.settings.include_auto_fill_in_stats,
            )
            open_count = await self.repository.get_open_session_count(user_id=user_id)
        except Exception as exc:
            logger.warning("[oyasumi_lite] failed to build today context: %s", exc)
            return "暂无当日记录。"

        total_minutes = sum(int(r.get("duration_minutes") or 0) for r in closed_rows)
        lines = [
            f"- 统计日期：{today}",
            f"- 当日闭合会话数：{len(closed_rows)}，累计 {format_duration_human(total_minutes)}",
            f"- 当前进行中会话数：{open_count}",
        ]
        return "\n".join(lines)

    async def _build_analysis_system_prompt(self, umo: str) -> str:
        persona_prompt = await self._get_persona_prompt(umo)
        base = self.settings.llm_prompt_analysis.strip()
        if persona_prompt:
            return f"{persona_prompt}\n\n{base}"
        return base

    async def _get_persona_prompt(self, umo: str) -> str:
        try:
            persona_mgr = getattr(self.context, "persona_manager", None)
            if persona_mgr is None:
                return ""
            conv_mgr = getattr(self.context, "conversation_manager", None)
            if conv_mgr is not None:
                curr_cid = await conv_mgr.get_curr_conversation_id(umo)
                if curr_cid:
                    conv = await conv_mgr.get_conversation(umo, curr_cid)
                    pid = getattr(conv, "persona_id", None)
                    if pid and pid != "[%None]":
                        persona = await persona_mgr.get_persona(pid)
                        prompt = (getattr(persona, "system_prompt", "") or "").strip()
                        if prompt:
                            return prompt
            default_persona = await persona_mgr.get_default_persona_v3(umo)
            if isinstance(default_persona, dict):
                return (default_persona.get("prompt") or "").strip()
        except Exception as exc:
            logger.debug("[oyasumi_lite] skip persona resolution: %s", exc)
        return ""

    async def _call_llm(
        self,
        *,
        provider_id: str,
        system_prompt: str,
        prompt: str,
        scene: str,
    ) -> str | None:
        try:
            response = await asyncio.wait_for(
                self.context.llm_generate(
                    chat_provider_id=provider_id,
                    system_prompt=system_prompt,
                    prompt=prompt,
                    temperature=self.settings.llm_temperature,
                    max_tokens=self.settings.llm_max_tokens,
                ),
                timeout=self.settings.llm_timeout_sec,
            )
            text = (getattr(response, "completion_text", "") or "").strip()
            return text or None
        except Exception as exc:
            logger.warning("[oyasumi_lite] llm call failed (%s): %s", scene, exc)
            return None

    def _resolve_provider_id(
        self,
        umo: str,
        configured_provider_id: str | None,
    ) -> str | None:
        if configured_provider_id:
            if self.context.get_provider_by_id(configured_provider_id) is not None:
                return configured_provider_id

        try:
            provider = self.context.get_using_provider(umo=umo)
            if provider is not None:
                pid = provider.meta().id
                if pid:
                    return pid
        except Exception:
            pass

        try:
            providers = self.context.get_all_providers() or []
            if providers:
                return providers[0].meta().id
        except Exception:
            pass

        return None
