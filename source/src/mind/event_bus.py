"""
event_bus — каноническая in-process pub/sub шина Koan.

Stage 5b, MIGRATION_PLAN_D_CHAT_UNIFIED: реализация переехала сюда из
``sse_bus`` (которое стало однострочным шимом).

Шина транслируется в **два** транспорта:

  * HTTP SSE (для GUI в браузере)        — ``/api/events`` поверх ``EventBus.subscribe()``
  * WebSocket / Relay (для Satellite)    — ``channel_adapter`` поверх ``EventBus.subscribe()``

Использование::

    from event_bus import EventBus, Event

    EventBus.instance().emit("token", {"token": "hi"}, channel="user")

См. также: ``presence_bus`` — отдельная ephemeral шина для live-состояний
(typing/thinking/tool_call), которая НЕ персистится.
"""
from __future__ import annotations

import time
import queue
import threading
from typing import Dict, Any, Optional, Set


# ═══════════════════════════════════════════════
#  Event
# ═══════════════════════════════════════════════

class Event:
    """Единое событие в шине.

    Формат события для GUI (JSON):
    {
        "channel": "user" | "background" | "system",
        "action_id": 123 | null,
        "event": "token" | "tool_call" | "tool_result" | "done" | ...,
        "data": { ... }
    }
    """
    __slots__ = ("channel", "action_id", "event", "data", "ts")

    def __init__(self, event: str, data: Dict[str, Any] = None,
                 channel: str = "background", action_id: int = None):
        self.event = event
        self.data = data or {}
        self.channel = channel
        self.action_id = action_id
        self.ts = time.time()

    def to_dict(self) -> Dict[str, Any]:
        """Полный формат для /api/events."""
        return {
            "channel": self.channel,
            "action_id": self.action_id,
            "event": self.event,
            **self.data,
            "ts": self.ts,
        }

    def to_compat_dict(self) -> Dict[str, Any]:
        """Совместимый формат для /api/act (без channel/action_id).

        Для backward compatibility: GUI ожидает {"token": "..."},
        {"tool_call": ...}, {"done": true} и т.д.
        """
        result = dict(self.data)
        if self.event:
            if self.event == "token":
                pass  # "token" уже в data как ключ
            elif self.event == "done":
                result["done"] = True
            elif self.event not in ("keepalive",):
                result["event"] = self.event
        return result


# ═══════════════════════════════════════════════
#  Subscriber
# ═══════════════════════════════════════════════

class Subscriber:
    """Подписчик на EventBus.

    Может фильтровать по:
    - action_id: получать только события конкретного действия
    - channels: получать события только из определённых каналов
    """

    def __init__(self, action_id: int = None,
                 channels: Set[str] = None):
        self.queue: queue.Queue = queue.Queue()
        self.action_id = action_id          # None = все действия
        self.channels = channels            # None = все каналы
        self.active = True
        self.created_at = time.time()

    def accepts(self, event: "Event") -> bool:
        """Проверка: нужно ли отправлять это событие подписчику."""
        if not self.active:
            return False
        # Системные события получают все
        if event.channel == "system":
            return True
        # Фильтр по action_id
        if self.action_id is not None and event.action_id != self.action_id:
            return False
        # Фильтр по каналам
        if self.channels and event.channel not in self.channels:
            return False
        return True

    def put(self, event: "Event"):
        """Положить событие в очередь подписчика."""
        if self.accepts(event):
            try:
                self.queue.put_nowait(event)
            except queue.Full:
                pass

    def get(self, timeout: float = 30) -> Optional["Event"]:
        """Получить следующее событие (блокирует до timeout)."""
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        """Закрыть подписку."""
        self.active = False


# ═══════════════════════════════════════════════
#  EventBus (Singleton)
# ═══════════════════════════════════════════════

