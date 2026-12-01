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
import copy
import os
from pathlib import Path
import queue
import threading
from typing import Dict, Any, Optional, Set

from secret_args import redact_args


ASK_RESULT = "[ask_user completed; content withheld]"
ASK_ERROR = "ask_user failed; content withheld"


class _TelemetryIdentity:
    """Frozen per-emission classification, never part of a wire payload."""
    __slots__ = ("names", "resolved")

    def __init__(self, name, resolved):
        self.names = frozenset((name, resolved))
        self.resolved = resolved


def telemetry_identity(name, manager=None):
    if not isinstance(name, str) or not name:
        raise ValueError("tool telemetry identity unavailable")
    resolver = getattr(manager, "_resolve_tool_identity", None)
    if callable(resolver):
        try:
            resolved, source = resolver(name)
        except Exception:
            raise ValueError("tool telemetry identity unavailable") from None
        if not isinstance(resolved, str) or not resolved or source == "unknown":
            raise ValueError("tool telemetry identity unavailable")
    else:
        # Without a registry, only unambiguous canonical catalogue identities
        # and explicit plugin identities can enter telemetry. Never fuzzy-match
        # against a singleton ask_user registry.
        if name == "ask_user":
            resolved = name
        elif name.startswith(("plugin:", "plugin__")):
            resolved = "plugin:" + name.split(":" if name.startswith("plugin:") else "__", 1)[1]
        else:
            from tools.tool_schemas import BUILTIN_TOOL_SCHEMAS
            if name not in BUILTIN_TOOL_SCHEMAS:
                raise ValueError("tool telemetry identity unavailable")
            resolved = name
    return _TelemetryIdentity(name, resolved)


def is_ask_tool(name):
    return name == "ask_user"


def ask_telemetry(name, *, ok=None, identity=None, manager=None):
    """Classify before touching raw content; use the execution resolver."""
    identity = identity or telemetry_identity(name, manager)
    if not isinstance(identity, _TelemetryIdentity) or name not in identity.names:
        raise ValueError("tool telemetry identity unavailable")
    if identity.resolved != "ask_user":
        return None
    result = {"name": "ask_user", "args": {}, "result": ASK_RESULT}
    if type(ok) is bool:
        result["success"] = ok
    return result


def _project_telemetry(kind, data, *, identity=None, manager=None):
    if not isinstance(data, dict):
        raise ValueError("invalid tool telemetry")
    if kind in ("tool_call", "tool_result"):
        field = kind
        if "data" in data or ({"tool_call", "tool_result"} - {field}) & data.keys():
            raise ValueError("invalid tool telemetry")
        payload = data.get(field)
        if not isinstance(payload, dict) or not isinstance(payload.get("name"), str):
            raise ValueError("invalid tool telemetry")
        names = [payload["name"]]
        for obj in (data, payload):
            for key in ("name", "tool"):
                if key in obj and (not isinstance(obj[key], str) or obj[key] != names[0]):
                    raise ValueError("invalid tool telemetry")
        identity = identity or telemetry_identity(names[0], manager)
        safe = ask_telemetry(names[0], ok=payload.get("success"), identity=identity)
        if safe:
            body = {"name": "ask_user"}
            body["args" if kind == "tool_call" else "result"] = {} if kind == "tool_call" else ASK_RESULT
            if kind == "tool_result" and "success" in safe:
                body["success"] = safe["success"]
            return {field: body}, True, identity
    elif kind == "activity":
        if "data" in data:
            # A nested activity has only an envelope outside its payload.
            # Never select one of two competing flat/nested schemas.
            envelope = {"data", "event", "channel", "action_id", "ts", "open_seq"}
            if set(data) - envelope:
                raise ValueError("invalid tool telemetry")
        nested = data.get("data", data)
        if not isinstance(nested, dict):
            raise ValueError("invalid tool telemetry")
        typ = nested.get("type")
        if not isinstance(typ, str) or not typ or "data" in nested:
            raise ValueError("invalid tool telemetry")
        extra = nested.get("extra", {})
        if not isinstance(extra, dict):
            raise ValueError("invalid tool telemetry")
        names = [obj[key] for obj in (nested, extra) for key in ("tool", "name") if key in obj]
        if any(not isinstance(n, str) for n in names) or (names and any(n != names[0] for n in names)):
            raise ValueError("invalid tool telemetry")
        tool_types = ("task_tool_call", "task_tool_result", "tool_call", "tool_done", "tool_error", "tool_timeout")
        if names:
            identity = identity or telemetry_identity(names[0], manager)
            if typ not in tool_types and ask_telemetry(names[0], identity=identity):
                raise ValueError("invalid tool telemetry")
        if typ in ("task_tool_call", "task_tool_result", "tool_call", "tool_done", "tool_error", "tool_timeout"):
            if not names:
                raise ValueError("invalid tool telemetry")
            identity = identity or telemetry_identity(names[0], manager)
            safe = ask_telemetry(names[0], ok=extra.get("success"), identity=identity)
            if safe:
                if typ.startswith("task_"):
                    safe_extra = {"tool": "ask_user"}
                    if typ == "task_tool_call":
                        safe_extra["args"] = "{}"
                    else:
                        safe_extra["result"] = ASK_RESULT
                        if "success" in safe:
                            safe_extra["success"] = safe["success"]
                    result = {"type": typ, "detail": "ask_user", "extra": safe_extra}
                else:
                    result = {"type": typ, "tool": "ask_user", "args": {}} if typ == "tool_call" else {"type": typ, "tool": "ask_user", "detail": ASK_RESULT}
                return ({"data": result} if "data" in data else result), True, identity
    return copy.deepcopy(data), False, identity


