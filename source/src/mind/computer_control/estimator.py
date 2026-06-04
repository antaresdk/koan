"""Computer Control Phase 4 — SurfaceStateEstimator v1.

Собирает нормализованный `SurfaceState` из нескольких источников:
- active_window (host-state probe)
- structured browser state (опц., через инжектируемую функцию)
- accessibility tree (опц.)
- screen observation (smart_look — опц.)

Все источники инжектируются через DI: модуль не зависит от smart_look,
playwright и tools.os_tools напрямую. Это сохраняет observe-only контракт
и упрощает тесты.

`SurfaceState` (расширенный для Phase 4): см. `SurfaceState` в
`computer_control/__init__.py` — тут используется поле `extra` для всех
дополнительных Phase 4 атрибутов (surface_type, focus_owner, blockers,
primary_actions, selection_state, confidence).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from . import SurfaceState


# ── canonical surface_type ─────────────────────────────────────────


SURFACE_HOST_DESKTOP = "host_desktop"
SURFACE_EDITOR = "editor"
SURFACE_BROWSER = "browser"
SURFACE_SHELL = "shell"
SURFACE_DIALOG = "dialog"
SURFACE_UNKNOWN = "unknown"

KNOWN_SURFACE_TYPES: tuple[str, ...] = (
    SURFACE_HOST_DESKTOP, SURFACE_EDITOR, SURFACE_BROWSER,
    SURFACE_SHELL, SURFACE_DIALOG, SURFACE_UNKNOWN,
)


# Эвристики app_id → surface_type (lowercase substring match).
EDITOR_APP_HINTS: tuple[str, ...] = (
    "code", "vscode", "intellij", "pycharm", "webstorm", "rider",
    "neovim", "vim", "nvim", "sublime", "notepad++", "atom", "emacs",
)
BROWSER_APP_HINTS: tuple[str, ...] = (
    "chrome", "edge", "firefox", "brave", "opera", "safari", "chromium",
)
SHELL_APP_HINTS: tuple[str, ...] = (
    "powershell", "cmd", "terminal", "wezterm", "alacritty", "konsole",
    "iterm", "windows terminal",
)


# Известные blocker-классы (text-based heuristic поверх title/labels).
BLOCKER_KEYWORDS: tuple[str, ...] = (
    "modal", "save changes?", "unsaved", "confirm", "are you sure",
    "permission required", "сохранить изменения", "подтвердите", "вы уверены",
)


# ── input source contract ─────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class HostWindowSnapshot:
    """То, что обычно возвращает active_window probe."""
    window_id: str = ""
    app_id: str = ""        # process name, e.g. "Code.exe"
    title: str = ""
    pid: int = 0
    is_focused: bool = True


@dataclass(frozen=True, slots=True)
class BrowserSnapshot:
    """Минимальный structured DOM-state."""
    url: str = ""
    title: str = ""
    has_focused_input: bool = False
    selection_text: str = ""
    primary_buttons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AccessibilitySnapshot:
    """Минимальный accessibility-tree state."""
    focused_role: str = ""
    focused_label: str = ""
    has_modal: bool = False
    menu_items: tuple[str, ...] = ()


# ── helpers ────────────────────────────────────────────────────────


def _norm(s: str) -> str:
    return (s or "").strip().lower()


def detect_surface_type(app_id: str, title: str = "") -> str:
    """Heuristic surface_type из app_id (+ title как fallback).

    Pure: только substring-match, без I/O.
    """
    haystack = f"{_norm(app_id)} {_norm(title)}".strip()
    if not haystack:
        return SURFACE_UNKNOWN
    for hint in EDITOR_APP_HINTS:
        if hint in haystack:
            return SURFACE_EDITOR
    for hint in BROWSER_APP_HINTS:
        if hint in haystack:
            return SURFACE_BROWSER
    for hint in SHELL_APP_HINTS:
        if hint in haystack:
            return SURFACE_SHELL
    return SURFACE_HOST_DESKTOP


def detect_blockers(*, title: str = "", focused_label: str = "",
                    has_modal: bool = False) -> tuple[str, ...]:
    """Возвращает kortej blocker-имён, найденных в текстовых полях."""
    blockers: list[str] = []
    if has_modal:
        blockers.append("accessibility_modal")
    text = f"{_norm(title)} {_norm(focused_label)}"
    for kw in BLOCKER_KEYWORDS:
        if kw in text:
            blockers.append(f"keyword:{kw}")
    return tuple(blockers)


def compute_fingerprint(*parts: str) -> str:
    """Стабильный SHA-256 prefix (16 hex) от значимых частей surface."""
    h = hashlib.sha256()
    for p in parts:
        h.update((p or "").encode("utf-8", errors="ignore"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def estimate_confidence(*, has_window: bool, has_browser: bool,
                        has_accessibility: bool) -> float:
    """Грубая оценка уверенности модели surface.

    - 1 источник → 0.5
    - 2 источника → 0.75
    - 3 источника → 0.95
    - 0 источников → 0.0
    """
    n = sum((has_window, has_browser, has_accessibility))
    if n == 0:
        return 0.0
    if n == 1:
        return 0.5
    if n == 2:
        return 0.75
    return 0.95


# ── primary actions ──────────────────────────────────────────────


def _primary_actions_for(
    surface_type: str,
    *,
    browser: BrowserSnapshot | None,
    accessibility: AccessibilitySnapshot | None,
) -> tuple[str, ...]:
    """Какие действия канонически уместны на этом surface."""
    if surface_type == SURFACE_EDITOR:
        return ("focus_window", "file_edit_by_anchor", "save")
    if surface_type == SURFACE_BROWSER:
        actions: list[str] = ["focus_window", "dom_navigate"]
        if browser and browser.has_focused_input:
            actions.append("dom_type")
        if browser and browser.primary_buttons:
            actions.append("dom_click")
        return tuple(actions)
    if surface_type == SURFACE_SHELL:
        return ("focus_window", "keyboard_type")
    if surface_type == SURFACE_DIALOG:
        actions2: list[str] = ["focus_window"]
        if accessibility and accessibility.menu_items:
            actions2.append("menu_invoke")
        return tuple(actions2)
    return ("focus_window", "screen_observe")


# ── estimator ────────────────────────────────────────────────────


class SurfaceStateEstimator:
    """Pure builder. Не делает I/O сам — все источники инжектируются.

    Параметры — callables с no-args, возвращающие соответствующий snapshot
    (или None если источник недоступен сейчас).
    """

    def __init__(
        self,
        *,
        host_window_fn: Optional[Callable[[], Optional[HostWindowSnapshot]]] = None,
        browser_fn: Optional[Callable[[], Optional[BrowserSnapshot]]] = None,
        accessibility_fn: Optional[Callable[[], Optional[AccessibilitySnapshot]]] = None,
    ):
        self._host_fn = host_window_fn
        self._browser_fn = browser_fn
        self._a11y_fn = accessibility_fn

    def _safe_call(self, fn: Optional[Callable[[], Any]]) -> Any:
        if fn is None:
            return None
        try:
            return fn()
        except Exception:
            return None

    def estimate(self) -> SurfaceState:
        host = self._safe_call(self._host_fn)
        browser = self._safe_call(self._browser_fn)
        a11y = self._safe_call(self._accessibility_fn_attr())

        # surface_type
        if isinstance(host, HostWindowSnapshot):
            surface_type = detect_surface_type(host.app_id, host.title)
            app_id = host.app_id
            title = host.title
            window_id = host.window_id
        else:
            surface_type = SURFACE_UNKNOWN
            app_id = ""
            title = ""
            window_id = ""

        # browser-specific override (если open browser снимок — это сильный сигнал)
        if isinstance(browser, BrowserSnapshot) and browser.url:
            surface_type = SURFACE_BROWSER

        # dialog override через accessibility
        if isinstance(a11y, AccessibilitySnapshot) and a11y.has_modal:
            surface_type = SURFACE_DIALOG

        blockers = detect_blockers(
            title=title,
            focused_label=(a11y.focused_label if isinstance(a11y, AccessibilitySnapshot) else ""),
            has_modal=(a11y.has_modal if isinstance(a11y, AccessibilitySnapshot) else False),
        )

        primary_actions = _primary_actions_for(
            surface_type,
            browser=browser if isinstance(browser, BrowserSnapshot) else None,
            accessibility=a11y if isinstance(a11y, AccessibilitySnapshot) else None,
        )

        # selection_state — берём первое непустое
        selection_text = ""
        if isinstance(browser, BrowserSnapshot) and browser.selection_text:
            selection_text = browser.selection_text

        focus_owner = ""
        if isinstance(host, HostWindowSnapshot) and host.is_focused:
            focus_owner = host.app_id
        if isinstance(a11y, AccessibilitySnapshot) and a11y.focused_role:
            focus_owner = focus_owner or a11y.focused_role

        confidence = estimate_confidence(
            has_window=isinstance(host, HostWindowSnapshot),
            has_browser=isinstance(browser, BrowserSnapshot),
            has_accessibility=isinstance(a11y, AccessibilitySnapshot),
        )

        fingerprint = compute_fingerprint(
            surface_type, app_id, title, window_id,
            (browser.url if isinstance(browser, BrowserSnapshot) else ""),
            ",".join(blockers),
        )

        extra: dict[str, Any] = {
            "surface_type": surface_type,
            "app_id": app_id,
            "focus_owner": focus_owner,
            "blockers": list(blockers),
            "primary_actions": list(primary_actions),
            "selection_state": {"text": selection_text} if selection_text else {},
            "confidence": confidence,
        }
        if isinstance(browser, BrowserSnapshot) and browser.url:
            extra["url"] = browser.url

        return SurfaceState(
            surface_id=window_id or fingerprint,
            kind=surface_type,
            title=title,
            fingerprint=fingerprint,
            extra=extra,
        )

    # NOTE: имя совместимости — у нас приватное поле _a11y_fn, эстиматор
    # хранит его под коротким именем; этот геттер просто маскирует имя для
    # _safe_call — оставлен для будущей подмены источников.
    def _accessibility_fn_attr(self) -> Optional[Callable[[], Optional[AccessibilitySnapshot]]]:
        return self._a11y_fn


# ── helpers for downstream readers ────────────────────────────────


def is_blocked(state: SurfaceState) -> bool:
    """True если обнаружен blocker (modal/confirm/...)."""
    return bool((state.extra or {}).get("blockers"))


def primary_actions(state: SurfaceState) -> tuple[str, ...]:
    actions = (state.extra or {}).get("primary_actions") or ()
    return tuple(actions)


def confidence(state: SurfaceState) -> float:
    try:
        return float((state.extra or {}).get("confidence", 0.0))
    except (TypeError, ValueError):
        return 0.0


def to_record(state: SurfaceState) -> Mapping[str, Any]:
    """Plain dict для логов/телеметрии. Только числа/строки/списки."""
    return {
        "surface_id": state.surface_id,
        "kind": state.kind,
        "title": state.title,
        "fingerprint": state.fingerprint,
        "extra": dict(state.extra or {}),
    }


__all__ = [
    # constants
    "SURFACE_HOST_DESKTOP", "SURFACE_EDITOR", "SURFACE_BROWSER",
    "SURFACE_SHELL", "SURFACE_DIALOG", "SURFACE_UNKNOWN",
    "KNOWN_SURFACE_TYPES",
    "EDITOR_APP_HINTS", "BROWSER_APP_HINTS", "SHELL_APP_HINTS",
    "BLOCKER_KEYWORDS",
    # snapshots
    "HostWindowSnapshot", "BrowserSnapshot", "AccessibilitySnapshot",
    # helpers
    "detect_surface_type", "detect_blockers",
    "compute_fingerprint", "estimate_confidence",
    "is_blocked", "primary_actions", "confidence", "to_record",
    # estimator
    "SurfaceStateEstimator",
]
