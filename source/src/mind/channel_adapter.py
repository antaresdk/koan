"""
Channel Adapter — Этап I: Multichannel messaging protocol.

Unified interface for delivering messages across different channels
(GUI, Telegram, Email, etc.). All channels speak the same protocol;
the system doesn't care whether a message goes to a browser SSE stream
or a Telegram bot.

Architecture:
    IncomingMessage → ChannelAdapter.on_message(callback) → processing
    processing result → ChannelAdapter.send() → channel-specific delivery

The adapter is sync (not async) to match Koan's threading model.

Usage:
    adapter = GUIChannelAdapter(bus=sse_bus)
    adapter.send("Hello!", channel_id="user:42")
    adapter.send_event("token", {"token": "partial"}, action_id=7)
"""
from __future__ import annotations

import time
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Sequence


# ════════════════════════════════════════════
#  Message types
# ════════════════════════════════════════════

@dataclass(slots=True)
class IncomingMessage:
    """A message arriving from any channel.

    Attributes:
        channel:            Channel type (e.g. "gui", "telegram", "email").
        channel_id:         Unique ID within the channel (e.g. chat_id, email addr).
        text:               Message text content.
        sender:             Sender identifier (user name, phone, email).
        message_id:         Channel-native message ID (for replies/threading).
        attachments:        List of attachment dicts {name, type, url/path, size}.
        reply_to:           ID of message being replied to (threading).
        metadata:           Channel-specific extra data.
        received_at:        Timestamp when message was received.
    """
    channel: str = ""
    channel_id: str = ""
    text: str = ""
    sender: str = ""
    message_id: str = ""
    attachments: list = field(default_factory=list)
    reply_to: str = ""
    metadata: dict = field(default_factory=dict)
    received_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class OutgoingMessage:
    """A message being sent to a channel.

    Attributes:
        channel:            Target channel type.
        channel_id:         Target ID within channel.
        text:               Message text.
        attachments:        List of attachment dicts.
        reply_to:           Channel-native message ID to reply to.
        action_id:          Koan action ID this message belongs to.
        metadata:           Channel-specific extra data.
    """
    channel: str = ""
    channel_id: str = ""
    text: str = ""
    attachments: list = field(default_factory=list)
    reply_to: str = ""
    action_id: int = 0
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True)
class DeliveryResult:
    """Result of sending a message through a channel.

    Attributes:
        success:            Whether delivery succeeded.
        message_id:         Channel-assigned message ID (for threading).
        error:              Error message on failure.
        channel:            Channel type.
        elapsed:            Time taken for delivery (seconds).
    """
    success: bool = False
    message_id: str = ""
    error: str = ""
    channel: str = ""
    elapsed: float = 0.0


# Type alias for message callbacks
MessageCallback = Callable[[IncomingMessage], None]


# ════════════════════════════════════════════
#  Base adapter (ABC)
# ════════════════════════════════════════════

