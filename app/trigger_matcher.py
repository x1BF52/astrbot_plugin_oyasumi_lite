from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .config import PluginSettings

EVENT_GOOD_MORNING = "good_morning"
EVENT_GOOD_NIGHT = "good_night"


@dataclass(frozen=True)
class TriggerMatchResult:
    event_type: str
    matched_pattern: str


class TriggerMatcher:
    def __init__(self, settings: PluginSettings):
        self.settings = settings
        flags = re.IGNORECASE if settings.ignore_case else 0
        self._morning_rules = self._compile_rules(settings.good_morning_patterns, flags)
        self._night_rules = self._compile_rules(settings.good_night_patterns, flags)

    @staticmethod
    def _compile_rules(
        patterns: list[str], flags: int
    ) -> list[tuple[str, re.Pattern[str]]]:
        compiled: list[tuple[str, re.Pattern[str]]] = []
        for pattern in patterns:
            try:
                compiled.append((pattern, re.compile(pattern, flags)))
            except re.error:
                continue
        return compiled

    def _normalize(self, text: str) -> str:
        cleaned = (text or "").strip()
        if self.settings.normalize_width:
            cleaned = unicodedata.normalize("NFKC", cleaned)
        return cleaned

    def match(self, text: str) -> TriggerMatchResult | None:
        normalized = self._normalize(text)
        if not normalized:
            return None

        for raw_pattern, regex in self._night_rules:
            if regex.search(normalized):
                return TriggerMatchResult(
                    event_type=EVENT_GOOD_NIGHT,
                    matched_pattern=raw_pattern,
                )

        for raw_pattern, regex in self._morning_rules:
            if regex.search(normalized):
                return TriggerMatchResult(
                    event_type=EVENT_GOOD_MORNING,
                    matched_pattern=raw_pattern,
                )

        return None
