"""contour_pool.py — раздельные пулы исполнения по контурам.

Два независимых пула задач: `conscious` и `subconscious`. Каждый
ограничен своим `max_parallel` (из `ContourConfig`). Внутри пула
порядок определяется приоритетом задачи (low/normal/high).

Пулы НЕ блокируют друг друга. `chat_hold()` приостанавливает
ТОЛЬКО subconscious-пул (фон уступает GUI), conscious продолжает
работу как обычно.

Архитектурный принцип:
- Этот модуль — чистый примитив координации. Не знает про LLM,
  провайдеров, конкретные виды задач. Только: контур, приоритет,
  worker-callable, max_parallel, chat_hold.
- Поверх него UnifiedExecutor (TC-7) подцепит реальные обработчики.

Пример:

    pool = ContourPool({
        "conscious": 1,    # max_parallel
        "subconscious": 2,
    })
    pool.start()

    pool.submit("conscious", priority="high",
                worker=lambda: do_user_task())
    pool.submit("subconscious", priority="normal",
                worker=lambda: do_reflection())

    pool.chat_hold()        # фон встаёт, GUI продолжает
    pool.resume()           # фон возобновляется

    pool.stop()             # graceful shutdown
"""
from __future__ import annotations

import heapq
import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from model_gate import ModelGate


# Приоритет задачи → числовое значение (меньше = раньше).
_PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


def _priority_value(priority: str) -> int:
    return _PRIORITY_ORDER.get((priority or "").strip().lower(), 1)


@dataclass(order=True)
class _PoolItem:
    """Элемент очереди пула. Сортируется по (priority, seq)."""
    priority: int
    seq: int
    worker: Callable[[], Any] = field(compare=False)
    label: str = field(default="", compare=False)
    lock_key: str = field(default="", compare=False)
    submitted_at: float = field(default_factory=time.time, compare=False)
    started_at: Optional[float] = field(default=None, compare=False)
    completed_at: Optional[float] = field(default=None, compare=False)
    result: Any = field(default=None, compare=False)
    error: Optional[BaseException] = field(default=None, compare=False)
    done_event: threading.Event = field(
        default_factory=threading.Event, compare=False,
    )


class _ContourLane:
    """Один пул-канал: очередь + N воркер-потоков + chat_hold gate."""

    def __init__(
        self,
        name: str,
        max_parallel: int,
        *,
        respect_chat_hold: bool,
        gate: Optional[ModelGate] = None,
    ) -> None:
        if max_parallel < 1:
            raise ValueError(
                f"max_parallel must be >=1, got {max_parallel}",
            )
        self.name = name
        self.max_parallel = max_parallel
        self.respect_chat_hold = respect_chat_hold
        self.gate = gate

        self._heap: List[_PoolItem] = []
        self._cv = threading.Condition()
        self._seq = itertools.count()
        self._stopped = False
        self._chat_hold = threading.Event()
        self._chat_hold.set()  # set = пропускаем; clear = ждём

        self._workers: List[threading.Thread] = []
        self._active: int = 0
        self._lock_active = threading.Lock()

    # ── public API ──────────────────────────────────────────────

    def start(self) -> None:
        for i in range(self.max_parallel):
            t = threading.Thread(
                target=self._loop, daemon=True,
                name=f"koan-{self.name}-{i}",
            )
            t.start()
            self._workers.append(t)

    def stop(self, *, timeout: float = 5.0) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify_all()
        # Снимаем chat_hold, чтобы воркеры могли проснуться и выйти.
        self._chat_hold.set()
        for t in self._workers:
            t.join(timeout=timeout)

    def submit(
        self,
        worker: Callable[[], Any],
        *,
        priority: str = "normal",
        label: str = "",
        lock_key: str = "",
    ) -> _PoolItem:
        item = _PoolItem(
            priority=_priority_value(priority),
            seq=next(self._seq),
            worker=worker,
            label=label,
            lock_key=lock_key,
        )
        with self._cv:
            heapq.heappush(self._heap, item)
            self._cv.notify()
        return item

    def chat_hold(self) -> None:
        if self.respect_chat_hold:
            self._chat_hold.clear()

    def resume(self) -> None:
        if self.respect_chat_hold:
            self._chat_hold.set()

    @property
    def pending(self) -> int:
        with self._cv:
            return len(self._heap)

    @property
    def active(self) -> int:
        with self._lock_active:
            return self._active

    @property
    def is_held(self) -> bool:
        return self.respect_chat_hold and not self._chat_hold.is_set()

    # ── worker loop ─────────────────────────────────────────────

    def _loop(self) -> None:
        while True:
            # 1. Ждём chat_hold (если нас он касается).
            if self.respect_chat_hold:
                self._chat_hold.wait()
            if self._stopped:
                return

            # 2. Достаём следующий item.
            with self._cv:
                while not self._heap and not self._stopped:
                    self._cv.wait(timeout=0.1)
                if self._stopped and not self._heap:
                    return
                if not self._heap:
                    continue
                item = heapq.heappop(self._heap)

            # 3. Двойная проверка: если chat_hold взвели после pop —
            #    снова ждём. Item не теряется, мы держим его локально.
            if self.respect_chat_hold and not self._chat_hold.is_set():
                self._chat_hold.wait()
                if self._stopped:
                    return

            # 4. Выполняем.
            with self._lock_active:
                self._active += 1
            item.started_at = time.time()
            try:
                if self.gate is not None and item.lock_key:
                    with self.gate.guard(item.lock_key):
                        item.result = item.worker()
                else:
                    item.result = item.worker()
            except BaseException as exc:  # noqa: BLE001
                item.error = exc
            finally:
                item.completed_at = time.time()
                item.done_event.set()
                with self._lock_active:
                    self._active -= 1


