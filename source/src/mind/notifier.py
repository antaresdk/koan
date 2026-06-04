"""
notifier — единый канал системных уведомлений (toast-всплывашек).

Контракт см. docs/architecture/unified_llm_action_pipeline.md (раздел F).

Все системные сообщения и реакции на действия пользователя
(сохранения настроек, переключения моделей/профилей, подключения
ресурсов, загрузки/сбросы плагинов, предупреждения) обязаны
проходить через этот модуль, а не через прямой push в фид.

Использование::

    from notifier import notify_user
    notify_user("info", "⚡ Мощность", "10% → 30%")
    notify_user("success", "Настройки сохранены", "")
    notify_user("warn", "Нет credentials", "Подключите аккаунт Gmail")
    notify_user("error", "Не удалось применить", str(exc))

Доставка: SSE-событие ``toast`` (см. ``gui/js/events.js``).
Уровни: ``info`` | ``success`` | ``warn`` | ``error``.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

# Глобальная очередь GUI-событий. Привязывается из gui_server / gui_app
# через bind_gui_events(...) при старте GUI.
_gui_events = None  # type: ignore[var-annotated]

_VALID_LEVELS = ("info", "success", "warn", "error")


def bind_gui_events(queue) -> None:
    """Привязать очередь GUI-событий (вызывается из gui_server / gui_app)."""
    global _gui_events
    _gui_events = queue


def notify_user(
    level: str,
    title: str,
    message: str = "",
    *,
    action: Optional[Dict[str, Any]] = None,
    ttl_ms: Optional[int] = None,
) -> bool:
    """Послать toast-уведомление пользователю.

    Args:
        level:   info | success | warn | error
        title:   Короткий заголовок
        message: Дополнительный текст (опционально)
        action:  Опциональная кнопка ``{"label": "...", "command": "..."}``
        ttl_ms:  Время показа в мс (None = дефолт UI)

    Returns:
        True если событие отправлено, False если GUI неактивен.
    """
    if _gui_events is None:
        return False
    lvl = level if level in _VALID_LEVELS else "info"
    text_parts = [title]
    if message:
        text_parts.append(message)
    payload: Dict[str, Any] = {
        "message": "\n".join(text_parts),
        "title": title,
        "body": message,
        "level": lvl,
    }
    if action:
        payload["action"] = action
    if ttl_ms is not None:
        payload["ttl_ms"] = ttl_ms
    try:
        _gui_events.put_nowait({"event": "toast", "data": payload})
        return True
    except Exception:
        return False
