"""
SSE (Server-Sent Events) Writer — утилита для streaming ответов.

Инкапсулирует низкоуровневую логику записи SSE-событий в HTTP-сокет:
- event(): отправка JSON-данных
- keepalive(): SSE-комментарий для поддержания соединения
- start_heartbeat() / stop_heartbeat(): фоновый keepalive-поток

Используется agent_service.py и gui_server.py для SSE-стриминга.
"""

import json
import threading
import contextlib
from typing import Any, Dict


class SSEWriter:
    """Пишет SSE-события в HTTP wfile (сокет)."""

    __slots__ = ("_wfile", "broken")

    def __init__(self, wfile):
        self._wfile = wfile
        self.broken = False

    # ── Отправка событий ──

    def event(self, data: Dict[str, Any]) -> None:
        """Отправить SSE data-event (JSON)."""
        if self.broken:
            return
        try:
            msg = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
            self._wfile.write(msg.encode())
            self._wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self.broken = True

    # ── Extended SSE event helpers ──

    def agent_status(self, status: str) -> None:
        """Сообщить о статусе агента (reading_file, executing, waiting_llm, compressing)."""
        self.event({"event": "agent_status", "status": status})

    def tool_progress(self, tool: str, step: int, total: int, status: str = "") -> None:
        """Прогресс длительного инструмента."""
        self.event({"event": "tool_progress", "tool": tool, "step": step,
                     "total": total, "status": status})

    def context_pressure(self, usage_pct: int, action: str = "") -> None:
        """Давление на контекст (% использования)."""
        self.event({"event": "context_pressure", "usage_pct": usage_pct, "action": action})

    def keepalive(self) -> None:
        """Отправить SSE-комментарий (keepalive)."""
        if self.broken:
            return
        try:
            self._wfile.write(b": keepalive\n\n")
            self._wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self.broken = True

    # ── Heartbeat (фоновый keepalive) ──

    def start_heartbeat(self, interval: float = 5) -> tuple:
        """Запустить фоновый heartbeat-поток.

        Returns:
            (stop_event, thread) — для остановки вызвать stop_heartbeat().
        """
        stop = threading.Event()

        def _hb():
            while not stop.wait(interval):
                if self.broken:
                    break
                self.keepalive()

        t = threading.Thread(target=_hb, daemon=True, name="sse-heartbeat")
        t.start()
        return stop, t

    def stop_heartbeat(self, stop_event: threading.Event,
                       thread: threading.Thread) -> None:
        """Остановить heartbeat-поток."""
        stop_event.set()
        thread.join(timeout=2)

    @contextlib.contextmanager
    def heartbeat_ctx(self, interval: float = 5):
        """Context manager: heartbeat работает пока внутри with-блока."""
        stop, t = self.start_heartbeat(interval)
        try:
            yield
        finally:
            self.stop_heartbeat(stop, t)
