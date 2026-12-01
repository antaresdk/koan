"""Phase 6 slice 6b — channel router that delegates to GraphGateway.

The previous slice (``channel_tools.py``) introduced public
``channel_read`` / ``channel_send`` primitives that work directly on a
:class:`ChannelRegistry` / :class:`ChannelHistoryBuffer`. This slice
introduces an indirection layer — the **channel router** — so each
channel type can be backed by a different transport:

* ``gui`` → straight to the ``ChannelRegistry`` (already an adapter).
* ``telegram`` → through :class:`graph_gateway.GraphGateway` to the
  internal ``plugin:telegram_monitor`` executor (the existing path that
  ``DEFAULT_GATEWAY_MANDATORY_TOOLS`` already enforces).

The router does **not** modify the public surface of ``channel_send`` /
``channel_read`` — they remain the only externally-visible tools. It
just decides which transport to invoke once the dispatcher hands off the
call to the channel layer.

Wiring into ``ToolsManager`` is intentionally still deferred: this slice
ships the router + transport classes + tests in isolation. The next
micro-slice will register ``channel_send`` / ``channel_read`` as
public bounded_sync tools and have the dispatcher consult this router.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Protocol

from channel_tools import (
    DEFAULT_HISTORY_LIMIT,
    ChannelHistoryBuffer,
    channel_read as _channel_read_impl,
    channel_send as _channel_send_impl,
)
from channel_delivery_recovery import (
    attach_failure_to_result,
    route_explanation_for_delivery,
)


__all__ = [
    "ChannelTransport",
    "RegistryTransport",
    "TelegramGatewayTransport",
    "ChannelToolRouter",
]


# --------------------------------------------------------------------------- #
# Transport protocol
# --------------------------------------------------------------------------- #


class ChannelTransport(Protocol):
    """One-way send transport for a single channel type."""

    channel: str

    def send(
        self,
        *,
        text: str,
        channel_id: str = "",
        reply_to: str = "",
        action_id: int = 0,
        attachments: Optional[Iterable[Mapping[str, Any]]] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        ...


def _err(message: str, *, channel: str = "") -> Dict[str, Any]:
    return attach_failure_to_result({"success": False, "error": str(message)}, channel=channel)


def _normalize_send_result(result: Any, *, channel: str) -> Dict[str, Any]:
    if isinstance(result, Mapping):
        payload = dict(result or {})
    else:
        payload = {"success": bool(result), "result": str(result or "")}
    if payload.get("success") is True:
        if not payload.get("channel"):
            payload["channel"] = channel
        explanation = route_explanation_for_delivery(channel=str(payload.get("channel") or channel), result=payload)
        if explanation and not payload.get("route_explanation"):
            payload["route_explanation"] = explanation
        return payload
    return attach_failure_to_result(payload, channel=channel)


# --------------------------------------------------------------------------- #
# Direct registry-backed transport
# --------------------------------------------------------------------------- #


class RegistryTransport:
    """Send via a :class:`ChannelRegistry` adapter directly.

    Used for channels whose adapter already implements ``send`` natively
    (``gui``, in-process channels, etc.). Wraps the existing
    :func:`channel_tools.channel_send` helper so success/error contracts
    stay identical.
    """

    def __init__(self, registry: Any, channel: str) -> None:
        if registry is None:
            raise ValueError("RegistryTransport requires a registry")
        if not channel:
            raise ValueError("RegistryTransport requires a channel name")
        self._registry = registry
        self.channel = str(channel)

    def send(
        self,
        *,
        text: str,
        channel_id: str = "",
        reply_to: str = "",
        action_id: int = 0,
        attachments: Optional[Iterable[Mapping[str, Any]]] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        return _channel_send_impl(
            self._registry,
            channel=self.channel,
            text=text,
            channel_id=channel_id,
            reply_to=reply_to,
            action_id=action_id,
            attachments=attachments,
            metadata=metadata,
        )


# --------------------------------------------------------------------------- #
# Telegram transport (gateway → telegram_monitor)
# --------------------------------------------------------------------------- #


class TelegramGatewayTransport:
    """Route telegram sends through :class:`GraphGateway` to ``plugin:telegram_monitor``.

    The gateway side is responsible for envelope creation and route memory;
    this transport only translates the public ``channel_send`` shape to
    the plugin's ``action=send chat=... message=...`` shape.
    """

    channel = "telegram"

    def __init__(
        self,
        gateway: Any,
        *,
        plugin_tool: str = "plugin:telegram_monitor",
        actor: str = "channel_send",
    ) -> None:
        if gateway is None or not hasattr(gateway, "execute"):
            raise ValueError("TelegramGatewayTransport requires a gateway with .execute")
        self._gateway = gateway
        self._plugin_tool = str(plugin_tool)
        self._actor = str(actor)

    def send(
        self,
        *,
        text: str,
        channel_id: str = "",
        reply_to: str = "",
        action_id: int = 0,
        attachments: Optional[Iterable[Mapping[str, Any]]] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        chat = self._normalise_chat_id(channel_id)
        if not chat:
            return _err("channel_id (chat) is required for telegram_send", channel="telegram")
        if not isinstance(text, str) or not text:
            return _err("text is required", channel="telegram")
        kwargs: Dict[str, Any] = {
            "action": "send",
            "chat": chat,
            "message": text,
        }
        if reply_to:
            kwargs["reply_to"] = reply_to
        intent = {
            "expected_outcome": "ok",
            "target_ref": chat,
        }
        try:
            result = self._gateway.execute(
                self._plugin_tool,
                actor=self._actor,
                intent=intent,
                **kwargs,
            )
        except Exception as exc:
            return _err(f"gateway dispatch failed: {exc}", channel="telegram")
        return self._normalise_plugin_result(result, chat=chat)

    def _normalise_plugin_result(
        self,
        result: Any,
        *,
        chat: str,
    ) -> Dict[str, Any]:
        if isinstance(result, Mapping):
            ok = bool(result.get("success", False))
            if not ok:
                return _normalize_send_result({
                    "success": False,
                    "error": str(result.get("error") or "telegram_monitor failed"),
                    "channel": "telegram",
                }, channel="telegram")
            return _normalize_send_result({
                "success": True,
                "channel": "telegram",
                "message_id": str(
                    result.get("message_id")
                    or result.get("id")
                    or ""
                ),
                "chat": chat,
            }, channel="telegram")
        # Best-effort: treat truthy non-dict as success.
        if result:
            return _normalize_send_result({"success": True, "channel": "telegram", "message_id": "", "chat": chat}, channel="telegram")
        return _err("telegram_monitor returned empty result", channel="telegram")

    def read(
        self,
        *,
        channel_id: str = "",
        limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> Dict[str, Any]:
        chat = self._normalise_chat_id(channel_id)
        if not chat:
            return _err("channel_id (chat) is required for telegram_read", channel="telegram")
        try:
            result = self._gateway.execute(
                self._plugin_tool,
                actor=self._actor,
                intent={"expected_outcome": "ok", "target_ref": chat},
                action="read",
                chat=chat,
                limit=int(limit or DEFAULT_HISTORY_LIMIT),
            )
        except Exception as exc:
            return _err(f"gateway read failed: {exc}", channel="telegram")
        if not isinstance(result, Mapping):
            return _err("telegram_monitor read returned empty result", channel="telegram")
        if not result.get("success"):
            return {
                "success": False,
                "error": str(result.get("error") or "telegram_monitor read failed"),
                "channel": "telegram",
                "channel_id": chat,
            }
        messages = []
        for item in result.get("messages") or []:
            if not isinstance(item, Mapping):
                continue
            message = dict(item)
            if "message_id" not in message and message.get("id") is not None:
                message["message_id"] = str(message.get("id"))
            messages.append(message)
        return {
            "success": True,
            "channel": "telegram",
            "channel_id": chat,
            "count": len(messages),
            "messages": messages,
        }

    @staticmethod
    def _normalise_chat_id(channel_id: str) -> str:
        chat = str(channel_id or "").strip()
        for root in ("primary:", "bot:", "bridge:"):
            if chat.startswith(root):
                return chat[len(root):].strip()
        return chat


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #


class ChannelToolRouter:
    """Per-channel transport router for ``channel_send`` / ``channel_read``.

    The router owns:
    * a mapping ``channel → transport`` for outbound sends;
    * a single :class:`ChannelHistoryBuffer` for inbound reads (history
      is channel-agnostic — entries are tagged by the message itself).

    The router does not know about specific channel implementations
    beyond the :class:`ChannelTransport` contract; new channels are
    plugged in via :meth:`register`.
    """

    #: Сколько успешных отправок по ключу идемпотентности помнит роутер.
    IDEMPOTENCY_MEMORY = 256

    def __init__(
        self,
        history: Optional[ChannelHistoryBuffer] = None,
    ) -> None:
        self._transports: Dict[str, ChannelTransport] = {}
        self._history = history if history is not None else ChannelHistoryBuffer()
        self._sent_by_key: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        # Ключи, отправка по которым идёт сейчас: второй вызов с таким ключом
        # транспорта не достигает (I17), резерв снимается по итогу первого.
        self._sending_keys: set[str] = set()
        self._sent_lock = threading.Lock()

    @property
    def history(self) -> ChannelHistoryBuffer:
        return self._history

    @property
    def channels(self) -> Iterable[str]:
        return tuple(self._transports.keys())

    # -------- registration --------------------------------------------- #

    def register(self, transport: ChannelTransport) -> None:
        if transport is None or not getattr(transport, "channel", ""):
            raise ValueError("transport must expose a non-empty .channel")
        self._transports[str(transport.channel)] = transport

    def unregister(self, channel: str) -> bool:
        return self._transports.pop(str(channel or ""), None) is not None

    def has(self, channel: str) -> bool:
        return str(channel or "") in self._transports

    # -------- dispatch ------------------------------------------------- #

    def send(
        self,
        *,
        channel: str,
        text: str,
        channel_id: str = "",
        reply_to: str = "",
        action_id: int = 0,
        attachments: Optional[Iterable[Mapping[str, Any]]] = None,
        metadata: Optional[Mapping[str, Any]] = None,
        idempotency_key: str = "",
    ) -> Dict[str, Any]:
        """Отправить через транспорт канала.

        ``idempotency_key`` (I17, «ровно один раз»): ключ уходит транспорту в
        ``metadata["idempotency_key"]``, а успешный результат запоминается —
        повтор с тем же ключом в тот же канал транспорта не достигает и
        возвращает прежний результат с ``idempotent=True``. Неуспех не
        запоминается: повтор после отказа доходит до транспорта.

        На время отправки ключ зарезервирован: второй вызов с тем же ключом,
        пока первый в транспорте, получает отказ ``in_flight`` без вызова
        транспорта — исход первого ещё неизвестен, вторая отправка была бы
        вторым сообщением. Резерв снимается любым итогом первого (успех,
        отказ, исключение транспорта).
        """
        name = str(channel or "").strip()
        if not name:
            return _err("channel is required")
        transport = self._transports.get(name)
        if transport is None:
            return _err(f"channel '{name}' has no transport", channel=name)
        if not isinstance(text, str) or not text:
            return _err("text is required", channel=name)
        key = str(idempotency_key or "").strip()
        memo_key = f"{name}\n{key}" if key else ""
        if memo_key:
            with self._sent_lock:
                previous = self._sent_by_key.get(memo_key)
                in_flight = previous is None and memo_key in self._sending_keys
                if previous is None and not in_flight:
                    self._sending_keys.add(memo_key)
            if previous is not None:
                return {**previous, "idempotent": True}
            if in_flight:
                return {
                    "success": False,
                    "error": "Отправка с этим ключом уже идёт: дождитесь её результата.",
                    "failure_reason": "idempotency_in_flight",
                    "in_flight": True,
                    "channel": name,
                }
            metadata = {**dict(metadata or {}), "idempotency_key": key}
        try:
            try:
                result = _normalize_send_result(transport.send(
                    text=text,
                    channel_id=channel_id,
                    reply_to=reply_to,
                    action_id=action_id,
                    attachments=attachments,
                    metadata=metadata,
                ), channel=name)
            except Exception as exc:
                return _err(f"transport raised: {exc}", channel=name)
            if memo_key and result.get("success") is True:
                with self._sent_lock:
                    self._sent_by_key[memo_key] = dict(result)
                    while len(self._sent_by_key) > self.IDEMPOTENCY_MEMORY:
                        self._sent_by_key.popitem(last=False)
            return result
        finally:
            if memo_key:
                with self._sent_lock:
                    self._sending_keys.discard(memo_key)

    def read(
        self,
        *,
        channel: str,
        channel_id: str = "",
        limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> Dict[str, Any]:
        name = str(channel or "").strip()
        transport = self._transports.get(name)
        read = getattr(transport, "read", None)
        if callable(read):
            try:
                return read(channel_id=channel_id, limit=limit)
            except Exception as exc:
                return _err(f"transport read raised: {exc}", channel=name)
        return _channel_read_impl(
            self._history,
            channel=name,
            channel_id=channel_id,
            limit=limit,
        )

    def attach_adapter(self, adapter: Any) -> None:
        """Wire ``adapter.on_message`` into the router's history buffer."""
        self._history.attach(adapter)
