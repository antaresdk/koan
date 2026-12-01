"""
KoanContour — Этап K: Two-contour architecture.

Defines the dual-contour model where Koan's entity processing
is split into "conscious" (user-facing, interactive) and
"subconscious" (background, autonomous) processing streams.

Each contour has its own:
    - LLM provider (model, temperature, etc.)
    - Entity types to process
    - Execution budget (tokens, time, steps)
    - Priority rules

Architecture:
    KoanContour:     Configuration + runner for a single contour
    ContourRouter:   Routes entities to their assigned contour
    ContourConfig:   Immutable contour settings

Usage:
    from koan_contour import KoanContour, ContourRouter, ContourConfig

    conscious = KoanContour(ContourConfig(
        name="conscious", model="gpt-4", max_steps=30,
    ))
    subconscious = KoanContour(ContourConfig(
        name="subconscious", model="gemma3", max_steps=15,
    ))

    router = ContourRouter()
    router.register(conscious)
    router.register(subconscious)
    contour = router.route("user_message")  # → conscious
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Mapping, Optional, Union


# ════════════════════════════════════════════
#  ContourConfig — Immutable contour settings
# ════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class ContourConfig:
    """Configuration for a single processing contour.

    Attributes:
        name:           Contour name ("conscious" | "subconscious" | custom).
        model:          LLM model name for this contour.
        temperature:    LLM temperature (0.0-2.0).
        max_steps:      Maximum agent steps per execution.
        max_tokens:     Token budget per execution (0 = unlimited).
        max_time:       Wall-clock budget in seconds (0 = unlimited).
        priority:       Higher = gets GPU time first (default 5).
        max_parallel:   How many tasks of this contour can run
                        simultaneously (default 1).
        timeout_sec:    Per-task timeout in seconds (0 = unlimited).
        description:    Human-readable description.
        auto_resume:    Whether the contour auto-resumes after interruption.
    """
    name: str = "default"
    model: str = ""
    temperature: float = 0.7
    max_steps: int = 20
    max_tokens: int = 0
    max_time: int = 0
    priority: int = 5
    max_parallel: int = 1
    timeout_sec: float = 0.0
    description: str = ""
    auto_resume: bool = True


# ── Predefined contour configs ──

CONSCIOUS_CONFIG = ContourConfig(
    name="conscious",
    model="",  # filled at runtime from user config
    temperature=0.7,
    max_steps=30,
    max_tokens=0,
    priority=10,  # highest priority — user-facing
    max_parallel=1,
    timeout_sec=0.0,
    description="User-facing interactive processing: chat, GUI agent, tasks.",
    auto_resume=False,
)

SUBCONSCIOUS_CONFIG = ContourConfig(
    name="subconscious",
    model="",  # filled at runtime — can be smaller/cheaper model
    temperature=0.5,
    max_steps=15,
    max_tokens=0,
    priority=3,
    max_parallel=2,
    timeout_sec=300.0,
    description="Background autonomous processing: reflections, learning, digest.",
    auto_resume=True,
)


# ════════════════════════════════════════════
#  Origin & contour classifier (pure logic)
# ════════════════════════════════════════════
#
# Каждая фоновая задача имеет origin — кто её сгенерировал:
#   user   — пользователь через любой канал (GUI, Telegram, voice)
#   koan   — сам Коан из верхнего слоя (executor.py / api/consciousness.py, стратегия)
#   system — инфраструктура (reflections/modes/*, infrastructure_readiness,
#            self_action, self_evaluator, scheduler, peer_protocol reactions)
#
# Контур определяется ПО ORIGIN:
#   user|koan -> conscious   (видимая, осмысленная работа)
#   system    -> subconscious (жизнеобеспечение)
#
# Если origin не задан — fallback по mode (см. _MODE_TO_CONTOUR).

CONTOUR_CONSCIOUS = "conscious"
CONTOUR_SUBCONSCIOUS = "subconscious"

ORIGIN_USER = "user"
ORIGIN_KOAN = "koan"
ORIGIN_SYSTEM = "system"

_VALID_ORIGINS = frozenset({ORIGIN_USER, ORIGIN_KOAN, ORIGIN_SYSTEM})

# Какой контур получает задача в зависимости от origin.
_ORIGIN_TO_CONTOUR: dict[str, str] = {
    ORIGIN_USER: CONTOUR_CONSCIOUS,
    ORIGIN_KOAN: CONTOUR_CONSCIOUS,
    ORIGIN_SYSTEM: CONTOUR_SUBCONSCIOUS,
}

# Фоновые сервисные режимы — всегда subconscious.
_SUBCONSCIOUS_MODES = frozenset({
    "housekeep", "rebalance", "audit", "digest", "monitor",
    "knowledge_process", "context_process", "learn", "self_review",
    "self_action", "goals_planner",
})

# Видимые/намеренные режимы — conscious.
_CONSCIOUS_MODES = frozenset({
    "task", "strategy", "research", "reflect", "review", "chat",
})

# Фоллбэк по mode когда origin не задан.
_MODE_TO_CONTOUR: dict[str, str] = {
    **{m: CONTOUR_SUBCONSCIOUS for m in _SUBCONSCIOUS_MODES},
    **{m: CONTOUR_CONSCIOUS for m in _CONSCIOUS_MODES},
}

# kind="infrastructure" / "self_action" — всегда subconscious даже без origin.
_KIND_TO_CONTOUR: dict[str, str] = {
    "infrastructure": CONTOUR_SUBCONSCIOUS,
    "self_action": CONTOUR_SUBCONSCIOUS,
    "user": CONTOUR_CONSCIOUS,
}

# Caller-namespace -> origin (для infer_origin_from_caller).
_CALLER_TO_ORIGIN: dict[str, str] = {
    "gui": ORIGIN_USER,
    "gui_handlers": ORIGIN_USER,
    "channel_adapter": ORIGIN_USER,
    "telegram": ORIGIN_USER,
    "voice": ORIGIN_USER,
    "chat": ORIGIN_USER,
    "user": ORIGIN_USER,
    "agent": ORIGIN_KOAN,
    "api": ORIGIN_KOAN,
    "strategy": ORIGIN_KOAN,
    "koan": ORIGIN_KOAN,
    "reflections": ORIGIN_SYSTEM,
    "readiness": ORIGIN_SYSTEM,
    "infrastructure_readiness": ORIGIN_SYSTEM,
    "self_action": ORIGIN_SYSTEM,
    "self_evaluator": ORIGIN_SYSTEM,
    "scheduler": ORIGIN_SYSTEM,
    "peer_protocol": ORIGIN_SYSTEM,
    "balancer": ORIGIN_SYSTEM,
    "system": ORIGIN_SYSTEM,
}


def classify_contour(
    *,
    origin: str = "",
    mode: str = "",
    kind: str = "",
    metadata: Optional[dict[str, Any]] = None,
) -> str:
    """Pure-logic classifier — выбирает контур по origin/mode/kind.

    Порядок приоритетов:
      1. metadata["contour"] — явный override (для крайних случаев).
      2. origin (главное правило): user|koan -> conscious, system -> subconscious.
      3. kind: "infrastructure"/"self_action" -> subconscious; "user" -> conscious.
      4. mode: фоновые сервисные -> subconscious; видимые -> conscious.
      5. Безопасный дефолт: subconscious (лучше деприоритизировать,
         чем перебить пользователя неизвестной задачей).

    Возвращает один из: CONTOUR_CONSCIOUS, CONTOUR_SUBCONSCIOUS.
    """
    # 1. Явный override через metadata.
    if metadata:
        override = metadata.get("contour")
        if isinstance(override, str) and override:
            return override

    # 2. Origin — главное правило.
    if origin:
        contour = _ORIGIN_TO_CONTOUR.get(origin.strip().lower())
        if contour:
            return contour

    # 3. Kind.
    if kind:
        contour = _KIND_TO_CONTOUR.get(kind.strip().lower())
        if contour:
            return contour

    # 4. Mode (фоллбэк).
    if mode:
        contour = _MODE_TO_CONTOUR.get(mode.strip().lower())
        if contour:
            return contour

    # 5. Безопасный дефолт.
    return CONTOUR_SUBCONSCIOUS


def infer_origin_from_caller(caller: str) -> str:
    """Подсказать origin по имени модуля/слоя, который пушит задачу.

    Используется когда явный origin не передан, но известен caller-namespace.
    Неизвестный caller -> ORIGIN_SYSTEM (безопасный дефолт).
    """
    if not caller:
        return ORIGIN_SYSTEM
    key = caller.strip().lower()
    # Прямое совпадение.
    if key in _CALLER_TO_ORIGIN:
        return _CALLER_TO_ORIGIN[key]
    # Префиксное совпадение по первому сегменту (например "gui_handlers/foo").
    head = key.replace("\\", "/").split("/", 1)[0]
    head = head.split(".", 1)[0]
    return _CALLER_TO_ORIGIN.get(head, ORIGIN_SYSTEM)


def is_valid_origin(origin: str) -> bool:
    """Проверить, что origin — один из разрешённых."""
    return origin in _VALID_ORIGINS


# ════════════════════════════════════════════
#  Contour policy loader (TC-2)
# ════════════════════════════════════════════
#
# Политика контуров живёт в `data/_config/contour_policy.json`:
#
#   {
#     "conscious":    {"model": "...", "temperature": 0.7, "max_steps": 30,
#                      "max_parallel": 1, "max_tokens": 0, "timeout_sec": 0},
#     "subconscious": {"model": "...", "temperature": 0.5, "max_steps": 15,
#                      "max_parallel": 2, "max_tokens": 8000, "timeout_sec": 300}
#   }
#
# Если файла нет — оба контура получают `default_model` (или пустую
# строку, если default не задан). Неизвестные поля игнорируются.

CONTOUR_POLICY_FILENAME = "contour_policy.json"
CONTOUR_POLICY_SUBDIR = "_config"

_CONFIG_FIELD_NAMES = frozenset(f.name for f in fields(ContourConfig))


def _coerce_value(field_name: str, value: Any) -> Any:
    """Привести значение из JSON к типу поля ContourConfig."""
    if field_name in {"name", "model", "description"}:
        return str(value) if value is not None else ""
    if field_name in {"temperature", "timeout_sec"}:
        return float(value)
    if field_name in {"max_steps", "max_tokens", "max_time",
                      "priority", "max_parallel"}:
        return int(value)
    if field_name == "auto_resume":
        return bool(value)
    return value


def _config_from_dict(
    base: ContourConfig, raw: Mapping[str, Any],
) -> ContourConfig:
    """Наложить dict из JSON поверх базового ContourConfig.

    Неизвестные поля игнорируются.
    """
    overrides: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in _CONFIG_FIELD_NAMES:
            continue
        try:
            overrides[key] = _coerce_value(key, value)
        except (TypeError, ValueError):
            # Битое значение — пропускаем поле, оставляем дефолт.
            continue
    return replace(base, **overrides) if overrides else base


def _resolve_policy_path(data_root: Union[str, Path]) -> Path:
    root = Path(data_root)
    # Принимаем как путь к data_root, так и сразу к _config/.
    if root.name == CONTOUR_POLICY_SUBDIR:
        return root / CONTOUR_POLICY_FILENAME
    return root / CONTOUR_POLICY_SUBDIR / CONTOUR_POLICY_FILENAME


def load_contour_policy(
    data_root: Union[str, Path],
    *,
    default_model: str = "",
) -> dict[str, ContourConfig]:
    """Загрузить политику контуров из `data/_config/contour_policy.json`.

    Возвращает словарь {"conscious": ContourConfig, "subconscious":
    ContourConfig}. Если файла нет / он повреждён — оба контура
    получают `default_model` (или пустую строку), остальные параметры
    берутся из `CONSCIOUS_CONFIG`/`SUBCONSCIOUS_CONFIG`.

    Args:
        data_root:     Путь к `data/` (или сразу к `data/_config/`).
        default_model: Модель, проставляемая если в JSON model
                       отсутствует/пуст.
    """
    base = {
        CONTOUR_CONSCIOUS: CONSCIOUS_CONFIG,
        CONTOUR_SUBCONSCIOUS: SUBCONSCIOUS_CONFIG,
    }

    raw_data: dict[str, Any] = {}
    path = _resolve_policy_path(data_root)
    if path.is_file():
        try:
            raw_data = json.loads(path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            raw_data = {}
        if not isinstance(raw_data, dict):
            raw_data = {}

    out: dict[str, ContourConfig] = {}
    for name, default_cfg in base.items():
        section = raw_data.get(name)
        if isinstance(section, Mapping):
            cfg = _config_from_dict(default_cfg, section)
        else:
            cfg = default_cfg
        # Если model пустая — подставить default_model.
        if not cfg.model and default_model:
            cfg = replace(cfg, model=default_model)
        # Жёстко зафиксировать имя контура (на случай если в JSON
        # был перепутан ключ).
        if cfg.name != name:
            cfg = replace(cfg, name=name)
        out[name] = cfg

    return out


# ════════════════════════════════════════════
#  KoanContour — Contour instance
# ════════════════════════════════════════════

class KoanContour:
    """A single processing contour with its own config and stats.

    Manages execution budget tracking and status for a contour.

    Args:
        config: Immutable contour settings.
    """

    __slots__ = (
        "_config", "_active", "_started_at",
        "_total_steps", "_total_tokens", "_total_executions",
        "_entity_types",
    )

    def __init__(self, config: ContourConfig):
        self._config = config
        self._active = False
        self._started_at: float = 0.0
        self._total_steps = 0
        self._total_tokens = 0
        self._total_executions = 0
        self._entity_types: set[str] = set()

    # ── Properties ──

    @property
    def name(self) -> str:
        return self._config.name

    @property
    def config(self) -> ContourConfig:
        return self._config

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def entity_types(self) -> frozenset[str]:
        """Entity types assigned to this contour."""
        return frozenset(self._entity_types)

    @property
    def priority(self) -> int:
        return self._config.priority

    # ── Entity type assignment ──

    def assign_type(self, type_id: str) -> None:
        """Assign an entity type to this contour."""
        self._entity_types.add(type_id)

    def unassign_type(self, type_id: str) -> None:
        """Remove an entity type from this contour."""
        self._entity_types.discard(type_id)

    def handles(self, type_id: str) -> bool:
        """Check if this contour handles a given entity type."""
        return type_id in self._entity_types

    # ── Lifecycle ──

    def start(self) -> None:
        """Mark contour as active."""
        self._active = True
        self._started_at = time.monotonic()

    def stop(self) -> None:
        """Mark contour as inactive."""
        self._active = False

    # ── Budget tracking ──

    def record_execution(self, steps: int = 0, tokens: int = 0) -> None:
        """Record an execution's resource usage."""
        self._total_steps += steps
        self._total_tokens += tokens
        self._total_executions += 1

    def check_budget(self, steps: int = 0, tokens: int = 0) -> bool:
        """Check if an execution would stay within budget.

        Args:
            steps:  Proposed steps for this execution.
            tokens: Proposed tokens for this execution.

        Returns:
            True if within budget limits.
        """
        cfg = self._config

        if cfg.max_steps > 0 and steps > cfg.max_steps:
            return False

        if cfg.max_tokens > 0 and tokens > cfg.max_tokens:
            return False

        if cfg.max_time > 0 and self._active:
            elapsed = time.monotonic() - self._started_at
            if elapsed > cfg.max_time:
                return False

        return True

    # ── Stats ──

    def stats(self) -> dict[str, Any]:
        """Get contour statistics."""
        return {
            "name": self._config.name,
            "active": self._active,
            "model": self._config.model,
            "priority": self._config.priority,
            "entity_types": sorted(self._entity_types),
            "total_executions": self._total_executions,
            "total_steps": self._total_steps,
            "total_tokens": self._total_tokens,
            "config": {
                "max_steps": self._config.max_steps,
                "max_tokens": self._config.max_tokens,
                "max_time": self._config.max_time,
                "temperature": self._config.temperature,
                "auto_resume": self._config.auto_resume,
            },
        }

    def __repr__(self) -> str:
        status = "active" if self._active else "idle"
        return (
            f"KoanContour({self._config.name!r}, {status}, "
            f"types={len(self._entity_types)}, execs={self._total_executions})"
        )


