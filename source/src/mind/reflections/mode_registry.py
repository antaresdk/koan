"""
mode_registry.py — Реестр обработчиков фоновых режимов.

Заменяет 13-ветвистый if/elif dispatch в executor.py и engine.py
на декларативную таблицу маршрутизации.

Каждый mode-файл вызывает register() при импорте.

Использование:
    from .mode_registry import MODE_REGISTRY

    handler = MODE_REGISTRY.get("reflect")
    if handler:
        handler(reflections_engine)

Единый каталог assignable-режимов (`ASSIGNABLE_MODES`) — источник
правды для трёх вещей:

1. Валидация `set_mode_models` (см. `_engine_models.set_mode_models`)
2. GET `/api/mode_models` (см. `gui_handlers/settings._h_mode_models_get`)
3. GET `/api/modes/list` — каталог для UI (labels, icons, category)

Добавление нового режима = одна строка в `ASSIGNABLE_MODES` —
UI-дропдаун, валидация и назначение модели появляются автоматически.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from koan_contour import (
    CONTOUR_CONSCIOUS,
    CONTOUR_SUBCONSCIOUS,
    classify_contour,
)


@dataclass(frozen=True, slots=True)
class ModeHandler:
    """Описание одного фонового режима.

    Attributes:
        mode:            Уникальное имя режима (reflect, task, review, ...)
        handler_attr:    Имя метода на KoanReflections (например '_do_reflect')
        title:           Человекочитаемое название
        icon:            Эмодзи-иконка
        executor:        Тип исполнителя: "streaming" | "agent" | "programmatic"
        default_contour: Контур по умолчанию для задач этого режима,
                         когда явный origin не задан. Пустое значение —
                         classify_contour(mode=...) выведет автоматически.
    """
    mode: str
    handler_attr: str
    title: str = ""
    icon: str = ""
    executor: str = "streaming"
    default_contour: str = ""


@dataclass(frozen=True, slots=True)
class ModeDescriptor:
    """Метаданные assignable-режима для UI/API.

    В отличие от ModeHandler, описывает и pseudo-режимы
    (chat, vision_llm), которые не исполняются фоновым
    циклом, но могут иметь назначенную модель.
    """
    id: str                     # "reflect", "chat", "channel_sync", ...
    label: str                  # "💭 Размышления"
    icon: str                   # "💭"
    category: str               # "chat" | "background" | "special"
    handler_attr: str = ""      # "_do_reflect"; пусто для special/chat
    executor: str = ""          # "streaming"|"agent"|"programmatic"; пусто для special/chat


class ModeRegistry:
    """Реестр обработчиков фоновых режимов.

    Thread-safe после инициализации (read-only pattern).
    """
    __slots__ = ("_handlers",)

    def __init__(self):
        self._handlers: Dict[str, ModeHandler] = {}

    def register(self, handler: ModeHandler) -> None:
        """Зарегистрировать обработчик."""
        self._handlers[handler.mode] = handler

    def get(self, mode: str) -> Optional[ModeHandler]:
        """Получить обработчик по имени. None если не найден."""
        return self._handlers.get(mode)

    def dispatch(self, mode: str, engine) -> bool:
        """Вызвать обработчик режима на движке.

        Args:
            mode:   Имя режима
            engine: KoanReflections instance (с методами _do_*)

        Returns:
            True если обработчик найден и вызван, False если не найден.
        """
        handler = self._handlers.get(mode)
        if handler is None:
            return False
        method = getattr(engine, handler.handler_attr, None)
        if method is None:
            return False
        method()
        return True

    def get_executor_type(self, mode: str) -> Optional[str]:
        """Тип исполнителя для режима: 'streaming' | 'agent' | 'programmatic'.

        Returns None если режим не зарегистрирован.
        """
        handler = self._handlers.get(mode)
        return handler.executor if handler else None

    def get_default_contour(self, mode: str) -> str:
        """Контур по умолчанию для режима.

        Если у режима в `ModeHandler.default_contour` пусто или режим не
        зарегистрирован — fallback на `classify_contour(mode=...)`.
        Это даёт каждому существующему режиму валидный контур, даже
        если регистрация выполнена с дефолтом `default_contour=""`.
        """
        handler = self._handlers.get(mode)
        if handler and handler.default_contour:
            return handler.default_contour
        return classify_contour(mode=mode)

    def get_handler(self, mode: str) -> Optional[ModeHandler]:
        """Получить полный ModeHandler по имени (включая executor, title, icon)."""
        return self._handlers.get(mode)

    def all_modes(self) -> list[str]:
        """Все зарегистрированные режимы."""
        return list(self._handlers.keys())

    def __contains__(self, mode: str) -> bool:
        return mode in self._handlers

    def __len__(self) -> int:
        return len(self._handlers)

    def __repr__(self) -> str:
        return f"ModeRegistry({list(self._handlers.keys())})"


# ═══════════════════════════════════════════════════════════════════════
#  Единый каталог assignable-режимов (single source of truth)
# ═══════════════════════════════════════════════════════════════════════

#: Pseudo-режимы — модели назначаются, но выполнением управляет не engine.
_CHAT_MODES: list[ModeDescriptor] = [
    ModeDescriptor("chat", "💬 Чат", "💬", "chat"),
]

_BACKGROUND_MODES: list[ModeDescriptor] = [
    ModeDescriptor(
        "reflect", "💭 Размышления", "💭", "background",
        "_do_reflect", "streaming",
    ),
    ModeDescriptor(
        "task", "📋 Задачи", "📋", "background",
        "_do_task", "agent",
    ),
    ModeDescriptor(
        "review", "🔍 Ревью", "🔍", "background",
        "_do_review", "streaming",
    ),
    ModeDescriptor(
        "context_process", "🎯 Контекст", "🎯", "background",
        "_do_context_process", "programmatic",
    ),
    ModeDescriptor(
        "research", "🧭 Исследования", "🧭", "background",
        "_do_research", "programmatic",
    ),
    ModeDescriptor(
        "learn", "📚 Обучение", "📚", "background",
        "_do_learn", "agent",
    ),
    ModeDescriptor(
        "housekeep", "🧹 Хаускипинг", "🧹", "background",
        "_do_housekeep", "streaming",
    ),
    ModeDescriptor(
        "audit", "🔎 Аудит", "🔎", "background",
        "_do_audit", "programmatic",
    ),
    ModeDescriptor(
        "rebalance", "⚖ Ребаланс", "⚖", "background",
        "_do_rebalance", "streaming",
    ),
    ModeDescriptor(
        "strategy", "🧠 Стратегия", "🧠", "background",
        "_do_strategy", "programmatic",
    ),
    ModeDescriptor(
        "digest", "📰 Дайджест", "📰", "background",
        "_do_digest", "streaming",
    ),
    ModeDescriptor(
        "knowledge_process", "🧠 Знания", "🧠", "background",
        "_do_knowledge_process", "programmatic",
    ),
    ModeDescriptor(
        "self_review", "🪞 Самоанализ", "🪞", "background",
        "_do_self_review", "agent",
    ),
    ModeDescriptor(
        "monitor", "📡 Мониторинг", "📡", "background",
        "_do_monitor", "agent",
    ),
    ModeDescriptor(
        "channel_sync", "📬 Синхронизация каналов", "📬", "background",
        "_do_channel_sync", "programmatic",
    ),
    ModeDescriptor(
        "device_patterns", "📊 Паттерны устройства", "📊", "background",
        "_do_device_patterns", "programmatic",
    ),
    ModeDescriptor(
        "recipe_builder", "🧪 Сборщик рецептов", "🧪", "background",
        "_do_recipe_builder", "programmatic",
    ),
    ModeDescriptor(
        "goals_planner", "🎯 Планировщик целей", "🎯", "background",
        "_do_goals_planner", "programmatic",
    ),
]

_RESOURCE_GRAPH_MODES: list[ModeDescriptor] = [
    ModeDescriptor(
        "resource_graph_task", "🕸 Задачи графа ресурсов", "🕸", "background",
        "_do_resource_graph_task", "agent",
    ),
    ModeDescriptor(
        "device_learn", "📱 Изучение устройства", "📱", "background",
        "_do_device_learn", "programmatic",
    ),
    ModeDescriptor(
        "resource_learn", "🕸 Изучение ресурсов", "🕸", "background",
        "_do_resource_learn", "programmatic",
    ),
]

_SPECIAL_MODES: list[ModeDescriptor] = [
    ModeDescriptor("vision_llm", "👁 Vision LLM",            "👁", "special"),
]

#: Полный каталог. Единственное место, куда добавляется новый режим.
ASSIGNABLE_MODES: list[ModeDescriptor] = [
    *_CHAT_MODES,
    *_BACKGROUND_MODES,
    *_RESOURCE_GRAPH_MODES,
    *_SPECIAL_MODES,
]


_MODE_ACTIVITY_OVERRIDES: dict[str, dict[str, str]] = {
    "reflect": {"busy_label": "💭 Размышляет", "activity_icon": "💭", "bar_variant": "reflect"},
    "task": {"busy_label": "⚡ Выполняет задачу", "activity_icon": "⚡"},
    "review": {"busy_label": "🔍 Ревью", "activity_icon": "🔍"},
    "context_process": {"busy_label": "📄 Обработка контекста", "activity_icon": "📄"},
    "research": {"busy_label": "🧭 Исследование", "activity_icon": "🧭"},
    "learn": {"busy_label": "📚 Обучение", "activity_icon": "📚", "bar_variant": "learn"},
    "housekeep": {"busy_label": "🧹 Наводит порядок", "activity_icon": "🧹", "bar_variant": "housekeep"},
    "audit": {"busy_label": "📊 Аудит", "activity_icon": "📊"},
    "rebalance": {"busy_label": "⚖ Ребаланс", "activity_icon": "⚖"},
    "strategy": {"busy_label": "🧠 Стратегия", "activity_icon": "🧠"},
    "digest": {"busy_label": "📋 Дайджест", "activity_icon": "📋", "bar_variant": "learn"},
    "knowledge_process": {"busy_label": "🧠 Обработка знаний", "activity_icon": "🧠"},
    "self_review": {"busy_label": "🪞 Самоанализ", "activity_icon": "🪞"},
    "monitor": {"busy_label": "📡 Мониторинг", "activity_icon": "📡"},
    "channel_sync": {"busy_label": "📬 Синхронизация каналов", "activity_icon": "📬"},
    "device_patterns": {"busy_label": "📊 Паттерны устройства", "activity_icon": "📊"},
    "device_learn": {"busy_label": "📱 Изучает устройство", "activity_icon": "📱"},
    "resource_learn": {"busy_label": "🕸 Изучает ресурсы", "activity_icon": "🕸"},
    "recipe_builder": {"busy_label": "🧪 Сборщик рецептов", "activity_icon": "🧪"},
}


def valid_mode_ids() -> set[str]:
    """Множество всех assignable-режимов (для валидации set_mode_models)."""
    return {m.id for m in ASSIGNABLE_MODES}


# ═══════════════════════════════════════════════════════════════════════
#  Группы действий (consciousness / subconscious / special)
# ═══════════════════════════════════════════════════════════════════════
#
# Группа — это набор режимов, которые исполняются одной "психической
# инстанцией" Koan. Используется в Φ6 для group-level выбора модели:
# можно поставить одну модель/пул на всю группу, при этом per-mode
# override (mode_models) имеет более высокий приоритет.
#
# Маппинг: ModeDescriptor.category → группа.
#   "chat"           → "consciousness"  (внешний контур, отвечает пользователю)
#   "background"     → "subconscious"   (общий фоновый контур)
#   "special"        → "special"        (vision/voice — отдельные подсистемы)

GROUP_CONSCIOUSNESS = "consciousness"
GROUP_SUBCONSCIOUS = "subconscious"
GROUP_SPECIAL = "special"

VALID_GROUPS: set[str] = {
    GROUP_CONSCIOUSNESS,
    GROUP_SUBCONSCIOUS,
    GROUP_SPECIAL,
}

_CATEGORY_TO_GROUP: dict[str, str] = {
    "chat":           GROUP_CONSCIOUSNESS,
    "background":     GROUP_SUBCONSCIOUS,
    "special":        GROUP_SPECIAL,
}


def group_for_mode(mode: str) -> Optional[str]:
    """Вернуть группу для режима или None, если режим не assignable.

    Используется balancer.resolve_model() для трёхуровневого резолва:
    per-mode override → group default → global default.
    """
    for d in ASSIGNABLE_MODES:
        if d.id == mode:
            return _CATEGORY_TO_GROUP.get(d.category)
    return None


def modes_in_group(group: str) -> list[str]:
    """Все режимы, относящиеся к указанной группе."""
    if group not in VALID_GROUPS:
        return []
    target_categories = {c for c, g in _CATEGORY_TO_GROUP.items() if g == group}
    return [d.id for d in ASSIGNABLE_MODES if d.category in target_categories]


def action_groups_catalog() -> dict[str, list[str]]:
    """Полный каталог групп → список режимов (для GET /api/action_groups)."""
    return {g: modes_in_group(g) for g in VALID_GROUPS}


def mode_catalog() -> list[dict]:
    """Публичный каталог для UI (/api/modes/list)."""
    return [
        {
            "id": m.id,
            "label": m.label,
            "icon": m.icon,
            "category": m.category,
            "busy_label": _MODE_ACTIVITY_OVERRIDES.get(m.id, {}).get("busy_label", m.label),
            "activity_icon": _MODE_ACTIVITY_OVERRIDES.get(m.id, {}).get("activity_icon", m.icon),
            "bar_variant": _MODE_ACTIVITY_OVERRIDES.get(m.id, {}).get("bar_variant", ""),
        }
        for m in ASSIGNABLE_MODES
    ]


# ═══════════════════════════════════════════════════════════════════════
#  Глобальный реестр — заполняется при импорте mode-файлов
# ═══════════════════════════════════════════════════════════════════════

MODE_REGISTRY = ModeRegistry()

# Регистрация всех engine-dispatched режимов из единого каталога.
# default_contour выводится из classify_contour(mode=...) — единый
# источник правды для mode→contour mapping (см. koan_contour.py).
for _d in [*_BACKGROUND_MODES, *_RESOURCE_GRAPH_MODES]:
    MODE_REGISTRY.register(ModeHandler(
        mode=_d.id,
        handler_attr=_d.handler_attr,
        title=_d.label,
        icon=_d.icon,
        executor=_d.executor,
        default_contour=classify_contour(mode=_d.id),
    ))