def ask_projection(data, action_id, open_seq, revision=None):
    """Validate/copy the sole public live-question projection."""
    revision = open_seq if revision is None else revision
    if type(revision) is not int or revision < 1:
        raise ValueError("invalid ask publication")
    if type(open_seq) is not int or open_seq < 1:
        raise ValueError("invalid ask publication")
    if action_id is not None and (type(action_id) is not int or action_id < 0):
        raise ValueError("invalid ask publication")
    allowed = {"request_id", "question", "options", "default", "owner_word_required"}
    if not isinstance(data, dict) or set(data) - allowed:
        raise ValueError("invalid ask publication")
    if not isinstance(data.get("request_id"), str) or not data["request_id"] or not isinstance(data.get("question"), str) or not data["question"]:
        raise ValueError("invalid ask publication")
    options = data.get("options", [])
    if not isinstance(options, list) or any(not isinstance(v, str) for v in options):
        raise ValueError("invalid ask publication")
    result = {"request_id": data["request_id"], "question": data["question"], "options": list(options), "action_id": action_id, "open_seq": open_seq, "revision": revision}
    if "default" in data:
        if not isinstance(data["default"], str):
            raise ValueError("invalid ask publication")
        result["default"] = data["default"]
    if "owner_word_required" in data:
        if type(data["owner_word_required"]) is not bool:
            raise ValueError("invalid ask publication")
        result["owner_word_required"] = data["owner_word_required"]
    return result


def ask_close_projection(data):
    """The sole content-free terminal wire validator, shared at all boundaries."""
    required = {"event", "channel", "action_id", "version", "request_id", "state", "revision"}
    if not isinstance(data, dict) or set(data) - required - {"ts"} or not required <= set(data):
        raise ValueError("invalid ask close")
    if (data["event"] != "ask_user_close" or data["channel"] != "user"
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["request_id"], str) or not data["request_id"]
            or data["state"] not in ("answered", "timeout", "cancelled", "error")
            or type(data["revision"]) is not int or data["revision"] < 1
            or (data["action_id"] is not None and (type(data["action_id"]) is not int or data["action_id"] < 0))):
        raise ValueError("invalid ask close")
    if "ts" in data and (type(data["ts"]) not in (int, float) or not 0 <= data["ts"] <= 1e12):
        raise ValueError("invalid ask close")
    return dict(data)


class SubscriptionOverflow(Exception):
    """A finite subscription lost continuity and requires a fresh snapshot."""


