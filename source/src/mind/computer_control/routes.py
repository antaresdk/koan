"""CC Phase 9 — Structured routes + единая blocker taxonomy.

Канонический policy-слой для browser DOM / Playwright visual fallback /
Satellite accessibility. Назначение:

- описать **structured routes** как комбинацию `(name, base_route, device_id,
  capabilities, availability_probe)`;
- собрать единую blocker-таксономию для browser/satellite/desktop;
- предоставить `RoutePolicy.select()` и `.fallback_chain()` для runtime,
  чтобы DOM-доступная страница не уходила на pointer_vision, и наоборот —
  при недоступном DOM стек автоматически предлагал Playwright visual;
- поддержать **cross-device routing**: один и тот же capability
  (например `dom_click`) может ехать через `browser_dom@self` или
  `satellite_accessibility@<device_id>`.

Чистый pure-policy слой: ничего не исполняет, только выбирает route.
Все актуаторы (web_browser, satellite_*) подключаются через DI-probes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from . import ActionSpec
from .route_selector import CONNECTED_ROUTES, ROUTE_LEVELS

# ════════════════════════════════════════════════════════════════════
#  Канонические имена structured routes
# ════════════════════════════════════════════════════════════════════

ROUTE_BROWSER_DOM = "browser_dom"
ROUTE_BROWSER_VISUAL = "browser_visual"
ROUTE_SATELLITE_ACCESSIBILITY = "satellite_accessibility"
ROUTE_SATELLITE_VISUAL = "satellite_visual"
ROUTE_HOST_FILESYSTEM = "filesystem"
ROUTE_HOST_ACCESSIBILITY = "accessibility"
ROUTE_HOST_POINTER = "pointer_vision"

# Phase 9 mapping: structured route → базовый ROUTE_LEVELS-уровень.
# Используется для совместимости с существующим runtime/registry.
STRUCTURED_TO_BASE: dict[str, str] = {
    ROUTE_BROWSER_DOM: "browser_dom",
    ROUTE_BROWSER_VISUAL: "pointer_vision",
    ROUTE_SATELLITE_ACCESSIBILITY: "accessibility",
    ROUTE_SATELLITE_VISUAL: "pointer_vision",
    ROUTE_HOST_FILESYSTEM: "filesystem",
    ROUTE_HOST_ACCESSIBILITY: "accessibility",
    ROUTE_HOST_POINTER: "pointer_vision",
}

# ════════════════════════════════════════════════════════════════════
#  Единая blocker-таксономия
# ════════════════════════════════════════════════════════════════════

BLOCKER_AUTH = "auth_required"
BLOCKER_CAPTCHA = "captcha_required"
BLOCKER_CONFIRM = "confirm_dialog"
BLOCKER_MODAL = "accessibility_modal"
BLOCKER_PAYWALL = "paywall"
BLOCKER_RATE_LIMIT = "rate_limit"
BLOCKER_PERMISSION = "permission_required"
BLOCKER_NETWORK = "network_unavailable"

ALL_BLOCKERS: frozenset[str] = frozenset({
    BLOCKER_AUTH, BLOCKER_CAPTCHA, BLOCKER_CONFIRM, BLOCKER_MODAL,
    BLOCKER_PAYWALL, BLOCKER_RATE_LIMIT, BLOCKER_PERMISSION, BLOCKER_NETWORK,
})

# Какие blocker'ы требуют участия пользователя (пробрасываются в attention_required).
USER_ATTENTION_BLOCKERS: frozenset[str] = frozenset({
    BLOCKER_AUTH, BLOCKER_CAPTCHA, BLOCKER_PAYWALL, BLOCKER_PERMISSION,
})


def classify_blocker(text: str) -> Optional[str]:
    """Грубая классификация blocker'а по ключевым словам в title/label.

    Возвращает blocker-ключ (см. ALL_BLOCKERS) или None.
    """
    if not text:
        return None
    low = text.lower()
    if "captcha" in low or "капча" in low:
        return BLOCKER_CAPTCHA
    if any(k in low for k in ("sign in", "log in", "вход", "войдите", "авториз")):
        return BLOCKER_AUTH
    if any(k in low for k in ("paywall", "subscribe", "подписк", "платная подписка")):
        return BLOCKER_PAYWALL
    if any(k in low for k in ("rate limit", "too many requests", "429")):
        return BLOCKER_RATE_LIMIT
    if any(k in low for k in ("permission", "разреш")):
        return BLOCKER_PERMISSION
    if any(k in low for k in ("offline", "нет соединения", "no connection")):
        return BLOCKER_NETWORK
    if any(k in low for k in ("confirm", "подтвердите", "are you sure", "вы уверены")):
        return BLOCKER_CONFIRM
    if "modal" in low:
        return BLOCKER_MODAL
    return None


# ════════════════════════════════════════════════════════════════════
#  StructuredRoute + RoutePolicy
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class StructuredRoute:
    """Каноническое описание route в Phase 9.

    Поля:
        name              — уникальное имя (`browser_dom`, `browser_visual`,
                            `satellite_accessibility`, ...).
        base_route        — соответствующий ROUTE_LEVELS-уровень для совместимости
                            с CapabilityRegistry / runtime backends.
        capabilities      — какие capability этот route обслуживает.
        device_id         — `"self"` для локального хоста, иначе satellite_id.
        is_available_fn   — DI-probe `(ActionSpec) -> bool`. None → считаем
                            доступным, если base_route ∈ CONNECTED_ROUTES.
        priority          — сортировка внутри одного capability (меньше = выше).
        description       — для журналов.
    """
    name: str
    base_route: str
    capabilities: tuple[str, ...] = ()
    device_id: str = "self"
    is_available_fn: Optional[Callable[[ActionSpec], bool]] = None
    priority: int = 50
    description: str = ""

    def __post_init__(self) -> None:
        if self.base_route not in ROUTE_LEVELS:
            raise ValueError(f"base_route '{self.base_route}' ∉ ROUTE_LEVELS")
        if not self.name:
            raise ValueError("StructuredRoute.name must be non-empty")

    def is_available(self, action: ActionSpec) -> bool:
        if self.is_available_fn is None:
            return self.base_route in CONNECTED_ROUTES
        try:
            return bool(self.is_available_fn(action))
        except Exception:
            return False


@dataclass(frozen=True, slots=True)
class RouteSelection:
    """Результат RoutePolicy.select(): победивший route + причина."""
    route: Optional[StructuredRoute]
    reason: str = ""
    fallback_chain: tuple[StructuredRoute, ...] = field(default_factory=tuple)


def _capability_match(route: StructuredRoute, capability: str) -> bool:
    return not route.capabilities or capability in route.capabilities


def _device_match(route: StructuredRoute, target_device_id: str) -> bool:
    """`target_device_id`==""  → любой; иначе должен совпадать."""
    if not target_device_id:
        return True
    return route.device_id == target_device_id


class RoutePolicy:
    """Pure policy для выбора structured route под ActionSpec.

    Использование:
        policy = RoutePolicy([dom_route, visual_route, satellite_route])
        selection = policy.select(action)
        if selection.route is not None:
            runtime.step(action, route_hint=selection.route.base_route)
    """

    def __init__(self, routes: Iterable[StructuredRoute]) -> None:
        self._routes: tuple[StructuredRoute, ...] = tuple(routes)
        seen: set[str] = set()
        for r in self._routes:
            if r.name in seen:
                raise ValueError(f"Duplicate route name: {r.name}")
            seen.add(r.name)

    @property
    def routes(self) -> tuple[StructuredRoute, ...]:
        return self._routes

    def candidates(
        self,
        action: ActionSpec,
        *,
        target_device_id: str = "",
    ) -> tuple[StructuredRoute, ...]:
        """Все routes, подходящие под capability+device, в порядке priority."""
        cap = action.capability
        matched = [
            r for r in self._routes
            if _capability_match(r, cap) and _device_match(r, target_device_id)
        ]
        # Стабильная сортировка: сначала priority, потом исходный порядок.
        matched.sort(key=lambda r: (r.priority, self._routes.index(r)))
        return tuple(matched)

    def fallback_chain(
        self,
        action: ActionSpec,
        *,
        target_device_id: str = "",
        hint: str = "",
    ) -> tuple[StructuredRoute, ...]:
        """Цепочка route'ов в порядке предпочтения: hint, потом по priority."""
        cands = list(self.candidates(action, target_device_id=target_device_id))
        if hint:
            head = next((r for r in cands if r.name == hint), None)
            if head is not None:
                cands.remove(head)
                cands.insert(0, head)
        return tuple(cands)

    def select(
        self,
        action: ActionSpec,
        *,
        target_device_id: str = "",
        hint: str = "",
    ) -> RouteSelection:
        chain = self.fallback_chain(
            action, target_device_id=target_device_id, hint=hint,
        )
        if not chain:
            return RouteSelection(
                route=None,
                reason="no_route_for_capability",
                fallback_chain=(),
            )
        for route in chain:
            if route.is_available(action):
                return RouteSelection(
                    route=route,
                    reason="route_available" if not hint or route.name != hint
                    else "hint_available",
                    fallback_chain=chain,
                )
        return RouteSelection(
            route=None,
            reason="no_available_route",
            fallback_chain=chain,
        )


