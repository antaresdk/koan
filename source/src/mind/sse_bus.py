"""
sse_bus — DEPRECATED MODULE NAME (Stage 5b, MIGRATION_PLAN_D_CHAT_UNIFIED).

Реализация переехала в ``event_bus.py``. Этот модуль остаётся
back-compat шимом: re-экспортирует классы под старыми именами
(``SSEBus``/``SSEEvent``/``SSESubscriber``) и под каноническими
(``EventBus``/``Event``/``Subscriber``) — singleton общий, потому что
``_instance`` живёт на самом классе.

Новый код должен импортировать из ``event_bus``::

    from event_bus import EventBus, Event
"""
from event_bus import (  # noqa: F401  (re-export)
    EventBus,
    Event,
    Subscriber,
    SSEBus,
    SSEEvent,
    SSESubscriber,
)

__all__ = [
    "SSEBus",
    "SSEEvent",
    "SSESubscriber",
    "EventBus",
    "Event",
    "Subscriber",
]
