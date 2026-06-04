"""Computer Control Phase 2 — CapabilityRegistry.

Единый реестр, который отвечает на вопрос: какие каналы/маршруты доступны
на этой поверхности прямо сейчас. Ничего сам не исполняет — только декларация.

Архитектура (см. COMPUTER_CONTROL_ARCHITECTURE_2026-04-26.md):
- Capability — атомарная способность (e.g. `focus_window`, `dom_click`).
- Route — backend, который её реализует (filesystem, browser_dom, ...).
- Adapter — «обёртка» поверх существующего инструмента/плагина, которая
  объявляет, какие capabilities она даёт и при каких условиях работает.

Phase 2 принципы:
- Pure registry: только регистрация и lookup, никаких side-effects.
- Реальные actuator-вызовы делегируются handler-ам в `runtime.py`.
- Probe-функции (`is_available`) могут читать состояние (active_window,
  process list), но НЕ делают input/click/navigate.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from .route_selector import CONNECTED_ROUTES, ROUTE_LEVELS


# ── canonical capabilities ──────────────────────────────────────────


# Структурированные действия (предпочтительные)
CAP_FILE_READ = "file_read"
CAP_FILE_WRITE = "file_write"
CAP_FILE_EDIT_BY_ANCHOR = "file_edit_by_anchor"

CAP_DOM_QUERY = "dom_query"
CAP_DOM_CLICK = "dom_click"
CAP_DOM_TYPE = "dom_type"
CAP_DOM_NAVIGATE = "dom_navigate"

CAP_UI_INSPECT = "ui_inspect"          # accessibility tree
CAP_MENU_INVOKE = "menu_invoke"        # accessibility menu
CAP_FOCUS_WINDOW = "focus_window"      # OS window focus

# Visual fallback
CAP_SCREEN_OBSERVE = "screen_observe"  # smart_look
CAP_POINTER_CLICK = "pointer_click"    # device_click координаты
CAP_KEYBOARD_TYPE = "keyboard_type"    # клавиатурный ввод

ALL_CAPABILITIES: tuple[str, ...] = (
    CAP_FILE_READ, CAP_FILE_WRITE, CAP_FILE_EDIT_BY_ANCHOR,
    CAP_DOM_QUERY, CAP_DOM_CLICK, CAP_DOM_TYPE, CAP_DOM_NAVIGATE,
    CAP_UI_INSPECT, CAP_MENU_INVOKE, CAP_FOCUS_WINDOW,
    CAP_SCREEN_OBSERVE, CAP_POINTER_CLICK, CAP_KEYBOARD_TYPE,
)


# Маппинг capability → канонический route, через который она исполняется.
CAPABILITY_TO_ROUTE: dict[str, str] = {
    CAP_FILE_READ: "filesystem",
    CAP_FILE_WRITE: "filesystem",
    CAP_FILE_EDIT_BY_ANCHOR: "filesystem",

    CAP_DOM_QUERY: "browser_dom",
    CAP_DOM_CLICK: "browser_dom",
    CAP_DOM_TYPE: "browser_dom",
    CAP_DOM_NAVIGATE: "browser_dom",

    CAP_UI_INSPECT: "accessibility",
    CAP_MENU_INVOKE: "accessibility",
    CAP_FOCUS_WINDOW: "accessibility",

    CAP_SCREEN_OBSERVE: "pointer_vision",
    CAP_POINTER_CLICK: "pointer_vision",
    CAP_KEYBOARD_TYPE: "pointer_vision",
}


# ── adapter ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CapabilityAdapter:
    """Регистрационная запись: какой backend даёт какие capabilities.

    `is_available_fn` — необязательная probe-функция, возвращающая bool.
    Если None, capability считается всегда доступной (для unit-тестов и
    стабильных backend-ов вроде filesystem).
    """
    route: str
    capabilities: tuple[str, ...]
    is_available_fn: Optional[Callable[[], bool]] = None
    description: str = ""

    def is_available(self) -> bool:
        if self.is_available_fn is None:
            return True
        try:
            return bool(self.is_available_fn())
        except Exception:
            return False


# ── registry ───────────────────────────────────────────────────────


class CapabilityRegistry:
    """Pure registry. Никаких глобалов — каждый Runtime создаёт свой.

    Использование:
        reg = CapabilityRegistry()
        reg.register(CapabilityAdapter("filesystem", (CAP_FILE_READ, ...)))
        reg.routes_for(CAP_DOM_CLICK) → ("browser_dom",) если backend есть
        reg.is_capability_available(CAP_DOM_CLICK) → bool
    """

    def __init__(self) -> None:
        self._adapters: list[CapabilityAdapter] = []

    def register(self, adapter: CapabilityAdapter) -> None:
        if adapter.route not in ROUTE_LEVELS:
            raise ValueError(f"unknown route: {adapter.route!r}")
        for cap in adapter.capabilities:
            if cap not in ALL_CAPABILITIES:
                raise ValueError(f"unknown capability: {cap!r}")
        self._adapters.append(adapter)

    def register_many(self, adapters: Iterable[CapabilityAdapter]) -> None:
        for a in adapters:
            self.register(a)

    def all_adapters(self) -> tuple[CapabilityAdapter, ...]:
        return tuple(self._adapters)

    def routes_for(self, capability: str) -> tuple[str, ...]:
        """Все маршруты, которые потенциально дают эту capability.

        Возвращает в порядке ROUTE_LEVELS (cheapest-first).
        """
        matched = {a.route for a in self._adapters if capability in a.capabilities}
        return tuple(r for r in ROUTE_LEVELS if r in matched)

    def is_capability_available(self, capability: str) -> bool:
        """True, если хотя бы один зарегистрированный adapter даёт эту
        capability и его probe-функция возвращает True."""
        for a in self._adapters:
            if capability in a.capabilities and a.is_available():
                return True
        return False

    def available_capabilities(self) -> tuple[str, ...]:
        """Все capabilities, реально доступные сейчас. Сортировано по
        ALL_CAPABILITIES для стабильности."""
        avail: set[str] = set()
        for a in self._adapters:
            if a.is_available():
                avail.update(a.capabilities)
        return tuple(c for c in ALL_CAPABILITIES if c in avail)

    def select_route_for(self, capability: str) -> Optional[str]:
        """Самый дешёвый доступный route для capability (или None)."""
        for route in ROUTE_LEVELS:
            for a in self._adapters:
                if a.route == route and capability in a.capabilities and a.is_available():
                    return route
        return None


# ── default registry (Phase 2: filesystem всегда, остальные probe-based) ──


def build_default_registry(
    *,
    browser_dom_probe: Callable[[], bool] | None = None,
    accessibility_probe: Callable[[], bool] | None = None,
    pointer_vision_probe: Callable[[], bool] | None = None,
) -> CapabilityRegistry:
    """Стандартный registry с adapter-ами поверх существующих actuator-ов.

    Probe-функции инжектируются (DI), чтобы не тащить hard-зависимости
    (`smart_look`, `playwright`) в этот модуль.
    """
    reg = CapabilityRegistry()

    # filesystem всегда доступен (это просто Path/IO)
    reg.register(CapabilityAdapter(
        route="filesystem",
        capabilities=(CAP_FILE_READ, CAP_FILE_WRITE, CAP_FILE_EDIT_BY_ANCHOR),
        is_available_fn=None,
        description="Прямая работа с файлами через pathlib.",
    ))

    # browser_dom: probe должен вернуть True, если playwright/CDP доступен
    if "browser_dom" in CONNECTED_ROUTES:
        reg.register(CapabilityAdapter(
            route="browser_dom",
            capabilities=(CAP_DOM_QUERY, CAP_DOM_CLICK, CAP_DOM_TYPE, CAP_DOM_NAVIGATE),
            is_available_fn=browser_dom_probe,
            description="Selector-based действия через playwright/CDP.",
        ))

    # accessibility (Phase 7 already connected): probe = есть ли activity_monitor
    if "accessibility" in CONNECTED_ROUTES:
        reg.register(CapabilityAdapter(
            route="accessibility",
            capabilities=(CAP_UI_INSPECT, CAP_MENU_INVOKE, CAP_FOCUS_WINDOW),
            is_available_fn=accessibility_probe,
            description="OS accessibility API через active_window_get.",
        ))

    # pointer_vision: probe = доступен ли smart_look + device_click
    if "pointer_vision" in CONNECTED_ROUTES:
        reg.register(CapabilityAdapter(
            route="pointer_vision",
            capabilities=(CAP_SCREEN_OBSERVE, CAP_POINTER_CLICK, CAP_KEYBOARD_TYPE),
            is_available_fn=pointer_vision_probe,
            description="smart_look + device_click координатный fallback.",
        ))

    return reg


__all__ = [
    # capabilities
    "CAP_FILE_READ", "CAP_FILE_WRITE", "CAP_FILE_EDIT_BY_ANCHOR",
    "CAP_DOM_QUERY", "CAP_DOM_CLICK", "CAP_DOM_TYPE", "CAP_DOM_NAVIGATE",
    "CAP_UI_INSPECT", "CAP_MENU_INVOKE", "CAP_FOCUS_WINDOW",
    "CAP_SCREEN_OBSERVE", "CAP_POINTER_CLICK", "CAP_KEYBOARD_TYPE",
    "ALL_CAPABILITIES", "CAPABILITY_TO_ROUTE",
    # adapter / registry
    "CapabilityAdapter", "CapabilityRegistry",
    "build_default_registry",
]