# ════════════════════════════════════════════════════════════════════
#  Готовые билдеры для standard set
# ════════════════════════════════════════════════════════════════════


def build_browser_routes(
    *,
    dom_available_fn: Optional[Callable[[ActionSpec], bool]] = None,
    visual_available_fn: Optional[Callable[[ActionSpec], bool]] = None,
) -> tuple[StructuredRoute, StructuredRoute]:
    """Стандартная пара: structured DOM + Playwright visual fallback."""
    dom = StructuredRoute(
        name=ROUTE_BROWSER_DOM,
        base_route="browser_dom",
        capabilities=("dom_click", "dom_type", "dom_query", "dom_navigate"),
        is_available_fn=dom_available_fn,
        priority=10,
        description="Structured DOM-backed browser actions",
    )
    visual = StructuredRoute(
        name=ROUTE_BROWSER_VISUAL,
        base_route="pointer_vision",
        capabilities=("dom_click", "dom_type", "dom_navigate",
                      "pointer_click", "screen_observe"),
        is_available_fn=visual_available_fn,
        priority=80,
        description="Playwright visual fallback (clicks by coordinate)",
    )
    return dom, visual


def build_satellite_route(
    *,
    device_id: str,
    available_fn: Optional[Callable[[ActionSpec], bool]] = None,
) -> StructuredRoute:
    """Satellite accessibility action path (cross-device structured route)."""
    if not device_id or device_id == "self":
        raise ValueError("Satellite route requires non-self device_id")
    return StructuredRoute(
        name=f"{ROUTE_SATELLITE_ACCESSIBILITY}@{device_id}",
        base_route="accessibility",
        capabilities=("ui_inspect", "menu_invoke", "focus_window",
                      "dom_click", "pointer_click", "keyboard_type"),
        device_id=device_id,
        is_available_fn=available_fn,
        priority=20,
        description=f"Satellite accessibility ({device_id})",
    )


