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


class SubmissionRejected(RuntimeError):
    """Certain rejection: no item entered the pool queue."""


class UnknownContourRejected(SubmissionRejected, KeyError):
    """Certain rejection for a contour which does not exist."""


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
    cancelled_before_start: bool = field(default=False, compare=False)
    _admitted: bool = field(default=False, compare=False)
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
        stop_event: Optional[threading.Event] = None,
        admission_lock: Optional[threading.Lock] = None,
    ) -> None:
        if max_parallel < 1:
            raise ValueError(
                f"max_parallel must be >=1, got {max_parallel}",
            )
        self.name = name
        self.max_parallel = max_parallel
        self.respect_chat_hold = respect_chat_hold
        self.gate = gate
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._admission_lock = admission_lock if admission_lock is not None else threading.Lock()

        self._heap: List[_PoolItem] = []
        self._cv = threading.Condition()
        self._seq = itertools.count()
        self._stopped = False
        self._chat_hold = threading.Event()
        self._chat_hold.set()  # set = пропускаем; clear = ждём

        self._workers: List[threading.Thread] = []
        self._exits: List[threading.Event] = []
        self._active: int = 0
        self._lock_active = threading.Lock()

    # ── public API ──────────────────────────────────────────────

    def start(self) -> None:
        for i in range(self.max_parallel):
            if self._stop_event.is_set():
                return
            exited = threading.Event()
            t = threading.Thread(
                target=self._run, args=(exited,), daemon=True,
                name=f"koan-{self.name}-{i}",
            )
            # Custody precedes dispatch, including a start() that raises after
            # dispatching. A failed start with no exit witness stays unknown.
            self._workers.append(t)
            self._exits.append(exited)
            t.start()

    def request_stop(self) -> None:
        self._stopped = True
        self._chat_hold.set()
        # Never wait for startup or another holder of the queue lock. The
        # worker's timed condition wait also observes the stop event.
        if self._cv.acquire(blocking=False):
            try:
                self._cv.notify_all()
            finally:
                self._cv.release()

    @staticmethod
    def _cancel_item(item: _PoolItem) -> None:
        item.cancelled_before_start = True
        item.error = RuntimeError("contour-pool-stopped")
        item.completed_at = time.time()
        item.done_event.set()

    def _cancel_pending(self, deadline: Optional[float] = None) -> bool:
        """Caller owns _cv; only internal events, never user callbacks."""
        while self._heap:
            if deadline is not None and time.monotonic() >= deadline:
                return False
            self._cancel_item(heapq.heappop(self._heap))
        return True

    def _run(self, exited: threading.Event) -> None:
        try:
            self._loop()
        finally:
            exited.set()

    def _admit_item(self, item: _PoolItem) -> bool:
        # This commit is mutually exclusive with the pool's stop seal. An
        # admitted callback may start after sealing; callbacks hold no mutex.
        with self._admission_lock:
            if self._stop_event.is_set():
                return False
            item._admitted = True
            item.started_at = time.time()
            return True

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
            with self._admission_lock:
                if self._stop_event.is_set():
                    raise SubmissionRejected("ContourPool is stopped")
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
            if self._stop_event.is_set():
                return

            # 2. Достаём следующий item.
            with self._cv:
                while not self._heap and not self._stop_event.is_set():
                    self._cv.wait(timeout=0.1)
                if self._stop_event.is_set():
                    self._cancel_pending()
                    return
                if not self._heap:
                    continue
                item = heapq.heappop(self._heap)

            # 3. Двойная проверка: если chat_hold взвели после pop —
            #    снова ждём. Item не теряется, мы держим его локально.
            if self.respect_chat_hold and not self._chat_hold.is_set():
                self._chat_hold.wait()
                if self._stop_event.is_set():
                    self._cancel_item(item)
                    return

            # 4. Выполняем.
            with self._lock_active:
                self._active += 1
            try:
                if self.gate is not None and item.lock_key:
                    with self.gate.guard(item.lock_key):
                        if self._admit_item(item):
                            item.result = item.worker()
                        else:
                            self._cancel_item(item)
                else:
                    if self._admit_item(item):
                        item.result = item.worker()
                    else:
                        self._cancel_item(item)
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
        self._stop_event = threading.Event()
        self._admission_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._startup_settled = threading.Event()
        self._startup_settled.set()
        self._start_claimed = False
        self._lanes: Dict[str, _ContourLane] = {
            name: _ContourLane(
                name, mp, respect_chat_hold=(name in hold), gate=gate,
                stop_event=self._stop_event,
                admission_lock=self._admission_lock,
            )
            for name, mp in max_parallel_by_contour.items()
        }
        self._started = False

    # ── lifecycle ───────────────────────────────────────────────

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._stop_event.is_set():
                raise RuntimeError("ContourPool cannot restart after stop")
            if self._start_claimed:
                return
            self._start_claimed = True
            self._startup_settled.clear()
        try:
            for lane in self._lanes.values():
                lane.start()
            self._started = not self._stop_event.is_set()
        except BaseException:
            self.request_stop()
            raise
        finally:
            if self._stop_event.is_set():
                self._started = False
            self._startup_settled.set()

    def request_stop(self) -> None:
        """Seal callback/submit admission and signal every lane, without joins."""
        self._request_stop()

    def _request_stop(self, deadline: Optional[float] = None) -> bool:
        if deadline is None:
            acquired = self._admission_lock.acquire()
        else:
            acquired = self._admission_lock.acquire(
                timeout=max(0.0, deadline - time.monotonic()),
            )
        if not acquired:
            return False
        try:
            self._stop_event.set()
        finally:
            self._admission_lock.release()
        self._started = False
        for lane in self._lanes.values():
            lane.request_stop()
        return True

    def stop(self, *, timeout: float = 5.0) -> bool:
        """Return True only with settled startup and proven worker exit.

        One monotonic deadline covers startup, the lifecycle lock and all joins.
        False retains custody and permits a later drain attempt.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._request_stop(deadline):
            return False
        remaining = lambda: max(0.0, deadline - time.monotonic())
        if not self._lifecycle_lock.acquire(timeout=remaining()):
            return False
        try:
            # Synchronize with start's claim before trusting the settled event.
            settled = self._startup_settled
        finally:
            self._lifecycle_lock.release()
        if not settled.wait(remaining()):
            return False
        drained = True
        for lane in self._lanes.values():
            if not lane._cv.acquire(timeout=remaining()):
                drained = False
                continue
            try:
                if not lane._cancel_pending(deadline):
                    drained = False
            finally:
                lane._cv.release()
        for lane in self._lanes.values():
            for worker, exited in zip(lane._workers, lane._exits):
                if worker is threading.current_thread():
                    drained = False
                    continue
                try:
                    worker.join(timeout=remaining())
                    if worker.is_alive() or not exited.is_set():
                        drained = False
                except BaseException:
                    drained = False
        return drained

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
            raise UnknownContourRejected(f"Unknown contour: {contour!r}")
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