class _StoreRoute:
    __slots__ = ()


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
    __slots__ = ("channel", "action_id", "event", "data", "ts", "_store_route", "open_seq", "revision", "_telemetry_identity")

    def __init__(self, event: str, data: Dict[str, Any] = None,
                 channel: str = "background", action_id: int = None, *, route=None, open_seq=None, revision=None, _identity=None, _tool_manager=None):
        self._telemetry_identity = _identity
        self._store_route = route
        self.open_seq = open_seq
        self.revision = open_seq if revision is None else revision
        self.event = event
        if event in ("ask_user", "ask_user_close"):
            if not isinstance(route, _StoreRoute):
                raise ValueError("ask route unavailable")
            if event == "ask_user_close":
                ask_close_projection({**(data or {}), "event": event, "channel": channel, "action_id": action_id, "revision": revision})
            self.data = copy.deepcopy(data or {})
        else:
            self.data, _, self._telemetry_identity = _project_telemetry(
                event, data or {}, identity=_identity, manager=_tool_manager)
        self.channel = channel
        self.action_id = action_id
        self.ts = time.time()

    def is_for_route(self, route):
        return self.event not in ("ask_user", "ask_user_close") or (route is not None and self._store_route is route)

    def to_dict(self) -> Dict[str, Any]:
        if self.event == "ask_user_close":
            if not isinstance(self._store_route, _StoreRoute):
                raise ValueError("ask route unavailable")
            return ask_close_projection({**self.data, "event": self.event, "channel": self.channel,
                                         "action_id": self.action_id, "revision": self.revision, "ts": self.ts})
        if self.event == "ask_user":
            if self._store_route is None:
                raise ValueError("invalid ask publication")
            fields = ask_projection(self.data, self.action_id, self.open_seq, self.revision)
            payload = {k: v for k, v in fields.items() if k not in ("action_id", "open_seq", "revision")}
            result = {"data": payload} if self.action_id is None else payload
        else:
            result, _, _ = _project_telemetry(self.event, self.data, identity=self._telemetry_identity)
            for key in ("event", "channel", "action_id", "open_seq", "route", "store_route", "_store_route", "ts"):
                result.pop(key, None)
        return {**result, "channel": self.channel, "action_id": self.action_id,
                "event": self.event, **({"open_seq": self.open_seq, "revision": self.revision} if self.event == "ask_user" else {}), "ts": self.ts}

    def to_compat_dict(self) -> Dict[str, Any]:
        result = self.to_dict()
        for key in (("ts",) if self.event in ("ask_user", "ask_user_close") else ("channel", "action_id", "ts")):
            result.pop(key, None)
        if self.event == "done":
            result["done"] = True
        if self.event in ("token", "done", "keepalive"):
            result.pop("event", None)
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
                 channels: Set[str] = None, *, route=None, max_events=0):
        self._store_route = route
        self.queue: queue.Queue = queue.Queue(maxsize=max_events)
        self.overflowed = False
        self.action_id = action_id          # None = все действия
        self.channels = channels            # None = все каналы
        self.active = True
        self.created_at = time.time()

    def accepts(self, event: "Event") -> bool:
        """Проверка: нужно ли отправлять это событие подписчику."""
        if not self.active:
            return False
        if not event.is_for_route(self._store_route):
            return False
        # System bypass never applies to scoped ask mutations.
        if event.event in ("ask_user", "ask_user_close"):
            return ((self.action_id is None or self.action_id == event.action_id)
                    and (not self.channels or event.channel in self.channels))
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
                self.invalidate()

    def get(self, timeout: float = 30) -> Optional["Event"]:
        """Получить следующее событие (блокирует до timeout)."""
        if self.overflowed:
            raise SubscriptionOverflow("subscription unavailable")
        try:
            item = self.queue.get(timeout=timeout)
            if self.overflowed:
                raise SubscriptionOverflow("subscription unavailable")
            return item
        except queue.Empty:
            return None

    def invalidate(self):
        self.active = False
        self.overflowed = True
        with self.queue.mutex:
            self.queue.queue.clear()
        self.queue.put_nowait(None)  # wake an already blocked stream immediately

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
        self._routes = {}
        self._route_lock = threading.Lock()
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
        if cls._instance is not None:
            with cls._instance._route_lock:
                cls._instance._routes.clear()
        cls._instance = None

    def route_for_store(self, store_path):
        try:
            path = Path(store_path)
            if not path.is_absolute() or not path.name or str(store_path) == ":memory:":
                raise ValueError
            key = os.path.normcase(str(path.resolve(strict=False)))
        except Exception:
            raise ValueError("ask route unavailable") from None
        with self._route_lock:
            return self._routes.setdefault(key, _StoreRoute())

    def valid_route(self, route):
        with self._route_lock:
            return route is not None and any(route is item for item in self._routes.values())

    def set_feed(self, feed_manager):
        """Привязать FeedManager для автоматической персистенции событий."""
        self._feed = feed_manager

    def set_gui_events(self, gui_events_queue):
        """Legacy: привязать gui_events queue для обратной совместимости."""
        if isinstance(gui_events_queue, LegacyQueueBridge):
            # Мост сам публикует в шину: копия обратно в него зациклила бы emit.
            raise ValueError("LegacyQueueBridge already publishes on the bus")
        self._gui_events = gui_events_queue

    # ── Emit ──

    def emit(self, event: str, data: Dict[str, Any] = None,
             channel: str = "background", action_id: int = None,
             persist: bool = False, feed_type: str = None,
             feed_title: str = None, feed_body: str = None, *, route=None, open_seq=None, revision=None, _identity=None, _tool_manager=None):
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
        if event in ("ask_user", "ask_user_close"):
            if not self.valid_route(route) or persist:
                raise ValueError("ask route unavailable")
            if event == "ask_user":
                ask_projection(data, action_id, open_seq, revision)
            else:
                ask_close_projection({**(data or {}), "event": event, "channel": channel, "action_id": action_id, "revision": revision})
            safe_data = copy.deepcopy(data)
            suppressed = False
        else:
            safe_data, suppressed, _identity = _project_telemetry(
                event, data or {}, identity=_identity, manager=_tool_manager)
        evt = Event(event=event, data=safe_data, channel=channel,
                    action_id=action_id, route=route if event in ("ask_user", "ask_user_close") else None, open_seq=open_seq, revision=revision, _identity=_identity)
        with self._sub_lock:
            for sub in list(self._subscribers):
                if not sub.active:
                    self._subscribers.remove(sub)
                else:
                    try:
                        sub.put(evt)
                    except Exception:
                        # A destination failure invalidates only that subscription.
                        try:
                            Subscriber.invalidate(sub)
                        except Exception:
                            sub.active = False
        if event not in ("ask_user", "ask_user_close") and self._gui_events and channel in ("user", "system"):
            try:
                self._gui_events.put_nowait(evt.to_dict())
            except Exception:
                pass
        if persist and self._feed:
            self._feed.push(event_type=event if suppressed else (feed_type or event),
                            title="ask_user" if suppressed else (feed_title or event),
                            body=ASK_RESULT if suppressed else (feed_body or ""),
                            data=safe_data, source=f"event_bus:{channel}",
                            context_ref=f"action#{action_id}" if action_id else "")
        return evt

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
                       action_id: int = None, channel: str = "user", *, _identity=None, _tool_manager=None):
        """Shortcut: tool call.

        Второй рубеж маскировки секретных аргументов (ARCH-1092, точка A4):
        основная точка — ``SSEBusAdapter.on_tool_call``; здесь ``redact_args``
        (идемпотентна) закрывает любого будущего вызывающего мимо адаптера.
        """
        identity = _identity or telemetry_identity(tool_name, _tool_manager)
        projection = ask_telemetry(tool_name, identity=identity)
        self.emit("tool_call", {
            "tool_call": {"name": "ask_user" if projection else tool_name,
                          "args": {} if projection else redact_args(args)},
        }, channel=channel, action_id=action_id, _identity=identity)

    def emit_tool_result(self, tool_name: str, result: str,
                         action_id: int = None, channel: str = "user", *, _identity=None, _tool_manager=None):
        """Shortcut: tool result."""
        self.emit("tool_result", {
            "tool_result": {"name": tool_name, "result": result},
        }, channel=channel, action_id=action_id, _identity=_identity, _tool_manager=_tool_manager)

    def emit_done(self, action_id: int = None, channel: str = "user"):
        """Shortcut: действие завершено (SSE done)."""
        self.emit("done", {"done": True},
                  channel=channel, action_id=action_id)

    # ── Subscribe / Unsubscribe ──

    def subscribe(self, action_id: int = None,
                  channels: Set[str] = None, *, route=None, max_events=0) -> Subscriber:
        """Подписаться на события."""
        if route is not None and not self.valid_route(route):
            raise ValueError("ask route unavailable")
        sub = Subscriber(action_id=action_id, channels=channels, route=route, max_events=max_events)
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
#  LegacyQueueBridge
# ═══════════════════════════════════════════════

