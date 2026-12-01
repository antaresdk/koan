"""
Koan Desktop App — Нативное окно чата без браузера.

Запускает HTTP-сервер gui_server в фоновом потоке,
а pywebview показывает нативное окно с WebEngine (PyQt6).

Использование:
    koan app [--port 3000]
    python gui_app.py [--port 3000]
"""

import os
import sys
import socket
import threading
import time
from pathlib import Path

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Koan Desktop App")
    parser.add_argument("--port", type=int, default=0, help="Port (0 = auto)")
    args = parser.parse_args()
    from single_instance import require_single_instance

    require_single_instance()


from logger import log, _safe_print


def _find_free_port(start: int = 3000, end: int = 3100) -> int:
    """Найти свободный порт в диапазоне."""
    for port in range(start, end):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def _wait_for_server(port: int, timeout: float = 15.0) -> bool:
    """Ждать пока HTTP-сервер начнёт отвечать."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except (ConnectionRefusedError, OSError, TimeoutError):
            time.sleep(0.2)
    return False


def start_app(port: int = 0, workspace: str = None):
    """Запуск десктоп-приложения Koan.

    1. Стартует HTTP-сервер (gui_server) в фоновом потоке
    2. Открывает нативное окно pywebview → http://127.0.0.1:{port}
    3. При закрытии окна — останавливает сервер
    """
    from single_instance import require_single_instance

    require_single_instance()


    # ── 0. Проверяем наличие pywebview ──
    try:
        import webview
    except ImportError:
        _safe_print("\n  ❌ pywebview не установлен!")
        _safe_print("  Установите: pip install pywebview PyQt6 PyQt6-WebEngine\n")
        sys.exit(1)

    # ── 1. Выбираем порт ──
    if port <= 0:
        port = _find_free_port()
    _safe_print("\n  🖥️  Koan Desktop App")
    _safe_print(f"  Порт: {port}")

    # ── 2. Запускаем HTTP-сервер в фоне ──
    import queue
    from gui_server import (
        ThreadedHTTPServer, KoanGUIHandler, ActivityLog,
    )
    from api.consciousness import KoanConsciousness

    mind = KoanConsciousness(workspace=workspace)

    # GUI prompt
    gui_prompt_file = Path(__file__).parent / "prompts" / "gui.md"
    gui_prompt = ""
    if gui_prompt_file.exists():
        gui_prompt = gui_prompt_file.read_text(encoding="utf-8")

    # Event queue + activity log
    from event_bus import EventBus, LegacyQueueBridge
    sse_bus = EventBus.instance()
    mind.tools._bind_ask_bus(sse_bus)
    gui_events = LegacyQueueBridge(sse_bus, tool_manager=mind.tools)
    mind.tools._gui_events = gui_events
    try:
        import notifier as _notifier
        _notifier.bind_gui_events(gui_events)
    except Exception:
        pass
    activity_log = ActivityLog()
    mind.tools._activity_log = activity_log

    server = ThreadedHTTPServer(("127.0.0.1", port), KoanGUIHandler)
    server.mind = mind
    server.gui_prompt = gui_prompt
    server.gui_events = gui_events
    server.activity_log = activity_log
    server.sse_bus = sse_bus
    mind.tools.reflections.start()
    mind.tools.activity_monitor.start()
    # Eyes and the resource graph record their facts as entities (ARCH-3437 С9, Q-168 а).
    import project_entities
    server.project_entities_stop = project_entities.start_for(mind)
    # The desktop app, like the web GUI, keeps the eyes alive while Koan runs.
    try:
        import eyes_context
        eyes_context.start(mind.config)
    except Exception as error:
        log.warn("eyes", f"глаза не запустились: {error}")

    server_thread = threading.Thread(
        target=server.serve_forever, daemon=True, name="koan-http"
    )
    server_thread.start()
    _safe_print("  ✓ HTTP-сервер запущен")

    # ── 3. Ждём готовности ──
    if not _wait_for_server(port):
        _safe_print(f"  ❌ Сервер не отвечает на порту {port}")
        sys.exit(1)

    url = f"http://127.0.0.1:{port}"
    _safe_print(f"  ✓ Сервер готов: {url}")

    # ── 4. Создаём нативное окно ──
    def on_closed():
        """Callback при закрытии окна — полная остановка Koan."""
        _safe_print("\n  Остановка Koan...")
        try:
            import eyes_context
            eyes_context.stop()
        except Exception:
            pass
        try:
            mind.tools.reflections.stop()
        except Exception:
            pass
        try:
            mind.tools.activity_monitor.stop()
        except Exception:
            pass
        try:
            from runtime_shutdown import shutdown_runtime_with_retry

            shutdown_runtime_with_retry(mind)
        except Exception:
            pass
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            log.close()
        except Exception:
            pass
        _safe_print("  ✓ Koan остановлен\n")
        # Принудительный выход — daemon-потоки не дают процессу завершиться
        os._exit(0)

    window = webview.create_window(
        title="Koan — AI Consciousness",
        url=url,
        width=1100,
        height=800,
        min_size=(700, 500),
        text_select=True,
    )
    window.events.closed += on_closed

    _safe_print("  ✓ Открываю окно...\n")

    # ── 5. Запускаем event loop pywebview (блокирующий) ──
    # gui="qt" — использует PyQt6 + QtWebEngine (без pythonnet)
    try:
        webview.start(debug=False, gui="qt")
    except Exception as e:
        _safe_print(f"\n  ❌ Ошибка pywebview: {e}")
        _safe_print("  Возможно не установлен PyQt6:")
        _safe_print("    pip install PyQt6 PyQt6-WebEngine\n")
        mind.tools.reflections.stop()
        mind.tools.activity_monitor.stop()
        server.shutdown()
        sys.exit(1)


if __name__ == "__main__":
    start_app(port=args.port)