class EventBus:
    """Глобальная in-process pub/sub шина событий.

    Singleton: один экземпляр на весь процесс.
    Thread-safe: можно эмитить из любого потока.

    Использование::

        bus = EventBus.instance()
        bus.emit("token", {"token": "hello"}, channel="user", action_id=42)

        sub = bus.subscribe()
        event = sub.get(timeout=30)
        bus.unsubscribe(sub)
    """

    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self._subscribers: list[Subscriber] = []
        self._sub_lock = threading.Lock()
        self._feed = None  # FeedManager (optional)
        self._gui_events = None  # Legacy gui_events queue (для совместимости)

    @classmethod
    def instance(cls) -> "EventBus":
        """Получить (или создать) единственный экземпляр EventBus."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls):
        """Сброс (для тестов)."""
        cls._instance = None

    def set_feed(self, feed_manager):
        """Привязать FeedManager для автоматической персистенции событий."""
        self._feed = feed_manager

    def set_gui_events(self, gui_events_queue):
        """Legacy: привязать gui_events queue для обратной совместимости."""
        self._gui_events = gui_events_queue

    # ── Emit ──

    def emit(self, event: str, data: Dict[str, Any] = None,
             channel: str = "background", action_id: int = None,
             persist: bool = False, feed_type: str = None,
             feed_title: str = None, feed_body: str = None):
        """Эмитировать событие во все подписки.

        Args:
            event:      Тип события (token, tool_call, done, action_start, ...)
            data:       Данные события
            channel:    Канал (user, background, system)
            action_id:  ID действия (ActionItem.id)
            persist:    Сохранять в FeedManager?
            feed_type:  Тип записи в Feed (если persist=True)
            feed_title: Заголовок записи в Feed
            feed_body:  Тело записи в Feed
        """
        evt = Event(event=event, data=data or {}, channel=channel,
                    action_id=action_id)

        # Broadcast to all subscribers
        with self._sub_lock:
            dead = []
            for sub in self._subscribers:
                if sub.active:
                    sub.put(evt)
                else:
                    dead.append(sub)
            for sub in dead:
                self._subscribers.remove(sub)

        # Legacy: forward to gui_events queue
        if self._gui_events and channel in ("user", "system"):
            try:
                self._gui_events.put_nowait(evt.to_dict())
            except Exception:
                pass

        # Persist to Feed
        if persist and self._feed:
            self._feed.push(
                event_type=feed_type or event,
                title=feed_title or event,
                body=feed_body or "",
                data=data,
                source=f"event_bus:{channel}",
                context_ref=f"action#{action_id}" if action_id else "",
            )

    def emit_action_start(self, action_id: int, action_type: str,
                          channel: str = "background", priority: str = ""):
        """Shortcut: эмитировать начало действия."""
        self.emit("action_start", {
            "action_id": action_id,
            "action_type": action_type,
            "priority": priority,
        }, channel=channel, action_id=action_id)

    def emit_action_complete(self, action_id: int, action_type: str,
                             channel: str = "background",
                             result: Dict = None, error: str = None):
        """Shortcut: эмитировать завершение действия."""
        self.emit("action_complete", {
            "action_id": action_id,
            "action_type": action_type,
            "result": result or {},
            "error": error,
        }, channel=channel, action_id=action_id)

    def emit_token(self, token: str, action_id: int = None,
                   channel: str = "user"):
        """Shortcut: streaming token."""
        self.emit("token", {"token": token},
                  channel=channel, action_id=action_id)

    def emit_tool_call(self, tool_name: str, args: Dict,
                       action_id: int = None, channel: str = "user"):
        """Shortcut: tool call."""
        self.emit("tool_call", {
            "tool_call": {"name": tool_name, "args": args},
        }, channel=channel, action_id=action_id)

    def emit_tool_result(self, tool_name: str, result: str,
                         action_id: int = None, channel: str = "user"):
        """Shortcut: tool result."""
        self.emit("tool_result", {
            "tool_result": {"name": tool_name, "result": result},
        }, channel=channel, action_id=action_id)

    def emit_done(self, action_id: int = None, channel: str = "user"):
        """Shortcut: действие завершено (SSE done)."""
        self.emit("done", {"done": True},
                  channel=channel, action_id=action_id)

    # ── Subscribe / Unsubscribe ──

    def subscribe(self, action_id: int = None,
                  channels: Set[str] = None) -> Subscriber:
        """Подписаться на события."""
        sub = Subscriber(action_id=action_id, channels=channels)
        with self._sub_lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, subscriber: Subscriber):
        """Отписаться от событий."""
        subscriber.close()
        with self._sub_lock:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)

    def subscriber_count(self) -> int:
        """Количество активных подписчиков."""
        with self._sub_lock:
            return sum(1 for s in self._subscribers if s.active)


# ═══════════════════════════════════════════════
#  Legacy aliases (back-compat для существующих импортов из sse_bus)
# ═══════════════════════════════════════════════

SSEBus = EventBus
SSEEvent = Event
SSESubscriber = Subscriber

__all__ = [
    "EventBus",
    "Event",
    "Subscriber",
    # Legacy aliases:
    "SSEBus",
    "SSEEvent",
    "SSESubscriber",
]
