"""Phase 1.4 — лестница маршрутов (route selector).

Пять уровней: filesystem → browser_dom → accessibility → pointer_vision → llm_navigate.
Phase 1: реально подключены filesystem, browser_dom, pointer_vision.
Phase 7: добавлен accessibility (OS accessibility API через
`active_window_get` / `smart_look` для filesystem-aware редакторов).

Селектор НЕ исполняет действие. Он только решает, через какой backend идти.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import ActionSpec

if TYPE_CHECKING:
    from .affordances import Affordance, RankedRoute
    from .capabilities import CapabilityRegistry

# Иерархия предпочтений: сначала самый дешёвый и надёжный.
ROUTE_LEVELS: tuple[str, ...] = (
    "filesystem",      # прямая работа с файлами (open, read, write)
    "browser_dom",     # selector-based действия через playwright/CDP
    "accessibility",   # OS accessibility API (Phase 7: connected)
    "pointer_vision",  # клик по координатам + vision verify
    "llm_navigate",    # LLM рассуждает над скриншотом (Phase 1: not connected)
)

# Какие маршруты реально подключены.
CONNECTED_ROUTES: frozenset[str] = frozenset({
    "filesystem", "browser_dom", "accessibility", "pointer_vision",
})

# Phase 7: capability/target hints, идущие через accessibility.
ACCESSIBILITY_CAPABILITIES: frozenset[str] = frozenset({
    "ui_inspect", "menu_invoke", "focus_window",
})


def select_route(action: ActionSpec, *, hint: str | None = None) -> str:
    """Выбрать backend для исполнения действия.

    Правила:
    - hint всегда побеждает, если он connected;
    - file_path в target → filesystem;
    - capability=navigate или target.kind=browser → browser_dom;
    - capability в ACCESSIBILITY_CAPABILITIES или target.kind=os_window → accessibility;
    - иначе fallback pointer_vision.
    """
    if hint and hint in CONNECTED_ROUTES:
        return hint

    target = action.target or {}
    if "file_path" in target or target.get("kind") == "file":
        return "filesystem"

    if action.capability == "navigate" or target.get("kind") == "browser":
        return "browser_dom"

    if action.capability in ACCESSIBILITY_CAPABILITIES or target.get("kind") == "os_window":
        return "accessibility"

    return "pointer_vision"


def rank_routes_for_affordance(
    affordance: "Affordance",
    *,
    registry: "CapabilityRegistry | None" = None,
) -> tuple["RankedRoute", ...]:
    """Phase 5 helper: ранжировать маршруты для affordance через общую policy."""
    from .affordances import RouteRanker

    return RouteRanker(registry).rank(affordance)


def select_route_for_affordance(
    affordance: "Affordance",
    *,
    registry: "CapabilityRegistry | None" = None,
    hint: str | None = None,
) -> str | None:
    """Phase 5 helper: выбрать лучший route для affordance.

    `hint` сохраняет поведение старого селектора: если пользователь/вызвавший
    слой уже знает нужный connected route, он побеждает.
    """
    if hint and hint in CONNECTED_ROUTES:
        return hint
    from .affordances import RouteRanker

    return RouteRanker(registry).best_route(affordance)


__all__ = [
    "ROUTE_LEVELS",
    "CONNECTED_ROUTES",
    "ACCESSIBILITY_CAPABILITIES",
    "select_route",
    "rank_routes_for_affordance",
    "select_route_for_affordance",
]