class LegacyQueueBridge:
    """Очередь ``gui_events``, которая публикует в шину, а не копит.

    Старые писатели (``tools._gui_toast``/``_gui_suggest``, ``ask_user`` без
    action_id, ``notifier``, activity) кладут ``{"event": ..., "data": {...}}``.
    При шине ``/api/events`` читает только её, так что обычную очередь не
    разбирал никто: события терялись, а очередь росла до конца процесса.

    Вложенный ``data`` сохраняется на проводе, как у ``activity`` из рефлексий:
    ``events.js`` читает ``evt.data``. Канал ``user`` без action_id — событие
    видит ``/api/events``, а потоки чата с фильтром по действию его не получают.
    """

    def __init__(self, bus: EventBus, channel: str = "user", *, tool_manager=None):
        self._bus = bus
        self._channel = channel
        self._tool_manager = tool_manager

    def put(self, item: Dict[str, Any], block: bool = True,
            timeout: Optional[float] = None) -> None:
        """Как ``queue.Queue.put``: писателя не роняет."""
        try:
            if item.get("event") in ("ask_user", "ask_user_close"):
                from logger import log
                log.warn("event_bus", "unscoped ask publication rejected")
                return
            self._bus.emit(item.get("event", ""), {"data": item.get("data") or {}},
                           channel=self._channel, _tool_manager=self._tool_manager)
        except Exception:
            from logger import log
            log.warn("event_bus", "invalid legacy publication rejected")

    def put_nowait(self, item: Dict[str, Any]) -> None:
        self.put(item)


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
    "LegacyQueueBridge",
    # Legacy aliases:
    "SSEBus",
    "SSEEvent",
    "SSESubscriber",
]