class ContourPool:
    """Координатор двух (или более) контурных пулов.

    Args:
        max_parallel_by_contour: dict {contour_name: max_parallel}.
        chat_hold_contours:      какие контуры обязаны слушать
                                 chat_hold (по умолчанию только
                                 subconscious — conscious не уступает
                                 GUI, потому что conscious — это и
                                 есть GUI).
        gate:                    Общий ModelGate для сериализации
                                 по разделяемым ресурсам (имени LLM-модели).
                                 Если задан — submit() принимает
                                 lock_key, и одинаковые ключи в
                                 разных lane'ах сериализуются.
                                 None — лэйны независимы.
    """

    DEFAULT_CHAT_HOLD: frozenset[str] = frozenset({"subconscious"})

    def __init__(
        self,
        max_parallel_by_contour: Dict[str, int],
        *,
        chat_hold_contours: Optional[frozenset[str]] = None,
        gate: Optional[ModelGate] = None,
    ) -> None:
        if not max_parallel_by_contour:
            raise ValueError("max_parallel_by_contour must be non-empty")
        hold = (chat_hold_contours
                if chat_hold_contours is not None
                else self.DEFAULT_CHAT_HOLD)
        self._gate = gate
        self._lanes: Dict[str, _ContourLane] = {
            name: _ContourLane(
                name, mp, respect_chat_hold=(name in hold), gate=gate,
            )
            for name, mp in max_parallel_by_contour.items()
        }
        self._started = False

    # ── lifecycle ───────────────────────────────────────────────

    def start(self) -> None:
        if self._started:
            return
        for lane in self._lanes.values():
            lane.start()
        self._started = True

    def stop(self, *, timeout: float = 5.0) -> None:
        if not self._started:
            return
        for lane in self._lanes.values():
            lane.stop(timeout=timeout)
        self._started = False

    # ── submit ──────────────────────────────────────────────────

    def submit(
        self,
        contour: str,
        worker: Callable[[], Any],
        *,
        priority: str = "normal",
        label: str = "",
        lock_key: str = "",
    ) -> _PoolItem:
        lane = self._lanes.get(contour)
        if lane is None:
            raise KeyError(f"Unknown contour: {contour!r}")
        return lane.submit(
            worker, priority=priority, label=label, lock_key=lock_key,
        )

    # ── chat_hold semantics ─────────────────────────────────────

    def chat_hold(self) -> None:
        """Приостановить пулы, помеченные как chat-hold-aware
        (по умолчанию только subconscious)."""
        for lane in self._lanes.values():
            lane.chat_hold()

    def resume(self) -> None:
        """Возобновить все приостановленные пулы."""
        for lane in self._lanes.values():
            lane.resume()

    # ── observability ───────────────────────────────────────────

    def stats(self) -> Dict[str, Dict[str, Any]]:
        return {
            name: {
                "max_parallel": lane.max_parallel,
                "pending": lane.pending,
                "active": lane.active,
                "held": lane.is_held,
                "respects_chat_hold": lane.respect_chat_hold,
            }
            for name, lane in self._lanes.items()
        }
