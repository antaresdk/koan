"""
Presence Bus — эфемерная шина состояний Koan.

Публикует live-состояния («думает», «печатает», «вызывает инструмент») в реальном
времени. Не персистируется — только текущий snapshot в памяти.

Архитектура:
  publish(state, detail, correlation_id)
      → throttle 200мс per correlation_id
      → in-memory snapshot (correlation_id → PresenceSnapshot)
      → уведомление всех подписчиков
      → SSEBus.emit("presence", ...) для GUI
      → relay_send_fn(correlation_id, state, detail) для Satellite (если задан)

  subscribe() → PresenceSubscriber (queue-based, итерация через .get())
  snapshot()  → Dict[correlation_id, PresenceSnapshot]

Auto-idle: фоновый поток проверяет snapshot каждые 5с — если последнее обновление
           было >30с назад и состояние != idle → публикует idle.

Использование (agent loop):
    bus = PresenceBus.instance()
    bus.publish("thinking", correlation_id="abc123")
    # ... LLM вызов ...
    bus.publish("typing", detail="Конечно, вот ответ: ", correlation_id="abc123")
    # ... стриминг ...
    bus.publish("idle", correlation_id="abc123")
"""

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Any, Optional, Callable


# ═══════════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════════

THROTTLE_SEC = 0.2        # Минимальный интервал между publish для одного correlation_id
AUTO_IDLE_SEC = 30.0      # Через сколько секунд без обновлений → автоматически idle
AUTO_IDLE_CHECK_SEC = 5.0 # Как часто проверять состаревшие записи

VALID_STATES = frozenset({"thinking", "typing", "tool_call", "idle"})


# ═══════════════════════════════════════════════
#  PresenceSnapshot
# ═══════════════════════════════════════════════

@dataclass
class PresenceSnapshot:
    """Текущее состояние для одного correlation_id."""
    correlation_id: str
    state: str                      # thinking | typing | tool_call | idle
    detail: Optional[str] = None    # Детали: имя инструмента, начало текста и т.п.
    updated_at: float = field(default_factory=time.monotonic)
    last_published_at: float = field(default_factory=lambda: 0.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "state": self.state,
            "detail": self.detail,
            "ts": time.time(),
        }


# ═══════════════════════════════════════════════
#  PresenceSubscriber
# ═══════════════════════════════════════════════

class PresenceSubscriber:
    """Очередь присутствия для одного потребителя (SSE-клиента или WS-конвейера)."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue(maxsize=500)
        self.active = True

    def put(self, snapshot: PresenceSnapshot):
        if self.active:
            try:
                self._q.put_nowait(snapshot)
            except queue.Full:
                pass  # Медленный потребитель — пропускаем

    def get(self, timeout: float = 30.0) -> Optional[PresenceSnapshot]:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.active = False


# ═══════════════════════════════════════════════
#  PresenceBus
# ═══════════════════════════════════════════════

class PresenceBus:
    """Глобальная шина эфемерных состояний Koan.

    Singleton: один экземпляр на весь процесс.
    Thread-safe.
    """

    _instance: Optional["PresenceBus"] = None
    _lock = threading.Lock()

    @classmethod
    def instance(cls) -> "PresenceBus":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def __init__(self):
        self._snapshot: Dict[str, PresenceSnapshot] = {}   # correlation_id → snapshot
        self._subscribers: list = []
        self._sub_lock = threading.Lock()
        self._snap_lock = threading.Lock()
        self._sse_bus = None          # Optional[SSEBus] — задаётся через wire()
        self._relay_send: Optional[Callable] = None  # (cid, state, detail) → None
        # Auto-idle watchdog
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="presence-watchdog"
        )
        self._watchdog.start()

    # ── Wiring ──────────────────────────────────────────────────────────

    def wire(self, sse_bus=None, relay_send: Optional[Callable] = None) -> None:
        """Подключить SSEBus и/или relay-отправщик."""
        if sse_bus is not None:
            self._sse_bus = sse_bus
        if relay_send is not None:
            self._relay_send = relay_send

    # ── Publish ─────────────────────────────────────────────────────────

    def publish(self, state: str, *,
                detail: Optional[str] = None,
                correlation_id: Optional[str] = None) -> None:
        """Опубликовать новое состояние.

        Применяет throttle 200мс: если для данного correlation_id уже было
        publish менее 200мс назад с тем же состоянием — пропускает.
        Переход в idle всегда проходит без throttle.
        """
        if state not in VALID_STATES:
            return
        cid = correlation_id or "global"
        now = time.monotonic()

        with self._snap_lock:
            snap = self._snapshot.get(cid)
            if snap is not None:
                same_state = snap.state == state and snap.detail == detail
                too_soon = (now - snap.last_published_at) < THROTTLE_SEC
                # Throttle только для одинаковых state (не для idle/transitions)
                if same_state and too_soon and state != "idle":
                    snap.updated_at = now  # Обновляем время даже без emit
                    return
            snap = PresenceSnapshot(
                correlation_id=cid,
                state=state,
                detail=detail,
                updated_at=now,
                last_published_at=now,
            )
            self._snapshot[cid] = snap

        self._notify(snap)

    # ── Subscribe ────────────────────────────────────────────────────────

    def subscribe(self) -> PresenceSubscriber:
        sub = PresenceSubscriber()
        with self._sub_lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, sub: PresenceSubscriber) -> None:
        sub.close()
        with self._sub_lock:
            self._subscribers = [s for s in self._subscribers if s is not sub]

    def snapshot(self) -> Dict[str, PresenceSnapshot]:
        with self._snap_lock:
            return dict(self._snapshot)

    # ── Internal ─────────────────────────────────────────────────────────

    def _notify(self, snap: PresenceSnapshot) -> None:
        """Уведомить всех подписчиков, SSEBus и Relay."""
        with self._sub_lock:
            for sub in self._subscribers:
                sub.put(snap)

        # GUI: мультиплексируем в SSEBus как event="presence"
        if self._sse_bus is not None:
            try:
                self._sse_bus.emit(
                    "presence",
                    snap.to_dict(),
                    channel="system",
                )
            except Exception:
                pass

        # Satellite: relay-отправщик (если подключён)
        if self._relay_send is not None:
            try:
                self._relay_send(snap.correlation_id, snap.state, snap.detail)
            except Exception:
                pass

    def _watchdog_loop(self) -> None:
        """Авто-idle: периодически проверяем устаревшие активные состояния."""
        while True:
            time.sleep(AUTO_IDLE_CHECK_SEC)
            try:
                now = time.monotonic()
                to_idle = []
                with self._snap_lock:
                    for cid, snap in self._snapshot.items():
                        if snap.state != "idle" and (now - snap.updated_at) > AUTO_IDLE_SEC:
                            to_idle.append(cid)
                for cid in to_idle:
                    self.publish("idle", correlation_id=cid)
            except Exception:
                pass
