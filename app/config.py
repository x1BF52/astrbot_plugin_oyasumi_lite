from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot.api import logger

DEFAULT_MORNING_PATTERNS = [r"^(早安|早上好|早呀|我醒了|起床了).*$"]
DEFAULT_NIGHT_PATTERNS = [r"^(晚安|睡觉了|我要睡了|睡了|去睡了).*$"]
VALID_REPLY_MODES = {"static", "llm"}
VALID_DUPLICATE_POLICIES = {"ignore", "update_open", "create_new"}
VALID_ORPHAN_POLICIES = {"warn_only", "create_closed_session"}


@dataclass(frozen=True)
class PluginSettings:
    enabled: bool
    timezone: str
    reply_mode: str
    good_morning_patterns: list[str]
    good_night_patterns: list[str]
    ignore_case: bool
    normalize_width: bool
    morning_static_reply: str
    night_static_reply: str
    orphan_morning_reply: str
    duplicate_night_reply: str
    llm_provider_id: str | None
    llm_analysis_provider_id: str | None
    llm_fallback_to_static: bool
    llm_temperature: float
    llm_max_tokens: int
    llm_timeout_sec: int
    llm_prompt_morning: str
    llm_prompt_night: str
    llm_prompt_analysis: str
    day_boundary_hour: int
    duplicate_night_policy: str
    orphan_morning_policy: str
    auto_fill_default_hours: int
    max_open_session_hours: int
    include_auto_fill_in_stats: bool
    allow_user_edit_self: bool
    admin_only_global_query: bool
    plugin_data_dir: Path
    db_path: Path
    sql_init_path: Path


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any, default: str) -> str:
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _parse_pattern_text(value: Any, fallback: list[str]) -> list[str]:
    text = _as_str(value, "").strip()
    if not text:
        return list(fallback)
    patterns = [
        line.strip()
        for line in text.replace("\r\n", "\n").split("\n")
        if line.strip()
    ]
    return patterns or list(fallback)


def load_plugin_settings(
    raw_config: dict[str, Any] | None,
    plugin_name: str,
    plugin_data_dir: Path,
    sql_init_path: Path,
) -> PluginSettings:
    raw = raw_config if raw_config is not None else {}
    plugin_data_dir = Path(plugin_data_dir)
    plugin_data_dir.mkdir(parents=True, exist_ok=True)

    reply_mode = _as_str(raw.get("reply_mode"), "static").strip().lower()
    if reply_mode not in VALID_REPLY_MODES:
        logger.warning("[%s] invalid reply_mode=%s, fallback to static", plugin_name, reply_mode)
        reply_mode = "static"

    duplicate_night_policy = _as_str(raw.get("duplicate_night_policy"), "update_open").strip()
    if duplicate_night_policy not in VALID_DUPLICATE_POLICIES:
        logger.warning(
            "[%s] invalid duplicate_night_policy=%s, fallback to update_open",
            plugin_name,
            duplicate_night_policy,
        )
        duplicate_night_policy = "update_open"

    orphan_morning_policy = _as_str(raw.get("orphan_morning_policy"), "warn_only").strip()
    if orphan_morning_policy not in VALID_ORPHAN_POLICIES:
        logger.warning(
            "[%s] invalid orphan_morning_policy=%s, fallback to warn_only",
            plugin_name,
            orphan_morning_policy,
        )
        orphan_morning_policy = "warn_only"

    day_boundary_hour = max(0, min(_as_int(raw.get("day_boundary_hour"), 6), 12))
    auto_fill_default_hours = max(1, min(_as_int(raw.get("auto_fill_default_hours"), 8), 24))
    max_open_session_hours = max(4, min(_as_int(raw.get("max_open_session_hours"), 20), 72))

    return PluginSettings(
        enabled=_as_bool(raw.get("enabled"), True),
        timezone=_as_str(raw.get("timezone"), "auto").strip() or "auto",
        reply_mode=reply_mode,
        good_morning_patterns=_parse_pattern_text(
            raw.get("good_morning_patterns_text"), DEFAULT_MORNING_PATTERNS
        ),
        good_night_patterns=_parse_pattern_text(
            raw.get("good_night_patterns_text"), DEFAULT_NIGHT_PATTERNS
        ),
        ignore_case=_as_bool(raw.get("ignore_case"), True),
        normalize_width=_as_bool(raw.get("normalize_width"), True),
        morning_static_reply=_as_str(
            raw.get("morning_static_reply"),
            "早安呀，{user_name}！你这次睡了 {duration_human}（{sleep_time_short} ~ {wake_time_short}），今天也要元气满满哦~",
        ),
        night_static_reply=_as_str(
            raw.get("night_static_reply"),
            "晚安啦，{user_name}！已为你记下入睡时间 {sleep_time_short}，祝好梦~",
        ),
        orphan_morning_reply=_as_str(
            raw.get("orphan_morning_reply"),
            "早安，{user_name}！没有找到对应的晚安记录，可用 /作息 会话 查看或 /作息 修正 补录。",
        ),
        duplicate_night_reply=_as_str(
            raw.get("duplicate_night_reply"),
            "你已有进行中的睡眠记录（入睡时间 {sleep_time_short}），已按当前策略处理。",
        ),
        llm_provider_id=_as_str(raw.get("llm_provider_id"), "").strip() or None,
        llm_analysis_provider_id=_as_str(raw.get("llm_analysis_provider_id"), "").strip() or None,
        llm_fallback_to_static=_as_bool(raw.get("llm_fallback_to_static"), True),
        llm_temperature=max(0.0, min(_as_float(raw.get("llm_temperature"), 0.5), 2.0)),
        llm_max_tokens=max(64, min(_as_int(raw.get("llm_max_tokens"), 400), 4096)),
        llm_timeout_sec=max(5, min(_as_int(raw.get("llm_timeout_sec"), 20), 120)),
        llm_prompt_morning=_as_str(
            raw.get("llm_prompt_morning"),
            "你是温柔贴心的作息小助手。请根据用户的早安记录回复 1-2 句，50 字以内，不要分点或换行，给出温暖问候和 1 条轻量建议。",
        ),
        llm_prompt_night=_as_str(
            raw.get("llm_prompt_night"),
            "你是温柔贴心的作息小助手。请根据用户的晚安记录回复 1-2 句，50 字以内，不要分点或换行，给出晚安问候和 1 条助眠建议。",
        ),
        llm_prompt_analysis=_as_str(
            raw.get("llm_prompt_analysis"),
            "你是友好专业的作息观察员。请结合当前会话人格（如有），基于睡眠统计数据输出简明清晰的中文分析，包含：1) 整体概览 2) 规律与问题点评 3) 3 条可执行的改善建议。",
        ),
        day_boundary_hour=day_boundary_hour,
        duplicate_night_policy=duplicate_night_policy,
        orphan_morning_policy=orphan_morning_policy,
        auto_fill_default_hours=auto_fill_default_hours,
        max_open_session_hours=max_open_session_hours,
        include_auto_fill_in_stats=_as_bool(raw.get("include_auto_fill_in_stats"), True),
        allow_user_edit_self=_as_bool(raw.get("allow_user_edit_self"), True),
        admin_only_global_query=_as_bool(raw.get("admin_only_global_query"), True),
        plugin_data_dir=plugin_data_dir,
        db_path=plugin_data_dir / "oyasumi_lite.db",
        sql_init_path=Path(sql_init_path),
    )