class BaseChannelAdapter(ABC):
    """Abstract base class for channel adapters.

    Subclasses implement channel-specific delivery logic while
    sharing common plumbing: callback management, message ID
    generation, status tracking.

    Lifecycle:
        adapter = MyAdapter(...)
        adapter.on_message(callback)   # register handler
        adapter.start()                # begin receiving
        adapter.send(OutgoingMessage)  # send to channel
        adapter.stop()                 # cleanup
    """

    def __init__(self, channel_type: str):
        self._channel_type = channel_type
        self._callbacks: list[MessageCallback] = []
        self._running = False
        self._lock = threading.Lock()
        self._msg_counter = 0
        self._stats = {
            "sent": 0,
            "received": 0,
            "errors": 0,
            "started_at": 0.0,
        }

    @property
    def channel_type(self) -> str:
        """Channel identifier (e.g. 'gui', 'telegram', 'email')."""
        return self._channel_type

    @property
    def is_running(self) -> bool:
        """Whether the adapter is actively receiving messages."""
        return self._running

    @property
    def stats(self) -> dict:
        """Channel statistics snapshot."""
        return dict(self._stats)

    # ── Callback management ──

    def on_message(self, callback: MessageCallback) -> None:
        """Register a callback for incoming messages.

        Multiple callbacks can be registered; all are called
        for each incoming message.
        """
        with self._lock:
            self._callbacks.append(callback)

    def remove_callback(self, callback: MessageCallback) -> bool:
        """Remove a previously registered callback. Returns True if found."""
        with self._lock:
            try:
                self._callbacks.remove(callback)
                return True
            except ValueError:
                return False

    def _dispatch(self, message: IncomingMessage) -> None:
        """Dispatch an incoming message to all registered callbacks.

        Called by subclass implementations when a message arrives.
        """
        self._stats["received"] += 1
        for cb in self._callbacks:
            try:
                cb(message)
            except Exception:
                pass  # Callbacks should not crash the adapter

    # ── Message ID generation ──

    def _next_message_id(self) -> str:
        """Generate a unique message ID for this adapter."""
        with self._lock:
            self._msg_counter += 1
            return f"{self._channel_type}:{self._msg_counter}"

    # ── Lifecycle ──

    def start(self) -> None:
        """Start the adapter (begin receiving)."""
        self._running = True
        self._stats["started_at"] = time.time()
        self._on_start()

    def stop(self) -> None:
        """Stop the adapter (cleanup resources)."""
        self._running = False
        self._on_stop()

    def _on_start(self) -> None:
        """Hook for subclass startup logic. Override as needed."""
        pass

    def _on_stop(self) -> None:
        """Hook for subclass cleanup logic. Override as needed."""
        pass

    # ── Abstract methods ──

    @abstractmethod
    def send(self, message: OutgoingMessage) -> DeliveryResult:
        """Send a message through this channel.

        Must be implemented by subclasses. Should return a
        DeliveryResult with success/failure info.
        """
        ...

    @abstractmethod
    def send_event(
        self,
        event: str,
        data: Dict[str, Any],
        *,
        action_id: int = 0,
        channel_id: str = "",
    ) -> DeliveryResult:
        """Send a raw event through this channel.

        Lower-level than send() — used for streaming tokens,
        tool calls, and other real-time events.
        """
        ...


# ════════════════════════════════════════════
#  GUI Channel Adapter
# ════════════════════════════════════════════

class GUIChannelAdapter(BaseChannelAdapter):
    """Adapter for the GUI (browser) channel.

    Bridges between the ChannelAdapter protocol and SSEBus.
    send() and send_event() emit SSE events to the bus.
    Incoming messages are injected via receive_message() (called
    by HTTP handlers when they get a user chat request).

    Args:
        bus:  SSEBus instance (or any object with .emit() method).
    """

    def __init__(self, bus=None):
        super().__init__(channel_type="gui")
        self._bus = bus

    def wire(self, *, bus=None) -> None:
        """Late-bind the SSE bus (DI pattern)."""
        if bus is not None:
            self._bus = bus

    # ── Send ──

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        """Send a complete message to the GUI via SSE bus.

        Emits a 'message' event with the text content.
        """
        t0 = time.monotonic()
        msg_id = self._next_message_id()

        if not self._bus:
            self._stats["errors"] += 1
            return DeliveryResult(
                success=False, error="No SSE bus configured",
                channel="gui", elapsed=time.monotonic() - t0,
            )

        try:
            self._bus.emit(
                "message",
                data={
                    "text": message.text,
                    "message_id": msg_id,
                    "attachments": message.attachments,
                    "reply_to": message.reply_to,
                    **message.metadata,
                },
                channel="user",
                action_id=message.action_id or None,
            )
            self._stats["sent"] += 1
            return DeliveryResult(
                success=True, message_id=msg_id,
                channel="gui", elapsed=time.monotonic() - t0,
            )
        except Exception as e:
            self._stats["errors"] += 1
            return DeliveryResult(
                success=False, error=str(e),
                channel="gui", elapsed=time.monotonic() - t0,
            )

    def send_event(
        self,
        event: str,
        data: Dict[str, Any],
        *,
        action_id: int = 0,
        channel_id: str = "",
    ) -> DeliveryResult:
        """Send a raw SSE event to the GUI.

        Used for streaming tokens, tool_call events, done signals.
        """
        t0 = time.monotonic()

        if not self._bus:
            self._stats["errors"] += 1
            return DeliveryResult(
                success=False, error="No SSE bus configured",
                channel="gui", elapsed=time.monotonic() - t0,
            )

        try:
            self._bus.emit(
                event, data=data,
                channel="user",
                action_id=action_id or None,
            )
            self._stats["sent"] += 1
            return DeliveryResult(
                success=True, channel="gui",
                elapsed=time.monotonic() - t0,
            )
        except Exception as e:
            self._stats["errors"] += 1
            return DeliveryResult(
                success=False, error=str(e),
                channel="gui", elapsed=time.monotonic() - t0,
            )

    # ── Receive (injection point for HTTP handlers) ──

    def receive_message(
        self,
        text: str,
        *,
        sender: str = "user",
        channel_id: str = "",
        attachments: Optional[list] = None,
        metadata: Optional[dict] = None,
    ) -> IncomingMessage:
        """Inject an incoming message from the GUI.

        Called by HTTP chat handlers when a user sends a message.
        Dispatches to all registered callbacks and returns the
        IncomingMessage for further processing.
        """
        msg = IncomingMessage(
            channel="gui",
            channel_id=channel_id,
            text=text,
            sender=sender,
            message_id=self._next_message_id(),
            attachments=attachments or [],
            metadata=metadata or {},
        )
        self._dispatch(msg)
        return msg