# ════════════════════════════════════════════
#  ContourRouter — Routes entities to contours
# ════════════════════════════════════════════

class ContourRouter:
    """Routes entity types to their assigned contour.

    Maintains a registry of contours and provides lookup
    by entity type or contour name. Unassigned types go
    to the default contour (first registered, or "subconscious").

    Usage:
        router = ContourRouter()
        router.register(conscious_contour)
        router.register(subconscious_contour)

        contour = router.route("user_message")
    """

    __slots__ = ("_contours", "_default_name")

    def __init__(self, *, default_name: str = "subconscious"):
        self._contours: dict[str, KoanContour] = {}
        self._default_name = default_name

    # ── Registration ──

    def register(self, contour: KoanContour) -> None:
        """Register a contour."""
        self._contours[contour.name] = contour

    def unregister(self, name: str) -> None:
        """Unregister a contour."""
        self._contours.pop(name, None)

    # ── Lookup ──

    def get(self, name: str) -> Optional[KoanContour]:
        """Get a contour by name."""
        return self._contours.get(name)

    def route(self, type_id: str) -> Optional[KoanContour]:
        """Find the contour that handles a given entity type.

        Returns the contour assigned to that type,
        or the default contour if unassigned.
        """
        for contour in self._contours.values():
            if contour.handles(type_id):
                return contour
        return self._contours.get(self._default_name)

    # ── Bulk assignment from registry ──

    def assign_from_registry(self, registry) -> int:
        """Assign entity types from an EntityRegistry to contours.

        Reads the `contour` field from each EntityTypeDef and assigns
        it to the matching contour. Types without a contour field
        go to the default contour.

        Args:
            registry: EntityRegistry with EntityTypeDef entries.

        Returns:
            Number of assignments made.
        """
        count = 0
        for td in registry:
            target_name = td.contour or self._default_name
            contour = self._contours.get(target_name)
            if contour:
                contour.assign_type(td.type_id)
                count += 1
        return count

    # ── Queries ──

    def all_contours(self) -> list[KoanContour]:
        """All registered contours."""
        return list(self._contours.values())

    def active_contours(self) -> list[KoanContour]:
        """Currently active contours."""
        return [c for c in self._contours.values() if c.is_active]

    def stats(self) -> dict[str, Any]:
        """Statistics for all contours."""
        return {
            name: contour.stats()
            for name, contour in self._contours.items()
        }

    def __contains__(self, name: str) -> bool:
        return name in self._contours

    def __len__(self) -> int:
        return len(self._contours)
