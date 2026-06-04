"""CC Phase 12 — Desktop accessibility backend.

Структурный adapter для host-side accessibility tree. Назначение:

- предоставить **structured affordances** с десктопа (без screenshot+input);
- интегрировать host accessibility как полноценный `StructuredRoute`
  с приоритетом выше browser_visual / pointer_vision;
- остаться **observe-only**: модуль не порождает дочерних процессов,
  не использует Win32 / pywinauto / uiautomation на module level. Все
  обращения к ОС инкапсулированы в DI-callables (`tree_probe_fn`,
  `focus_probe_fn`, `invoke_probe_fn`), которые передаются извне.

Production-обёртки (pywinauto / uiautomation / AT-SPI / NSAccessibility)
живут в отдельных _host_accessibility_<platform>.py модулях и подключаются
через feature-flag в Phase 13.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import ActionSpec
from .routes import (
    ROUTE_HOST_ACCESSIBILITY,
    StructuredRoute,
)

# ════════════════════════════════════════════════════════════════════
#  Канонические роли host accessibility tree
# ════════════════════════════════════════════════════════════════════

ROLE_BUTTON = "button"
ROLE_MENU_ITEM = "menu_item"
ROLE_TEXT_INPUT = "text_input"
ROLE_LIST_ITEM = "list_item"
ROLE_CHECK_BOX = "check_box"
ROLE_TAB = "tab"
ROLE_LINK = "link"
ROLE_WINDOW = "window"
ROLE_DOCUMENT = "document"

ALL_ROLES: frozenset[str] = frozenset({
    ROLE_BUTTON, ROLE_MENU_ITEM, ROLE_TEXT_INPUT, ROLE_LIST_ITEM,
    ROLE_CHECK_BOX, ROLE_TAB, ROLE_LINK, ROLE_WINDOW, ROLE_DOCUMENT,
})

# Маппинг role → capability для RouteRanker.
ROLE_TO_CAPABILITY: dict[str, str] = {
    ROLE_BUTTON: "dom_click",
    ROLE_MENU_ITEM: "menu_invoke",
    ROLE_TEXT_INPUT: "keyboard_type",
    ROLE_LIST_ITEM: "dom_click",
    ROLE_CHECK_BOX: "dom_click",
    ROLE_TAB: "dom_click",
    ROLE_LINK: "dom_click",
    ROLE_WINDOW: "focus_window",
    ROLE_DOCUMENT: "ui_inspect",
}

# Capabilities, которые обслуживает host accessibility route.
HOST_ACCESSIBILITY_CAPABILITIES: tuple[str, ...] = (
    "ui_inspect", "menu_invoke", "focus_window",
    "dom_click", "keyboard_type",
)


# ════════════════════════════════════════════════════════════════════
#  Структурные записи
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class HostAffordance:
    """Одна structured affordance с host accessibility tree.

    Поля:
        role         — каноническая роль (см. ALL_ROLES).
        label        — accessible name / title элемента.
        capability   — какую CC-capability он обслуживает.
        surface_id   — стабильный id элемента в дереве (например
                       `<app>:<window>:<automation_id>`).
        attributes   — доп. флаги (`enabled`, `visible`, `automation_id`,
                       `keyboard_shortcut`, ...). НЕ содержит сырых координат.
    """
    role: str
    label: str
    capability: str
    surface_id: str
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HostAccessibilitySnapshot:
    """Снимок host accessibility состояния для одного окна."""
    window_id: str
    app_id: str
    affordances: tuple[HostAffordance, ...] = ()
    focused_surface_id: str = ""
    probe_error: str = ""


@dataclass(frozen=True, slots=True)
class HostInvokeResult:
    """Результат попытки вызова action через host accessibility."""
    success: bool
    reason: str = ""
    surface_id: str = ""


# ════════════════════════════════════════════════════════════════════
#  Adapter: tree probe → snapshot → affordances
# ════════════════════════════════════════════════════════════════════


def _normalize_node(node: Any) -> dict[str, Any]:
    """Привести узел к dict (если probe вернул объект с атрибутами)."""
    if isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key in ("role", "label", "name", "automation_id", "enabled",
                "visible", "surface_id", "keyboard_shortcut", "children"):
        if hasattr(node, key):
            out[key] = getattr(node, key)
    return out


def _node_to_affordance(
    node: dict[str, Any],
    *,
    app_id: str,
    window_id: str,
) -> Optional[HostAffordance]:
    role = str(node.get("role", "")).lower()
    if role not in ALL_ROLES:
        return None
    capability = ROLE_TO_CAPABILITY.get(role)
    if capability is None:
        return None
    label = str(node.get("label") or node.get("name") or "")
    automation_id = str(node.get("automation_id", ""))
    surface_id = (
        str(node.get("surface_id"))
        if node.get("surface_id")
        else f"{app_id}:{window_id}:{automation_id or label[:48]}"
    )
    attrs: dict[str, Any] = {}
    for key in ("enabled", "visible", "automation_id", "keyboard_shortcut"):
        if key in node:
            attrs[key] = node[key]
    return HostAffordance(
        role=role,
        label=label,
        capability=capability,
        surface_id=surface_id,
        attributes=attrs,
    )


def _walk_tree(
    root: Any,
    *,
    app_id: str,
    window_id: str,
) -> list[HostAffordance]:
    """Обойти tree probe-результат и собрать список affordances."""
    out: list[HostAffordance] = []
    if root is None:
        return out
    stack: list[Any] = [root]
    seen: set[int] = set()
    while stack:
        node_raw = stack.pop()
        node_id = id(node_raw)
        if node_id in seen:
            continue
        seen.add(node_id)
        node = _normalize_node(node_raw)
        if not node:
            continue
        aff = _node_to_affordance(node, app_id=app_id, window_id=window_id)
        if aff is not None:
            out.append(aff)
        children = node.get("children") or ()
        if isinstance(children, (list, tuple)):
            stack.extend(reversed(list(children)))
    return out


def host_tree_to_snapshot(
    tree: Any,
    *,
    app_id: str,
    window_id: str,
    focused_surface_id: str = "",
    probe_error: str = "",
) -> HostAccessibilitySnapshot:
    """Pure-функция: structured tree → HostAccessibilitySnapshot."""
    affordances = tuple(
        _walk_tree(tree, app_id=app_id, window_id=window_id),
    )
    return HostAccessibilitySnapshot(
        window_id=window_id,
        app_id=app_id,
        affordances=affordances,
        focused_surface_id=focused_surface_id,
        probe_error=probe_error,
    )


# ════════════════════════════════════════════════════════════════════
#  HostAccessibilityProbe — DI-driven backend
# ════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class HostAccessibilityProbe:
    """Pure-policy backend поверх DI-callables.

    Все обращения к ОС инкапсулированы:

    - `focus_probe_fn() -> dict | None` — даёт `{app_id, window_id, surface_id}`.
    - `tree_probe_fn(window_id) -> Any` — возвращает structured tree
      (dict / object со свойствами `role`/`label`/`children`/...).
    - `invoke_probe_fn(surface_id, action) -> dict | None` — выполняет
      structured action (опционален; если None — probe только observe-only).

    Если probe-функция бросает исключение, оно ловится и попадает в
    `HostAccessibilitySnapshot.probe_error` без поднятия наверх.
    """
    focus_probe_fn: Optional[Callable[[], Optional[dict[str, Any]]]] = None
    tree_probe_fn: Optional[Callable[[str], Any]] = None
    invoke_probe_fn: Optional[
        Callable[[str, str], Optional[dict[str, Any]]]
    ] = None

    def get_focus(self) -> dict[str, Any]:
        if self.focus_probe_fn is None:
            return {}
        try:
            res = self.focus_probe_fn()
            return dict(res or {})
        except Exception as exc:  # noqa: BLE001
            return {"error": type(exc).__name__}

    def snapshot(self) -> HostAccessibilitySnapshot:
        focus = self.get_focus()
        app_id = str(focus.get("app_id", ""))
        window_id = str(focus.get("window_id", ""))
        focused_surface_id = str(focus.get("surface_id", ""))
        probe_error = str(focus.get("error", ""))
        if self.tree_probe_fn is None or not window_id:
            return HostAccessibilitySnapshot(
                window_id=window_id,
                app_id=app_id,
                affordances=(),
                focused_surface_id=focused_surface_id,
                probe_error=probe_error or (
                    "no_tree_probe" if self.tree_probe_fn is None
                    else "no_window_id"
                ),
            )
        try:
            tree = self.tree_probe_fn(window_id)
        except Exception as exc:  # noqa: BLE001
            return HostAccessibilitySnapshot(
                window_id=window_id,
                app_id=app_id,
                affordances=(),
                focused_surface_id=focused_surface_id,
                probe_error=f"tree_probe_failed:{type(exc).__name__}",
            )
        return host_tree_to_snapshot(
            tree,
            app_id=app_id,
            window_id=window_id,
            focused_surface_id=focused_surface_id,
            probe_error=probe_error,
        )

    def is_available(self, action: ActionSpec) -> bool:
        """Доступен ли host accessibility под данный action.

        Для совместимости с `StructuredRoute.is_available_fn`.
        """
        if self.tree_probe_fn is None or self.focus_probe_fn is None:
            return False
        snap = self.snapshot()
        if snap.probe_error and not snap.affordances:
            return False
        cap = action.capability
        if cap not in HOST_ACCESSIBILITY_CAPABILITIES:
            return False
        target = action.target or {}
        target_label = str(target.get("label") or target.get("name") or "")
        if not target_label:
            return bool(snap.affordances)
        for aff in snap.affordances:
            if aff.capability != cap:
                continue
            if (
                aff.label == target_label
                or aff.attributes.get("automation_id") == target_label
            ):
                return True
        return False

    def invoke(self, surface_id: str, action: str) -> HostInvokeResult:
        if self.invoke_probe_fn is None:
            return HostInvokeResult(
                success=False, reason="no_invoke_probe", surface_id=surface_id,
            )
        try:
            raw = self.invoke_probe_fn(surface_id, action)
        except Exception as exc:  # noqa: BLE001
            return HostInvokeResult(
                success=False,
                reason=f"invoke_failed:{type(exc).__name__}",
                surface_id=surface_id,
            )
        if raw is None:
            return HostInvokeResult(
                success=False, reason="no_result", surface_id=surface_id,
            )
        return HostInvokeResult(
            success=bool(raw.get("success")),
            reason=str(raw.get("reason", "")),
            surface_id=surface_id,
        )


# ════════════════════════════════════════════════════════════════════
#  StructuredRoute builder
# ════════════════════════════════════════════════════════════════════


def build_host_accessibility_route(
    *,
    probe: Optional[HostAccessibilityProbe] = None,
    available_fn: Optional[Callable[[ActionSpec], bool]] = None,
    priority: int = 15,
) -> StructuredRoute:
    """Собрать StructuredRoute для host accessibility.

    Приоритет 15 ставит host_accessibility ВЫШЕ browser_visual (80) и
    pointer_vision (default 50), но ниже browser_dom (10) — браузерный
    structured DOM остаётся самым предпочтительным для веб-страниц.

    `available_fn` побеждает `probe.is_available` если задан явно
    (полезно для тестов и feature-flag оверрайдов).
    """
    if available_fn is None and probe is not None:
        available_fn = probe.is_available
    return StructuredRoute(
        name=ROUTE_HOST_ACCESSIBILITY,
        base_route="accessibility",
        capabilities=HOST_ACCESSIBILITY_CAPABILITIES,
        device_id="self",
        is_available_fn=available_fn,
        priority=priority,
        description="Host desktop accessibility tree (structured affordances)",
    )


# ════════════════════════════════════════════════════════════════════
#  Сериализация
# ════════════════════════════════════════════════════════════════════


def affordance_to_record(aff: HostAffordance) -> dict[str, Any]:
    return {
        "role": aff.role,
        "label": aff.label,
        "capability": aff.capability,
        "surface_id": aff.surface_id,
        "attributes": dict(aff.attributes),
    }


def snapshot_to_record(snap: HostAccessibilitySnapshot) -> dict[str, Any]:
    return {
        "app_id": snap.app_id,
        "window_id": snap.window_id,
        "focused_surface_id": snap.focused_surface_id,
        "probe_error": snap.probe_error,
        "affordances": [affordance_to_record(a) for a in snap.affordances],
    }


__all__ = [
    # roles + capabilities
    "ROLE_BUTTON", "ROLE_MENU_ITEM", "ROLE_TEXT_INPUT", "ROLE_LIST_ITEM",
    "ROLE_CHECK_BOX", "ROLE_TAB", "ROLE_LINK", "ROLE_WINDOW", "ROLE_DOCUMENT",
    "ALL_ROLES", "ROLE_TO_CAPABILITY", "HOST_ACCESSIBILITY_CAPABILITIES",
    # records
    "HostAffordance", "HostAccessibilitySnapshot", "HostInvokeResult",
    # adapter + probe
    "host_tree_to_snapshot", "HostAccessibilityProbe",
    # builder + serialization
    "build_host_accessibility_route",
    "affordance_to_record", "snapshot_to_record",
]
