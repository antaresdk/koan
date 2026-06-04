"""CC Phase 5 — Affordances + RouteSelector v1.

Из `SurfaceState` (Phase 4 estimator) строим `Affordance` — описание того,
что вообще можно сделать на текущей поверхности. `RouteRanker` ранжирует
маршруты для каждой affordance по лестнице:

    structured  (filesystem / browser_dom)
        ↓
    hotkey      (accessibility — menu_invoke, focus_window)
        ↓
    pointer     (pointer_vision — клик по координатам + vision verify)
        ↓
    last-resort (llm_navigate)

Слой **observe-only**: ничего не исполняет, только описывает варианты.
Зависит от `capabilities.CapabilityRegistry` (Phase 2) и `SurfaceState` (Phase 4).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import SurfaceState
from .capabilities import (
    CAP_DOM_CLICK,
    CAP_DOM_NAVIGATE,
    CAP_DOM_QUERY,
    CAP_DOM_TYPE,
    CAP_FILE_EDIT_BY_ANCHOR,
    CAP_FILE_READ,
    CAP_FILE_WRITE,
    CAP_FOCUS_WINDOW,
    CAP_KEYBOARD_TYPE,
    CAP_MENU_INVOKE,
    CAP_POINTER_CLICK,
    CAP_SCREEN_OBSERVE,
    CAP_UI_INSPECT,
    CapabilityRegistry,
)
from .estimator import (
    SURFACE_BROWSER,
    SURFACE_DIALOG,
    SURFACE_EDITOR,
    SURFACE_HOST_DESKTOP,
    SURFACE_SHELL,
)
from .route_selector import ROUTE_LEVELS

# ════════════════════════════════════════════════════════════════════
#  Категории маршрутов (для ранжирования)
# ════════════════════════════════════════════════════════════════════

ROUTE_CATEGORY_STRUCTURED = "structured"
ROUTE_CATEGORY_HOTKEY = "hotkey"
ROUTE_CATEGORY_POINTER = "pointer"
ROUTE_CATEGORY_LLM = "llm"

ROUTE_TO_CATEGORY: dict[str, str] = {
    "filesystem": ROUTE_CATEGORY_STRUCTURED,
    "browser_dom": ROUTE_CATEGORY_STRUCTURED,
    "accessibility": ROUTE_CATEGORY_HOTKEY,
    "pointer_vision": ROUTE_CATEGORY_POINTER,
    "llm_navigate": ROUTE_CATEGORY_LLM,
}

# Порядок категорий (cheaper first).
CATEGORY_ORDER: tuple[str, ...] = (
    ROUTE_CATEGORY_STRUCTURED,
    ROUTE_CATEGORY_HOTKEY,
    ROUTE_CATEGORY_POINTER,
    ROUTE_CATEGORY_LLM,
)

# ════════════════════════════════════════════════════════════════════
#  Affordance
# ════════════════════════════════════════════════════════════════════

# Тип affordance — краткое имя действия.
AFFORDANCE_DOM_CLICK = "dom_click"
AFFORDANCE_DOM_TYPE = "dom_type"
AFFORDANCE_DOM_NAVIGATE = "dom_navigate"
AFFORDANCE_FILE_EDIT = "file_edit_by_anchor"
AFFORDANCE_FILE_READ = "file_read"
AFFORDANCE_FILE_WRITE = "file_write"
AFFORDANCE_MENU_INVOKE = "menu_invoke"
AFFORDANCE_FOCUS_WINDOW = "focus_window"
AFFORDANCE_UI_INSPECT = "ui_inspect"
AFFORDANCE_POINTER_CLICK = "pointer_click"
AFFORDANCE_KEYBOARD_TYPE = "keyboard_type"
AFFORDANCE_SCREEN_OBSERVE = "screen_observe"


@dataclass(frozen=True, slots=True)
class Affordance:
    """Один способ что-то сделать на текущей поверхности.

    Поля:
        name              — короткое имя (AFFORDANCE_*).
        capability        — требуемый capability (CAP_*).
        target            — описание объекта действия (button, file, url ...).
        payload           — параметры выполнения.
        route_preferences — упорядоченный список предпочтительных маршрутов
                            (от наиболее предпочтительного к запасному).
        confidence        — 0..1, насколько уверен экстрактор.
        label             — человекочитаемый ярлык для UI/логов.
    """
    name: str
    capability: str
    target: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    route_preferences: tuple[str, ...] = ()
    confidence: float = 0.5
    label: str = ""


# ════════════════════════════════════════════════════════════════════
#  AffordanceExtractor
# ════════════════════════════════════════════════════════════════════


def _routes_for_capability(cap: str) -> tuple[str, ...]:
    """Дефолтный preference-список маршрутов для capability.

    Идём по CATEGORY_ORDER, на каждом уровне берём роуты, способные
    реализовать capability (по нашей политике).
    """
    pref: list[str] = []
    # structured
    if cap in (CAP_FILE_READ, CAP_FILE_WRITE, CAP_FILE_EDIT_BY_ANCHOR):
        pref.append("filesystem")
    if cap in (CAP_DOM_QUERY, CAP_DOM_CLICK, CAP_DOM_TYPE, CAP_DOM_NAVIGATE):
        pref.append("browser_dom")
    # hotkey / accessibility
    if cap in (CAP_UI_INSPECT, CAP_MENU_INVOKE, CAP_FOCUS_WINDOW):
        pref.append("accessibility")
    # pointer/vision fallback для большинства "physical" действий
    if cap in (CAP_DOM_CLICK, CAP_MENU_INVOKE, CAP_POINTER_CLICK):
        if "pointer_vision" not in pref:
            pref.append("pointer_vision")
    if cap == CAP_SCREEN_OBSERVE:
        pref.append("pointer_vision")
    if cap in (CAP_DOM_TYPE, CAP_KEYBOARD_TYPE):
        if "pointer_vision" not in pref:
            pref.append("pointer_vision")
    return tuple(pref)


def _route_capability_candidates(route: str, capability: str) -> tuple[str, ...]:
    """Какие canonical capabilities считаем совместимыми на данном route.

    RouteRanker работает на уровне affordance policy, а registry — на уровне
    atomic capability. Для fallback это не всегда одно и то же:

    - `dom_click` может быть исполнен как `pointer_click` через vision route;
    - `dom_type` может деградировать в `keyboard_type`;
    - `menu_invoke` на pointer route означает "кликни по найденному пункту".
    """
    if route == "pointer_vision":
        if capability == CAP_DOM_CLICK:
            return (CAP_POINTER_CLICK, CAP_SCREEN_OBSERVE)
        if capability == CAP_DOM_TYPE:
            return (CAP_KEYBOARD_TYPE, CAP_POINTER_CLICK)
        if capability == CAP_MENU_INVOKE:
            return (CAP_POINTER_CLICK, CAP_SCREEN_OBSERVE)
    return (capability,)


class AffordanceExtractor:
    """Из SurfaceState достать список Affordance (без побочных эффектов)."""

    def extract(self, state: SurfaceState) -> tuple[Affordance, ...]:
        kind = state.kind or ""
        extra = dict(state.extra or {})
        out: list[Affordance] = []

        # Универсально: focus_window если есть app_id / window_id.
        app_id = extra.get("app_id", "") or ""
        if app_id:
            out.append(Affordance(
                name=AFFORDANCE_FOCUS_WINDOW,
                capability=CAP_FOCUS_WINDOW,
                target={"app_id": app_id, "title": state.title},
                route_preferences=_routes_for_capability(CAP_FOCUS_WINDOW),
                confidence=0.7,
                label=f"Фокус на {app_id or state.title}".strip(),
            ))

        if kind == SURFACE_EDITOR:
            out.append(Affordance(
                name=AFFORDANCE_FILE_EDIT,
                capability=CAP_FILE_EDIT_BY_ANCHOR,
                target={"app_id": app_id},
                route_preferences=_routes_for_capability(CAP_FILE_EDIT_BY_ANCHOR),
                confidence=0.8,
                label="Редактировать файл по якорю",
            ))
            out.append(Affordance(
                name=AFFORDANCE_FILE_READ,
                capability=CAP_FILE_READ,
                target={"app_id": app_id},
                route_preferences=_routes_for_capability(CAP_FILE_READ),
                confidence=0.85,
                label="Прочитать файл",
            ))

        if kind == SURFACE_BROWSER:
            url = extra.get("url", "") or ""
            primary_buttons = tuple(extra.get("primary_buttons", ()) or ())
            # navigate
            out.append(Affordance(
                name=AFFORDANCE_DOM_NAVIGATE,
                capability=CAP_DOM_NAVIGATE,
                target={"url": url},
                route_preferences=_routes_for_capability(CAP_DOM_NAVIGATE),
                confidence=0.8 if url else 0.5,
                label=f"Открыть URL: {url}" if url else "Перейти по URL",
            ))
            # click для каждой primary_button
            for btn in primary_buttons:
                out.append(Affordance(
                    name=AFFORDANCE_DOM_CLICK,
                    capability=CAP_DOM_CLICK,
                    target={"text": btn},
                    route_preferences=_routes_for_capability(CAP_DOM_CLICK),
                    confidence=0.75,
                    label=f"Нажать «{btn}»",
                ))
            # type если есть focused input
            if extra.get("selection_state") or "dom_type" in (extra.get("primary_actions") or ()):
                out.append(Affordance(
                    name=AFFORDANCE_DOM_TYPE,
                    capability=CAP_DOM_TYPE,
                    target={"url": url},
                    route_preferences=_routes_for_capability(CAP_DOM_TYPE),
                    confidence=0.7,
                    label="Ввести текст",
                ))

        if kind == SURFACE_DIALOG:
            menu_items = tuple(extra.get("menu_items", ()) or ())
            for item in menu_items:
                out.append(Affordance(
                    name=AFFORDANCE_MENU_INVOKE,
                    capability=CAP_MENU_INVOKE,
                    target={"item": item},
                    route_preferences=_routes_for_capability(CAP_MENU_INVOKE),
                    confidence=0.85,
                    label=f"Выбрать «{item}»",
                ))
            if not menu_items:
                # хотя бы UI inspect для разбора диалога
                out.append(Affordance(
                    name=AFFORDANCE_UI_INSPECT,
                    capability=CAP_UI_INSPECT,
                    target={"app_id": app_id},
                    route_preferences=_routes_for_capability(CAP_UI_INSPECT),
                    confidence=0.6,
                    label="Изучить диалог",
                ))

        if kind in (SURFACE_HOST_DESKTOP, SURFACE_SHELL):
            out.append(Affordance(
                name=AFFORDANCE_SCREEN_OBSERVE,
                capability=CAP_SCREEN_OBSERVE,
                target={},
                route_preferences=_routes_for_capability(CAP_SCREEN_OBSERVE),
                confidence=0.5,
                label="Сделать скриншот",
            ))

        return tuple(out)


# ════════════════════════════════════════════════════════════════════
#  RouteRanker v1
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class RankedRoute:
    """Маршрут после ранжирования — с категорией и причиной отбора."""
    route: str
    category: str
    available: bool
    rank: int  # меньше = лучше
    reason: str = ""


class RouteRanker:
    """Ранжирует маршруты affordance, учитывая доступность через registry.

    Алгоритм:
      1. Берём `affordance.route_preferences` (если пусто — fallback по capability).
      2. Дополняем недостающими маршрутами того же уровня по lestnice.
      3. Для каждого маршрута проверяем доступность через registry
         (если передан) — недоступные опускаем в конец, но не выкидываем
         (они полезны для отчётов "почему не сработало").
      4. Внутри одной категории сохраняем исходный порядок preferences.
    """

    def __init__(self, registry: Optional[CapabilityRegistry] = None):
        self._registry = registry

    def rank(self, affordance: Affordance) -> tuple[RankedRoute, ...]:
        prefs = list(affordance.route_preferences)
        if not prefs:
            prefs = list(_routes_for_capability(affordance.capability))

        # Уберём дубли, сохранив порядок.
        seen: set[str] = set()
        ordered: list[str] = []
        for r in prefs:
            if r in seen or r not in ROUTE_LEVELS:
                continue
            seen.add(r)
            ordered.append(r)

        # Доступность.
        cap = affordance.capability
        registry = self._registry

        def _is_available(route: str) -> bool:
            if registry is None:
                return True
            candidates = _route_capability_candidates(route, cap)
            for adapter in registry.all_adapters():
                if adapter.route != route:
                    continue
                if any(candidate in adapter.capabilities for candidate in candidates) and adapter.is_available():
                    return True
            return False

        # Сортируем по (available DESC, category_order ASC, original index).
        def _sort_key(item: tuple[int, str]) -> tuple[int, int, int]:
            idx, route = item
            cat = ROUTE_TO_CATEGORY.get(route, ROUTE_CATEGORY_LLM)
            cat_idx = CATEGORY_ORDER.index(cat) if cat in CATEGORY_ORDER else len(CATEGORY_ORDER)
            avail_key = 0 if _is_available(route) else 1
            return (avail_key, cat_idx, idx)

        sorted_routes = sorted(enumerate(ordered), key=_sort_key)
        out: list[RankedRoute] = []
        for rank_idx, (_, route) in enumerate(sorted_routes):
            avail = _is_available(route)
            cat = ROUTE_TO_CATEGORY.get(route, ROUTE_CATEGORY_LLM)
            reason = "" if avail else "capability_unavailable_on_route"
            out.append(RankedRoute(
                route=route,
                category=cat,
                available=avail,
                rank=rank_idx,
                reason=reason,
            ))
        return tuple(out)

    def best_route(self, affordance: Affordance) -> Optional[str]:
        """Лучший доступный маршрут или None, если ничего не доступно."""
        for r in self.rank(affordance):
            if r.available:
                return r.route
        return None


# ════════════════════════════════════════════════════════════════════
#  Public helpers
# ════════════════════════════════════════════════════════════════════


def affordance_to_record(a: Affordance) -> dict[str, Any]:
    """Сериализация affordance в plain dict (для журналов/SSE)."""
    return {
        "name": a.name,
        "capability": a.capability,
        "target": dict(a.target),
        "payload": dict(a.payload),
        "route_preferences": list(a.route_preferences),
        "confidence": float(a.confidence),
        "label": a.label,
    }


def ranked_route_to_record(r: RankedRoute) -> dict[str, Any]:
    return {
        "route": r.route,
        "category": r.category,
        "available": bool(r.available),
        "rank": int(r.rank),
        "reason": r.reason,
    }


__all__ = [
    "ROUTE_CATEGORY_STRUCTURED",
    "ROUTE_CATEGORY_HOTKEY",
    "ROUTE_CATEGORY_POINTER",
    "ROUTE_CATEGORY_LLM",
    "ROUTE_TO_CATEGORY",
    "CATEGORY_ORDER",
    "AFFORDANCE_DOM_CLICK",
    "AFFORDANCE_DOM_TYPE",
    "AFFORDANCE_DOM_NAVIGATE",
    "AFFORDANCE_FILE_EDIT",
    "AFFORDANCE_FILE_READ",
    "AFFORDANCE_FILE_WRITE",
    "AFFORDANCE_MENU_INVOKE",
    "AFFORDANCE_FOCUS_WINDOW",
    "AFFORDANCE_UI_INSPECT",
    "AFFORDANCE_POINTER_CLICK",
    "AFFORDANCE_KEYBOARD_TYPE",
    "AFFORDANCE_SCREEN_OBSERVE",
    "Affordance",
    "AffordanceExtractor",
    "RankedRoute",
    "RouteRanker",
    "affordance_to_record",
    "ranked_route_to_record",
]
