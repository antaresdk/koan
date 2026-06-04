"""Hourly perception_metrics emitter (autonomy operational hardening И-6).

Pure-decision модуль. На вход — текущее время и snapshot накопленных
счётчиков perception (tokens, frames, GPU-секунды, диск, throttled-
модальности). На выход — словарь полей feed-события *или* None если
отчётный час ещё не сменился. Не пишет в feed, не дёргает SSE — это
делает caller (housekeep / engine tick).

Структура события (см. AUTONOMY_ROADMAP_2026-04-25.md И-6):

::

    perception_metrics
        tokens_used_hour
        frames_processed_hour
        gpu_seconds_hour
        disk_used_mb
        throttled_modalities[]

Дополнительно: при превышении 24-часового бюджета токенов выдаём
``attention_required`` событие с полем ``reason="budget_overflow"``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

# Roadmap И-2: глобальный бюджет 30k токенов/час. 24h overflow watermark —
# 24 × 30k × 1.25 = разумный safety margin.
GLOBAL_TOKEN_BUDGET_PER_HOUR = 30_000
DAILY_OVERFLOW_THRESHOLD = GLOBAL_TOKEN_BUDGET_PER_HOUR * 24


@dataclass(slots=True)
class PerceptionCounters:
    """Текущие счётчики за час — caller сбрасывает после emit_metrics."""

    tokens_used: int = 0
    frames_processed: int = 0
    gpu_seconds: float = 0.0
    disk_used_mb: int = 0
    throttled_modalities: tuple[str, ...] = ()


@dataclass(slots=True)
class HourlyEmitterState:
    """Persistent state эмиттера. Сохраняется между tick'ами."""

    last_emit_hour: Optional[datetime] = None
    rolling_24h_tokens: list[tuple[datetime, int]] = field(default_factory=list)


def _hour_floor(ts: datetime) -> datetime:
    return ts.replace(minute=0, second=0, microsecond=0)


def _trim_24h(rolling: list[tuple[datetime, int]], now: datetime) -> list[tuple[datetime, int]]:
    cutoff = now - timedelta(hours=24)
    return [(ts, n) for ts, n in rolling if ts >= cutoff]


def maybe_emit_metrics(
    state: HourlyEmitterState,
    counters: PerceptionCounters,
    *,
    now: datetime,
) -> Optional[dict]:
    """Возвращает payload feed-события или None если час не сменился.

    Идемпотентно: если в течение того же часа вызывается несколько раз —
    только первый возвращает событие, остальные None.
    Caller обязан после получения payload **сбросить counters** (это
    решение caller-а, а не эмиттера).
    """
    current_hour = _hour_floor(now)
    if state.last_emit_hour is not None and current_hour <= state.last_emit_hour:
        return None

    state.last_emit_hour = current_hour
    state.rolling_24h_tokens.append((current_hour, int(counters.tokens_used)))
    state.rolling_24h_tokens = _trim_24h(state.rolling_24h_tokens, current_hour)

    return {
        "kind": "perception_metrics",
        "ts": current_hour.isoformat(),
        "tokens_used_hour": int(counters.tokens_used),
        "frames_processed_hour": int(counters.frames_processed),
        "gpu_seconds_hour": float(counters.gpu_seconds),
        "disk_used_mb": int(counters.disk_used_mb),
        "throttled_modalities": list(counters.throttled_modalities),
    }


def maybe_emit_attention_required(
    state: HourlyEmitterState,
    *,
    now: datetime,
    daily_threshold: int = DAILY_OVERFLOW_THRESHOLD,
) -> Optional[dict]:
    """Если за последние 24ч tokens_used > daily_threshold — выдаём event.

    Одно событие в час максимум (caller дедупит по предыдущему вызову —
    эмиттер его не запоминает чтобы не плодить state-полей).
    """
    rolling = _trim_24h(state.rolling_24h_tokens, now)
    total = sum(n for _, n in rolling)
    if total <= daily_threshold:
        return None
    return {
        "kind": "attention_required",
        "ts": now.isoformat(),
        "reason": "budget_overflow",
        "tokens_24h": int(total),
        "daily_threshold": int(daily_threshold),
    }


__all__ = [
    "DAILY_OVERFLOW_THRESHOLD",
    "GLOBAL_TOKEN_BUDGET_PER_HOUR",
    "HourlyEmitterState",
    "PerceptionCounters",
    "maybe_emit_attention_required",
    "maybe_emit_metrics",
]
