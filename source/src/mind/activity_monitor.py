"""
Koan Activity Monitor — Мониторинг действий пользователя.

Фоновый сбор событий клавиатуры, мыши, активных окон.
Агрегация в сводки для размышлений.

Данные НЕ хранятся как raw keystrokes — только агрегированные сводки:
  - Какое приложение активно, сколько времени
  - Тип активности: набор текста / навигация / клики
  - Переключения между окнами
  - Паузы в активности

Хранилище: {data_root}/_activity/
"""

import ctypes
import ctypes.wintypes
import json
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List

from logger import log


# ─── Win32 API для определения активного окна ───

def _get_foreground_window_info() -> Dict[str, Any]:
    """Получить информацию об активном окне (Windows only)."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"title": "", "process": "", "pid": 0}

        # Заголовок окна
        length = user32.GetWindowTextLengthW(hwnd) + 1
        buf = ctypes.create_unicode_buffer(length)
        user32.GetWindowTextW(hwnd, buf, length)
        title = buf.value

        # PID процесса
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = pid.value

        # Имя процесса через OpenProcess + QueryFullProcessImageName
        process_name = ""
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h_process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_val)
            if h_process:
                buf_size = ctypes.wintypes.DWORD(512)
                name_buf = ctypes.create_unicode_buffer(512)
                ret = kernel32.QueryFullProcessImageNameW(h_process, 0, name_buf, ctypes.byref(buf_size))
                if ret:
                    process_name = name_buf.value.split("\\")[-1]
                kernel32.CloseHandle(h_process)
        except Exception:
            pass

        return {"title": title, "process": process_name, "pid": pid_val}
    except Exception:
        return {"title": "", "process": "", "pid": 0}


def _is_foreground_fullscreen() -> bool:
    """Проверить, занимает ли foreground-окно весь экран (fullscreen).

    Используется для автоматической приостановки фонового цикла,
    чтобы не мешать играм, видео и другим полноэкранным приложениям.
    Сравнивает rect foreground-окна с размером монитора, на котором оно находится.
    """
    try:
        user32 = ctypes.windll.user32

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False

        # Получаем rect окна
        rect = ctypes.wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))

        # Размер primary-монитора (SM_CXSCREEN=0, SM_CYSCREEN=1)
        cx = user32.GetSystemMetrics(0)
        cy = user32.GetSystemMetrics(1)

        # Окно покрывает весь экран (с запасом ±1 пиксель для DPI-скейлинга)
        return (rect.left <= 0 and rect.top <= 0
                and rect.right >= cx - 1 and rect.bottom >= cy - 1)
    except Exception:
        return False


# ─── Классификация активности по нажатиям ───

# Клавиши навигации (не набор текста)
_NAV_KEYS = frozenset({
    "Key.up", "Key.down", "Key.left", "Key.right",
    "Key.page_up", "Key.page_down", "Key.home", "Key.end",
    "Key.tab", "Key.esc", "Key.f1", "Key.f2", "Key.f3",
    "Key.f4", "Key.f5", "Key.f6", "Key.f7", "Key.f8",
    "Key.f9", "Key.f10", "Key.f11", "Key.f12",
})

_MODIFIER_KEYS = frozenset({
    "Key.shift", "Key.shift_r", "Key.ctrl_l", "Key.ctrl_r",
    "Key.alt_l", "Key.alt_r", "Key.cmd", "Key.cmd_r",
})


class ActivityEvent:
    """Одно агрегированное событие активности."""
    __slots__ = ("timestamp", "window_title", "process", "event_type",
                 "key_count", "nav_count", "click_count", "scroll_count",
                 "duration")

    def __init__(self, window_title: str, process: str):
        self.timestamp = time.time()
        self.window_title = window_title
        self.process = process
        self.event_type = "idle"     # typing / navigating / clicking / idle
        self.key_count = 0
        self.nav_count = 0
        self.click_count = 0
        self.scroll_count = 0
        self.duration = 0.0          # Будет рассчитан при финализации

    def classify(self):
        """Определить тип активности по счётчикам."""
        if self.key_count > self.nav_count and self.key_count > self.click_count:
            self.event_type = "typing"
        elif self.nav_count > self.click_count:
            self.event_type = "navigating"
        elif self.click_count > 0:
            self.event_type = "clicking"
        else:
            self.event_type = "idle"

    def to_dict(self) -> Dict:
        return {
            "time": datetime.fromtimestamp(self.timestamp).strftime("%H:%M:%S"),
            "window": self.window_title[:80],
            "process": self.process,
            "type": self.event_type,
            "keys": self.key_count,
            "nav": self.nav_count,
            "clicks": self.click_count,
            "scroll": self.scroll_count,
            "duration_sec": round(self.duration, 1),
        }


class KoanActivityMonitor:
    """Фоновый мониторинг действий пользователя.

    Собирает:
    - Нажатия клавиш (счётчик, БЕЗ записи самих символов)
    - Клики мыши (счётчик + позиция)
    - Прокрутку (счётчик)
    - Активное окно (заголовок + процесс)

    Агрегирует в 30-секундные интервалы.
    Хранит последние N сводок для анализа размышлениями.
    """

    AGGREGATE_INTERVAL = 30    # Агрегация каждые N секунд
    MAX_EVENTS = 200           # Максимум хранимых событий
    WINDOW_POLL_INTERVAL = 2   # Опрос активного окна каждые N секунд
    DIGEST_EVENTS = 40         # Событий для генерации дайджеста

    def __init__(self, data_root: str):
        self.data_root = data_root
        self._activity_dir = Path(data_root) / "_activity"
        self._activity_dir.mkdir(parents=True, exist_ok=True)

        self._enabled = True
        self._running = False
        self._stop_event = threading.Event()

        # Потоки
        self._kb_listener = None
        self._mouse_listener = None
        self._aggregator_thread: Optional[threading.Thread] = None
        self._window_thread: Optional[threading.Thread] = None

        # Текущее окно
        self._current_window = ""
        self._current_process = ""
        self._lock = threading.Lock()

        # Текущий буфер (сбрасывается каждые AGGREGATE_INTERVAL сек)
        self._buf_keys = 0
        self._buf_nav = 0
        self._buf_clicks = 0
        self._buf_scroll = 0
        self._buf_start = time.time()

        # Агрегированные события
        self._events: List[ActivityEvent] = []

        # Сводка переключений окон
        self._window_switches: List[Dict] = []  # [{time, from, to}]
        self._MAX_SWITCHES = 100

        # Паузы (нет активности > 60 сек)
        self._last_input_time = time.time()
        self._PAUSE_THRESHOLD = 60  # секунд без ввода = пауза

        # Состояние мыши для polling (Win32 GetAsyncKeyState вместо pynput hooks)
        self._prev_lbutton = False
        self._prev_rbutton = False
        self._prev_mbutton = False
        self._prev_cursor_pos = (0, 0)  # для детекции scroll через смену позиции

        # ── Fullscreen detection ──
        self._is_fullscreen = False            # Текущее состояние
        self._fullscreen_debounce = 0          # Счётчик consecutive polls (дебаунс)
        self._fullscreen_callback = None       # Callback при смене состояния
        self._FULLSCREEN_DEBOUNCE = 2          # Нужно N подряд одинаковых poll'ов для переключения

        # ── Signal window (autonomy phase 1) ──
        # Опциональная подписка на короткоживущий буфер сырых сигналов.
        # Подключается извне через attach_signal_window(); сам монитор
        # остаётся работоспособным и без него (additive wiring).
        self._signal_window = None  # type: Optional[Any]
        self._signal_device_id = "host"

        # ── RG-7 host emitter (resource graph) ──
        # Подключается извне через attach_rg7_emitter(callable); при
        # window switch вызывает callable(process, title) для записи
        # device/application/surface нод хоста в граф ресурсов.
        self._rg7_emitter = None  # type: Optional[Any]

        log.ok("activity_monitor", "Монитор активности создан")

    # ═══════════════════════════════════════════
    #  Signal window wiring (autonomy)
    # ═══════════════════════════════════════════

    def attach_signal_window(self, signal_window, *, device_id: str = "host") -> None:
        """Подписать монитор на запись событий в SignalWindow.

        Передаём None чтобы отключить запись. Все вызовы write обёрнуты
        в try/except — отказ буфера никогда не должен ломать hot path
        активности пользователя.
        """
        self._signal_window = signal_window
        self._signal_device_id = device_id

    def attach_rg7_emitter(self, emitter) -> None:
        """Подписать монитор на RG-7 host emitter.

        emitter — callable(process: str, title: str) или None.
        Вызывается при каждом window switch. Все исключения глотаются.
        """
        self._rg7_emitter = emitter

    def _emit_signal(self, kind: str, payload: Dict[str, Any]) -> None:
        sw = self._signal_window
        if sw is None:
            return
        try:
            sw.write(
                kind=kind,
                ts=time.time(),
                source_device_id=self._signal_device_id,
                payload=payload,
                provenance={"emitter": "activity_monitor"},
            )
        except Exception:
            # Hot path: никаких исключений наружу.
            pass

    # ═══════════════════════════════════════════
    #  Управление
    # ═══════════════════════════════════════════

    def start(self):
        """Запустить мониторинг."""
        if self._running or not self._enabled:
            return

        self._running = True
        self._stop_event.clear()

        # Запуск слушателя клавиатуры через pynput
        # МЫШЬ: НЕ используем pynput mouse.Listener — он ставит
        # low-level Windows hook (SetWindowsHookEx) который перехватывает
        # КАЖДОЕ сообщение мыши и вызывает тяжёлые лаги/задержки.
        # Вместо этого опрашиваем GetAsyncKeyState в _window_poll_loop.
        try:
            from pynput import keyboard

            self._kb_listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=None,
            )
            self._kb_listener.daemon = True
            self._kb_listener.start()

            log.ok("activity_monitor", "Слушатель клавиатуры запущен (мышь: Win32 polling)")
        except ImportError:
            log.warn("activity_monitor", "pynput не установлен — мониторинг клавиатуры отключён")
        except Exception as e:
            log.warn("activity_monitor", f"Ошибка запуска слушателя клавиатуры: {e}")

        # Поток отслеживания активного окна
        self._window_thread = threading.Thread(
            target=self._window_poll_loop, daemon=True, name="koan-window-poll")
        self._window_thread.start()

        # Поток агрегации
        self._aggregator_thread = threading.Thread(
            target=self._aggregator_loop, daemon=True, name="koan-activity-agg")
        self._aggregator_thread.start()

        log.ok("activity_monitor", "Мониторинг активности запущен")

    def stop(self):
        """Остановить мониторинг."""
        if not self._running:
            return

        self._running = False
        self._stop_event.set()

        if self._kb_listener:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
            self._kb_listener = None

        # mouse_listener больше не используется (Win32 polling)
        self._mouse_listener = None

        if self._aggregator_thread and self._aggregator_thread.is_alive():
            self._aggregator_thread.join(timeout=3)
        if self._window_thread and self._window_thread.is_alive():
            self._window_thread.join(timeout=3)

        # Сохранить текущий буфер
        self._flush_buffer()

        log.ok("activity_monitor", "Мониторинг остановлен")

    # ═══════════════════════════════════════════
    #  Pause / Resume (для browser automation)
    # ═══════════════════════════════════════════

    def pause_listeners(self):
        """Приостановить pynput-слушатели (клавиатура).

        Используется при автоматизации браузера (Playwright),
        чтобы избежать конкуренции за Windows input hooks.
        Мышь уже не использует pynput (Win32 polling).
        """
        if self._kb_listener:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
            self._kb_listener = None

        log.log("activity_monitor", "Слушатель клавиатуры приостановлен (browser automation)")

    def resume_listeners(self):
        """Возобновить pynput-слушатель клавиатуры после паузы."""
        if not self._running or not self._enabled:
            return
        if self._kb_listener:
            return  # уже запущен

        try:
            from pynput import keyboard

            self._kb_listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=None,
            )
            self._kb_listener.daemon = True
            self._kb_listener.start()

            log.log("activity_monitor", "Слушатель клавиатуры возобновлён")
        except Exception as e:
            log.warn("activity_monitor", f"Ошибка возобновления слушателя: {e}")

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool):
        self._enabled = value
        if not value:
            self.stop()

    @property
    def is_running(self) -> bool:
        return self._running

    # ═══════════════════════════════════════════
    #  Fullscreen detection
    # ═══════════════════════════════════════════

    @property
    def is_fullscreen(self) -> bool:
        """True если foreground-окно в полноэкранном режиме."""
        return self._is_fullscreen

    def set_fullscreen_callback(self, callback):
        """Установить callback(is_fullscreen: bool) при смене состояния."""
        self._fullscreen_callback = callback

    def _check_fullscreen(self):
        """Проверить fullscreen с дебаунсом (вызывается из _window_poll_loop).

        Требует N подряд одинаковых результатов для переключения,
        чтобы избежать мерцания при Alt+Tab.
        """
        try:
            current = _is_foreground_fullscreen()

            if current != self._is_fullscreen:
                # Состояние пока не совпадает — копим дебаунс
                self._fullscreen_debounce += 1
                if self._fullscreen_debounce >= self._FULLSCREEN_DEBOUNCE:
                    _old = self._is_fullscreen
                    self._is_fullscreen = current
                    self._fullscreen_debounce = 0
                    log.action("activity_monitor",
                               f"🖥 Fullscreen {'ON' if current else 'OFF'}"
                               f" ({self._current_process})")
                    if self._fullscreen_callback:
                        try:
                            self._fullscreen_callback(current)
                        except Exception as e:
                            log.warn("activity_monitor",
                                     f"Fullscreen callback error: {e}")
                    self._emit_signal("system_event", {
                        "event_type": "fullscreen_changed",
                        "fullscreen": current,
                        "process": self._current_process,
                    })
            else:
                # Совпадает — сброс дебаунса
                self._fullscreen_debounce = 0
        except Exception:
            pass

    # ═══════════════════════════════════════════
    #  Callbacks от pynput
    # ═══════════════════════════════════════════

    def _on_key_press(self, key):
        """Callback при нажатии клавиши. Считаем, НЕ записываем символ."""
        if not self._running:
            return False  # Остановить listener
        self._last_input_time = time.time()

        key_str = str(key)
        with self._lock:
            if key_str in _NAV_KEYS:
                self._buf_nav += 1
            elif key_str not in _MODIFIER_KEYS:
                self._buf_keys += 1

        # Сигнал в SignalWindow: только класс события (nav/text/mod), без символа.
        if self._signal_window is not None:
            if key_str in _NAV_KEYS:
                key_class = "nav"
            elif key_str in _MODIFIER_KEYS:
                key_class = "modifier"
            else:
                key_class = "text"
            self._emit_signal(
                "key_event",
                {
                    "event_type": "key_press",
                    "key_class": key_class,
                    "process": self._current_process,
                    "window_title": (self._current_window or "")[:80],
                },
            )

    # _on_mouse_click / _on_mouse_scroll — УДАЛЕНЫ.
    # Мышь отслеживается через Win32 GetAsyncKeyState в _poll_mouse_state()
    # вместо pynput mouse.Listener (который ставил low-level hook и вызывал лаги).

    # ═══════════════════════════════════════════
    #  Фоновые потоки
    # ═══════════════════════════════════════════

    def _poll_mouse_state(self):
        """Опросить состояние мыши через Win32 API (без hooks).

        Вызывается из _window_poll_loop каждые 2 секунды.
        Детектирует клики по переходу кнопки из не-нажатой в нажатую.
        """
        try:
            user32 = ctypes.windll.user32
            # VK_LBUTTON=0x01, VK_RBUTTON=0x02, VK_MBUTTON=0x04
            lb = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            rb = bool(user32.GetAsyncKeyState(0x02) & 0x8000)
            mb = bool(user32.GetAsyncKeyState(0x04) & 0x8000)

            clicks = 0
            if lb and not self._prev_lbutton:
                clicks += 1
                self._emit_signal("mouse_event", {
                    "event_type": "click", "button": "left",
                    "process": self._current_process,
                })
            if rb and not self._prev_rbutton:
                clicks += 1
                self._emit_signal("mouse_event", {
                    "event_type": "click", "button": "right",
                    "process": self._current_process,
                })
            if mb and not self._prev_mbutton:
                clicks += 1
                self._emit_signal("mouse_event", {
                    "event_type": "click", "button": "middle",
                    "process": self._current_process,
                })

            self._prev_lbutton = lb
            self._prev_rbutton = rb
            self._prev_mbutton = mb

            if clicks > 0:
                self._last_input_time = time.time()
                with self._lock:
                    self._buf_clicks += clicks

            # Scroll detection: нет прямого GetAsyncKeyState для скролла,
            # но движение курсора = активность пользователя
            try:
                pt = ctypes.wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                pos = (pt.x, pt.y)
                if pos != self._prev_cursor_pos:
                    self._last_input_time = time.time()
                    self._prev_cursor_pos = pos
            except Exception:
                pass

        except Exception:
            pass

    def _window_poll_loop(self):
        """Опрос активного окна и мыши каждые WINDOW_POLL_INTERVAL секунд."""
        while not self._stop_event.is_set():
            try:
                # Опрос мыши через Win32 (вместо pynput hooks)
                self._poll_mouse_state()

                # Fullscreen detection (с дебаунсом)
                self._check_fullscreen()

                info = _get_foreground_window_info()
                new_title = info.get("title", "")
                new_process = info.get("process", "")

                if new_title != self._current_window and new_title:
                    # Переключение окна
                    old = self._current_window
                    self._current_window = new_title
                    self._current_process = new_process

                    if old:  # Не логируем первое определение
                        switch = {
                            "time": datetime.now().strftime("%H:%M:%S"),
                            "from": old[:60],
                            "to": new_title[:60],
                            "process": new_process,
                        }
                        self._window_switches.append(switch)
                        if len(self._window_switches) > self._MAX_SWITCHES:
                            self._window_switches = self._window_switches[-self._MAX_SWITCHES:]
                        self._emit_signal("system_event", {
                            "event_type": "window_switch",
                            "from_title": old[:80],
                            "to_title": new_title[:80],
                            "process": new_process,
                        })
                        # RG-7: feed resource graph (host)
                        emitter = self._rg7_emitter
                        if emitter is not None:
                            try:
                                emitter(new_process, new_title)
                            except Exception:
                                pass
                elif not self._current_window and new_title:
                    self._current_window = new_title
                    self._current_process = new_process
                    # RG-7: первое определение тоже шлём
                    emitter = self._rg7_emitter
                    if emitter is not None:
                        try:
                            emitter(new_process, new_title)
                        except Exception:
                            pass

            except Exception:
                pass

            self._stop_event.wait(timeout=self.WINDOW_POLL_INTERVAL)

    def _aggregator_loop(self):
        """Агрегация буфера каждые AGGREGATE_INTERVAL секунд."""
        while not self._stop_event.is_set():
            self._stop_event.wait(timeout=self.AGGREGATE_INTERVAL)
            if self._stop_event.is_set():
                break
            self._flush_buffer()

    def _flush_buffer(self):
        """Сбросить буфер в агрегированное событие."""
        with self._lock:
            keys = self._buf_keys
            nav = self._buf_nav
            clicks = self._buf_clicks
            scroll = self._buf_scroll
            self._buf_keys = 0
            self._buf_nav = 0
            self._buf_clicks = 0
            self._buf_scroll = 0
            start = self._buf_start
            self._buf_start = time.time()

        # Создаём событие только если была активность
        if keys == 0 and nav == 0 and clicks == 0 and scroll == 0:
            return

        evt = ActivityEvent(
            window_title=self._current_window,
            process=self._current_process,
        )
        evt.key_count = keys
        evt.nav_count = nav
        evt.click_count = clicks
        evt.scroll_count = scroll
        evt.duration = time.time() - start
        evt.classify()

        self._events.append(evt)
        if len(self._events) > self.MAX_EVENTS:
            self._events = self._events[-self.MAX_EVENTS:]

    # ═══════════════════════════════════════════
    #  API для внешних модулей
    # ═══════════════════════════════════════════

    def get_recent_events(self, last_n: int = 20) -> List[Dict]:
        """Последние N агрегированных событий."""
        return [e.to_dict() for e in self._events[-last_n:]]

    def get_window_switches(self, last_n: int = 20) -> List[Dict]:
        """Последние переключения окон."""
        return self._window_switches[-last_n:]

    def get_current_window(self) -> Dict[str, str]:
        """Текущее активное окно."""
        return {
            "title": self._current_window,
            "process": self._current_process,
        }

    def is_user_idle(self) -> bool:
        """Пользователь бездействует (нет ввода > PAUSE_THRESHOLD секунд)."""
        return (time.time() - self._last_input_time) > self._PAUSE_THRESHOLD

    def seconds_since_last_input(self) -> float:
        """Секунд с последнего ввода."""
        return time.time() - self._last_input_time

    def get_digest(self, last_n: int = None) -> str:
        """Текстовая сводка активности пользователя для LLM.

        Возвращает компактное описание: в каких приложениях работал,
        что делал (набор текста/навигация/клики), сколько времени.
        """
        if last_n is None:
            last_n = self.DIGEST_EVENTS
        events = self._events[-last_n:]
        if not events:
            idle_sec = self.seconds_since_last_input()
            if idle_sec > 60:
                return f"Пользователь бездействует уже {int(idle_sec)}с."
            return "Нет данных об активности пользователя."

        # Агрегация по приложениям
        app_stats: Dict[str, Dict] = defaultdict(lambda: {
            "keys": 0, "nav": 0, "clicks": 0, "scroll": 0,
            "duration": 0.0, "events": 0,
        })

        total_keys = 0
        total_clicks = 0
        total_duration = 0.0

        for e in events:
            app = e.process or "unknown"
            s = app_stats[app]
            s["keys"] += e.key_count
            s["nav"] += e.nav_count
            s["clicks"] += e.click_count
            s["scroll"] += e.scroll_count
            s["duration"] += e.duration
            s["events"] += 1
            total_keys += e.key_count
            total_clicks += e.click_count
            total_duration += e.duration

        # Формируем текст
        lines = []
        time_range = ""
        if events:
            first_t = datetime.fromtimestamp(events[0].timestamp).strftime("%H:%M")
            last_t = datetime.fromtimestamp(events[-1].timestamp).strftime("%H:%M")
            time_range = f" ({first_t}–{last_t})"

        lines.append(f"Активность пользователя{time_range}:")

        # Сортируем по времени
        for app, s in sorted(app_stats.items(), key=lambda x: -x[1]["duration"]):
            dur = int(s["duration"])
            parts = []
            if s["keys"] > 0:
                parts.append(f"набор текста ({s['keys']} клавиш)")
            if s["nav"] > 0:
                parts.append(f"навигация ({s['nav']})")
            if s["clicks"] > 0:
                parts.append(f"клики ({s['clicks']})")
            if s["scroll"] > 0:
                parts.append(f"прокрутка ({s['scroll']})")

            activity_str = ", ".join(parts) if parts else "активность"
            lines.append(f"  • {app} ({dur}с): {activity_str}")

        # Переключения окон
        recent_switches = self._window_switches[-5:]
        if recent_switches:
            lines.append("Переключения окон:")
            for sw in recent_switches:
                lines.append(f"  {sw['time']}: {sw['from'][:40]} → {sw['to'][:40]}")

        # Текущее состояние
        idle_sec = self.seconds_since_last_input()
        if idle_sec > 10:
            lines.append(f"Сейчас: бездействует {int(idle_sec)}с")
        else:
            lines.append(f"Сейчас: активен в {self._current_process or 'неизвестно'}")

        return "\n".join(lines)

    def get_status(self) -> Dict[str, Any]:
        """Статус монитора."""
        return {
            "enabled": self._enabled,
            "running": self._running,
            "total_events": len(self._events),
            "total_switches": len(self._window_switches),
            "current_window": self._current_window[:80],
            "current_process": self._current_process,
            "idle_seconds": round(self.seconds_since_last_input(), 1),
            "is_idle": self.is_user_idle(),
            "is_fullscreen": self._is_fullscreen,
        }

    def get_summary(self, last_n: int = 20) -> Dict[str, Any]:
        """Сводка для инструмента activity_summary."""
        events = self.get_recent_events(last_n)
        switches = self.get_window_switches(10)
        current = self.get_current_window()
        digest = self.get_digest(last_n)

        return {
            "success": True,
            "digest": digest,
            "current_window": current,
            "recent_events": events,
            "recent_switches": switches,
            "idle_seconds": round(self.seconds_since_last_input(), 1),
            "total_events_recorded": len(self._events),
        }

    def save_daily_log(self):
        """Сохранить дневной лог активности в файл."""
        if not self._events:
            return

        today = datetime.now().strftime("%Y-%m-%d")
        log_file = self._activity_dir / f"activity_{today}.json"

        data = {
            "date": today,
            "events": [e.to_dict() for e in self._events],
            "window_switches": self._window_switches,
            "saved_at": datetime.now().isoformat(),
        }

        try:
            # Если файл есть — дописываем
            existing = []
            if log_file.exists():
                try:
                    with open(log_file, "r", encoding="utf-8") as f:
                        old = json.load(f)
                    existing = old.get("events", [])
                except Exception:
                    pass

            data["events"] = existing + data["events"]

            with open(log_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            log.ok("activity_monitor", f"Дневной лог сохранён: {log_file.name}")
        except Exception as e:
            log.warn("activity_monitor", f"Ошибка сохранения лога: {e}")