# ════════════════════════════════════════════
#  Channel Registry
# ════════════════════════════════════════════

class ChannelRegistry:
    """Registry of active channel adapters.

    Provides a single point to route messages to the right channel
    and query available channels.

    Usage:
        registry = ChannelRegistry()
        registry.register(gui_adapter)
        registry.register(telegram_adapter)

        registry.send("gui", OutgoingMessage(text="Hello"))
        registry.broadcast(OutgoingMessage(text="System alert"))
    """

    def __init__(self):
        self._adapters: Dict[str, BaseChannelAdapter] = {}
        self._lock = threading.Lock()

    def register(self, adapter: BaseChannelAdapter) -> None:
        """Register an adapter for its channel type."""
        with self._lock:
            self._adapters[adapter.channel_type] = adapter

    def unregister(self, channel_type: str) -> Optional[BaseChannelAdapter]:
        """Remove and return an adapter. Returns None if not found."""
        with self._lock:
            return self._adapters.pop(channel_type, None)

    def get(self, channel_type: str) -> Optional[BaseChannelAdapter]:
        """Get adapter by channel type."""
        return self._adapters.get(channel_type)

    def list_channels(self) -> list[str]:
        """List all registered channel types."""
        return list(self._adapters.keys())

    def has_channel(self, channel_type: str) -> bool:
        """Check if a channel type is registered."""
        return channel_type in self._adapters

    def send(
        self,
        channel_type: str,
        message: OutgoingMessage,
    ) -> DeliveryResult:
        """Send a message to a specific channel.

        Returns DeliveryResult with error if channel not found.
        """
        adapter = self._adapters.get(channel_type)
        if not adapter:
            return DeliveryResult(
                success=False,
                error=f"Channel '{channel_type}' not registered",
                channel=channel_type,
            )
        return adapter.send(message)

    def broadcast(
        self,
        message: OutgoingMessage,
        *,
        exclude: Optional[Sequence[str]] = None,
    ) -> list[DeliveryResult]:
        """Send a message to all registered channels.

        Args:
            message:  The message to broadcast.
            exclude:  Channel types to skip.

        Returns:
            List of DeliveryResult, one per channel.
        """
        exclude_set = set(exclude or ())
        results = []
        for ch_type, adapter in self._adapters.items():
            if ch_type in exclude_set:
                continue
            msg = OutgoingMessage(
                channel=ch_type,
                channel_id=message.channel_id,
                text=message.text,
                attachments=message.attachments,
                reply_to=message.reply_to,
                action_id=message.action_id,
                metadata=message.metadata,
            )
            results.append(adapter.send(msg))
        return results

    def stats(self) -> dict[str, dict]:
        """Get stats for all channels."""
        return {
            ch_type: adapter.stats
            for ch_type, adapter in self._adapters.items()
        }

    def stop_all(self) -> None:
        """Stop all adapters."""
        for adapter in self._adapters.values():
            try:
                adapter.stop()
            except Exception:
                pass
