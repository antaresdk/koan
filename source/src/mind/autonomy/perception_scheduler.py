"""Centralized perception scheduler (autonomy operational hardening И-2/И-3/И-4).

Pure decision module. Решает за ``perception_runtime.tick``: для каждой
модальности — какой режим (``paused`` / ``cheap`` / ``semantic``) и
почему. Не выполняет ввод-вывод, не ходит в DataStore, не дёргает
processors. Все входы — явные параметры; выход — детерминированный
``ScheduleDecision`` per modality.

Источник правды для бюджетов и приоритетов:
``docs/strategy/AUTONOMY_ROADMAP_2026-04-25.md`` разделы И-2 / И-3 / И-4.

Бюджеты по умолчанию (И-2):

==================  ==========  =================  ==================  ===============
modality            tokens/h    frames/min cheap   frames/min semantic wallclock/h sec
==================  ==========  =================  ==================  ===============
camera_video        8 000       10                 0.5                 300
microphone_audio    12 000      —                  —                   600
screen_video        10 000      60                 1                   300
inbound_message     2 000       —                  —                   60
calendar            2 000       —                  —                   60
file_watch          2 000       —                  —                   60
geolocation         0           —                  —                   —
motion_sensors      0           —                  —                   —
proximity           0           —                  —                   —
==================  ==========  =================  ==================  ===============

Idle-aware (И-4) применяется поверх бюджетов:

* user_idle ≥ 5 мин → semantic-processors переходят в ``cheap``;
* user_idle ≥ 30 мин → cheap-detector frequency multiplier ×0.5…×0.25;
* user_idle ≥ 2 ч → semantic слой paused, остаются только cheap detectors.

Contention (И-3): если ``agent_loop_active`` — все processors уходят в
``cheap``. Если ``low_battery`` — то же. Если ``global_enabled=False``
(И-6 kill-switch) — все ``paused``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional

# ── Известные модальности ──────────────────────────────────────────
SEMANTIC_MODALITIES = ("camera_video", "microphone_audio", "screen_video")
STATIC_MODALITIES = (
    "inbound_message",
    "calendar",
    "file_watch",
    "geolocation",
    "motion_sensors",
    "proximity",
)
ALL_MODALITIES = SEMANTIC_MODALITIES + STATIC_MODALITIES

# Приоритет при контеншене (выше = важнее). И-3.
PRIORITY_AT_CONTENTION = ("camera_video", "microphone_audio", "screen_video")

# Idle thresholds (секунды). И-4.
IDLE_SEMANTIC_TO_CHEAP_S = 5 * 60
IDLE_FREQ_DOWNGRADE_S = 30 * 60
IDLE_SEMANTIC_PAUSE_S = 2 * 60 * 60

# Глобальный лимит по сумме токенов всех модальностей.
GLOBAL_TOKEN_BUDGET_PER_HOUR = 30_000


@dataclass(frozen=True, slots=True)
class ModalityBudget:
    """И-2: бюджет одной модальности на час."""

    name: str
    tokens_per_hour: int = 0
    frames_per_min_cheap: float = 0.0
    frames_per_min_semantic: float = 0.0
    wallclock_seconds_per_hour: int = 0


DEFAULT_BUDGETS: Mapping[str, ModalityBudget] = {
    "camera_video": ModalityBudget(
        "camera_video",
        tokens_per_hour=8_000,
        frames_per_min_cheap=10.0,
        frames_per_min_semantic=0.5,
        wallclock_seconds_per_hour=5 * 60,
    ),
    "microphone_audio": ModalityBudget(
        "microphone_audio",
        tokens_per_hour=12_000,
        wallclock_seconds_per_hour=10 * 60,
    ),
    "screen_video": ModalityBudget(
        "screen_video",
        tokens_per_hour=10_000,
        frames_per_min_cheap=60.0,
        frames_per_min_semantic=1.0,
        wallclock_seconds_per_hour=5 * 60,
    ),
    "inbound_message": ModalityBudget(
        "inbound_message",
        tokens_per_hour=2_000,
        wallclock_seconds_per_hour=60,
    ),
    "calendar": ModalityBudget(
        "calendar",
        tokens_per_hour=2_000,
        wallclock_seconds_per_hour=60,
    ),
    "file_watch": ModalityBudget(
        "file_watch",
        tokens_per_hour=2_000,
        wallclock_seconds_per_hour=60,
    ),
    "geolocation": ModalityBudget("geolocation"),
    "motion_sensors": ModalityBudget("motion_sensors"),
    "proximity": ModalityBudget("proximity"),
}


@dataclass(frozen=True, slots=True)
class ModalityUsage:
    """Накопленное потребление модальностью за текущий час."""

    name: str
    tokens_used_hour: int = 0
    wallclock_seconds_used_hour: int = 0


@dataclass(frozen=True, slots=True)
class SchedulerInputs:
    """Снимок состояния системы для планировщика. Все поля опциональны.

    ``now_ts`` и ``last_user_activity_ts`` в секундах epoch. Если
    ``last_user_activity_ts is None`` — считаем что user активен (idle=0).
    """

    now_ts: float
    last_user_activity_ts: Optional[float] = None
    agent_loop_active: bool = False
    low_battery: bool = False
    global_enabled: bool = True
    usages: Mapping[str, ModalityUsage] = field(default_factory=dict)
    contended_semantic_slot: Optional[str] = None


@dataclass(frozen=True, slots=True)
class ScheduleDecision:
    """Решение по одной модальности на текущий tick."""

    modality: str
    mode: str  # "paused" | "cheap" | "semantic"
    reason: str
    frame_rate_multiplier: float = 1.0


@dataclass(frozen=True, slots=True)
class ScheduleSnapshot:
    decisions: tuple[ScheduleDecision, ...]
    idle_seconds: float
    global_tokens_used: int

    def by_modality(self) -> dict[str, ScheduleDecision]:
        return {d.modality: d for d in self.decisions}


def _idle_seconds(inp: SchedulerInputs) -> float:
    if inp.last_user_activity_ts is None:
        return 0.0
    return max(0.0, inp.now_ts - inp.last_user_activity_ts)


def _global_budget_exhausted(inp: SchedulerInputs) -> bool:
    total = sum(int(u.tokens_used_hour) for u in inp.usages.values())
    return total >= GLOBAL_TOKEN_BUDGET_PER_HOUR


def _modality_budget_exhausted(
    name: str,
    usage: ModalityUsage,
    budgets: Mapping[str, ModalityBudget],
) -> Optional[str]:
    """Возвращает причину исчерпания (token/wallclock) или None."""
    budget = budgets.get(name)
    if budget is None:
        return None
    if budget.tokens_per_hour > 0 and usage.tokens_used_hour >= budget.tokens_per_hour:
        return "tokens_exhausted"
    if (
        budget.wallclock_seconds_per_hour > 0
        and usage.wallclock_seconds_used_hour >= budget.wallclock_seconds_per_hour
    ):
        return "wallclock_exhausted"
    return None


def _idle_frame_multiplier(idle_s: float) -> float:
    """И-4: понижение частоты cheap-detectors в idle ≥ 30 мин."""
    if idle_s >= IDLE_FREQ_DOWNGRADE_S:
        # ×0.25 при ≥ 2ч, ×0.5 при ≥ 30мин
        if idle_s >= IDLE_SEMANTIC_PAUSE_S:
            return 0.25
        return 0.5
    return 1.0


def _decide_for_modality(
    name: str,
    inp: SchedulerInputs,
    budgets: Mapping[str, ModalityBudget],
    idle_s: float,
) -> ScheduleDecision:
    if not inp.global_enabled:
        return ScheduleDecision(name, "paused", "global_kill_switch")

    usage = inp.usages.get(name) or ModalityUsage(name)

    is_semantic_modality = name in SEMANTIC_MODALITIES
    is_static = name in STATIC_MODALITIES

    # Static modalities — простая логика: enabled (cheap) или paused.
    if is_static:
        budget = budgets.get(name)
        # Tokenless-источники (geo/motion/proximity) всегда работают —
        # бюджет не ограничивает.
        if budget is not None and budget.tokens_per_hour > 0:
            exhausted = _modality_budget_exhausted(name, usage, budgets)
            if exhausted is not None:
                return ScheduleDecision(name, "paused", exhausted)
        # idle понижает частоту опросов
        return ScheduleDecision(
            name,
            "cheap",
            "ok",
            frame_rate_multiplier=_idle_frame_multiplier(idle_s),
        )

    # Semantic modalities — нижняя ветка.
    if not is_semantic_modality:  # safety
        return ScheduleDecision(name, "paused", "unknown_modality")

    exhausted = _modality_budget_exhausted(name, usage, budgets)
    if exhausted is not None:
        return ScheduleDecision(name, "cheap", f"downgrade_{exhausted}")

    if _global_budget_exhausted(inp):
        return ScheduleDecision(name, "cheap", "global_token_budget_exhausted")

    # Idle ≥ 2ч → semantic paused, cheap detectors остаются (с понижением)
    if idle_s >= IDLE_SEMANTIC_PAUSE_S:
        return ScheduleDecision(
            name,
            "cheap",
            "idle_semantic_paused",
            frame_rate_multiplier=_idle_frame_multiplier(idle_s),
        )

    # Idle ≥ 5 мин → semantic → cheap
    if idle_s >= IDLE_SEMANTIC_TO_CHEAP_S:
        return ScheduleDecision(
            name,
            "cheap",
            "idle_semantic_to_cheap",
            frame_rate_multiplier=_idle_frame_multiplier(idle_s),
        )

    # Active agent loop → cheap для всех
    if inp.agent_loop_active:
        return ScheduleDecision(name, "cheap", "agent_loop_active")

    # Low battery (для satellite) → cheap
    if inp.low_battery:
        return ScheduleDecision(name, "cheap", "low_battery")

    # Contention: только один semantic slot одновременно. Если другой
    # processor уже занял semantic слот, мы уступаем (cheap), кроме
    # случая когда мы выше по приоритету.
    if inp.contended_semantic_slot is not None and inp.contended_semantic_slot != name:
        try:
            other_idx = PRIORITY_AT_CONTENTION.index(inp.contended_semantic_slot)
            self_idx = PRIORITY_AT_CONTENTION.index(name)
        except ValueError:
            return ScheduleDecision(name, "cheap", "contended")
        if self_idx >= other_idx:
            return ScheduleDecision(name, "cheap", "contended")

    return ScheduleDecision(name, "semantic", "ok")


def schedule(
    inp: SchedulerInputs,
    *,
    budgets: Optional[Mapping[str, ModalityBudget]] = None,
    modalities: Optional[tuple[str, ...]] = None,
) -> ScheduleSnapshot:
    """Возвращает ``ScheduleSnapshot`` с per-modality решением.

    Чистая функция: одинаковые входы → одинаковый выход.
    """
    budgets = budgets or DEFAULT_BUDGETS
    mods = modalities or ALL_MODALITIES

    idle_s = _idle_seconds(inp)
    decisions = tuple(
        _decide_for_modality(name, inp, budgets, idle_s) for name in mods
    )
    global_used = sum(int(u.tokens_used_hour) for u in inp.usages.values())
    return ScheduleSnapshot(
        decisions=decisions,
        idle_seconds=idle_s,
        global_tokens_used=global_used,
    )


def consolidate_window_open(idle_s: float) -> bool:
    """И-4: окно для тяжёлых фоновых задач (consolidate_facts, LLM-summary).

    Открывается при idle ≥ 5 мин и закрывается мгновенно при возврате
    пользователя. consolidate должен запускаться **именно в idle-окне**,
    а не в активные часы.
    """
    return idle_s >= IDLE_SEMANTIC_TO_CHEAP_S


__all__ = [
    "ALL_MODALITIES",
    "DEFAULT_BUDGETS",
    "GLOBAL_TOKEN_BUDGET_PER_HOUR",
    "IDLE_FREQ_DOWNGRADE_S",
    "IDLE_SEMANTIC_PAUSE_S",
    "IDLE_SEMANTIC_TO_CHEAP_S",
    "ModalityBudget",
    "ModalityUsage",
    "PRIORITY_AT_CONTENTION",
    "ScheduleDecision",
    "ScheduleSnapshot",
    "SchedulerInputs",
    "SEMANTIC_MODALITIES",
    "STATIC_MODALITIES",
    "consolidate_window_open",
    "schedule",
]