def selection_to_record(selection: RouteSelection) -> dict[str, object]:
    """Сериализация RouteSelection для журналов/SSE."""
    return {
        "route": selection.route.name if selection.route else None,
        "base_route": selection.route.base_route if selection.route else None,
        "device_id": selection.route.device_id if selection.route else None,
        "reason": selection.reason,
        "fallback_chain": [r.name for r in selection.fallback_chain],
    }


__all__ = [
    # routes
    "ROUTE_BROWSER_DOM", "ROUTE_BROWSER_VISUAL",
    "ROUTE_SATELLITE_ACCESSIBILITY", "ROUTE_SATELLITE_VISUAL",
    "ROUTE_HOST_FILESYSTEM", "ROUTE_HOST_ACCESSIBILITY", "ROUTE_HOST_POINTER",
    "STRUCTURED_TO_BASE",
    # blockers
    "BLOCKER_AUTH", "BLOCKER_CAPTCHA", "BLOCKER_CONFIRM", "BLOCKER_MODAL",
    "BLOCKER_PAYWALL", "BLOCKER_RATE_LIMIT", "BLOCKER_PERMISSION",
    "BLOCKER_NETWORK", "ALL_BLOCKERS", "USER_ATTENTION_BLOCKERS",
    "classify_blocker",
    # policy
    "StructuredRoute", "RouteSelection", "RoutePolicy",
    "build_browser_routes", "build_satellite_route",
    "selection_to_record",
]
