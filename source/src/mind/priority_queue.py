"""
Priority Queue — единая очередь действий Koan с приоритетами.

Заменяет двойную архитектуру (GUI agent loop + background reflections loop)
единым приоритетным потоком. Каждое действие — ActionItem с приоритетом P0-P5.

P0 CRITICAL:       user stop / emergency
P1 USER_IMMEDIATE:  quick user task (review → execute → verify)
P2 USER_CHAIN:      sub-steps of current user task
P3 USER_SCHEDULED:  big tasks approved by user ("делай в фоне")
P4 BACKGROUND:      reflections, learn, digest, review
P5 MAINTENANCE:     housekeep, audit, rebalance

Архитектурный roadmap: docs/ROADMAP_v4_unified_loop.md
"""

import threading
import time
import json
from enum import IntEnum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

from agent_run_state import bounded_copy


# ═══════════════════════════════════════════════
#  Priority levels
# ═══════════════════════════════════════════════

class Priority(IntEnum):
    """Приоритеты действий. Меньше число = выше приоритет."""
    CRITICAL = 0          # User stop, emergency
    USER_IMMEDIATE = 1    # Quick user task (review → execute → verify)
    USER_CHAIN = 2        # Sub-steps of current user task
    USER_SCHEDULED = 3    # Big tasks approved by user
    BACKGROUND = 4        # Reflections, learn, digest
    MAINTENANCE = 5       # Housekeep, audit, rebalance


# ═══════════════════════════════════════════════
#  Action Item
# ═══════════════════════════════════════════════

@dataclass
class ActionItem:
    """Единица работы в очереди. Все действия Koan — это ActionItem."""

    id: int
    priority: Priority
    action_type: str          # "user_review", "execute", "verify", "reflect", ...
    payload: Dict[str, Any]   # Task-specific data

    # Chain: связь с родительским действием
    parent_id: Optional[int] = None
    chain_id: Optional[int] = None    # ID цепочки (первый action в серии)

    # Lifecycle
    status: str = "pending"           # pending, running, paused, done, failed, cancelled
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None

    # Saved state (for pause/resume)
    state: Dict[str, Any] = field(default_factory=dict)

    # SSE channel for output
    channel: str = "background"       # "user", "background", "system"

    # Result after completion
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    _user_image_lease: Any = field(default=None, repr=False, compare=False)

    def close_user_image(self):
        if self._user_image_lease is not None:
            self._user_image_lease.close()

    def to_dict(self) -> Dict[str, Any]:
        """Сериализация для SSE/Feed."""
        return {
            "id": self.id,
            "priority": self.priority.name,
            "priority_value": int(self.priority),
            "action_type": self.action_type,
            "status": self.status,
            "channel": self.channel,
            "parent_id": self.parent_id,
            "chain_id": self.chain_id,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }


# ═══════════════════════════════════════════════
#  Priority Queue
# ═══════════════════════════════════════════════

@dataclass(eq=False)
class _BodyCandidate:
    """Exact unpublished custody; never an ordinary queue item."""

    action: ActionItem
    host: Any
    executor: Any
    controller: Any = None
    binding: Any = None
    entry: Any = None
    cancel: Any = None
    published: bool = False
    uncertain: bool = False


def _body_action_snapshot(action):
    """Bounded value-only snapshot; no host/provider callbacks."""
    if type(action) is not ActionItem or type(action.payload) is not dict:
        raise RuntimeError('body-publication-unavailable')
    return json.dumps(bounded_copy([action.action_type, action.channel, action.payload,
        getattr(action, 'metadata', {}), action._user_image_lease is None]), sort_keys=True,
        ensure_ascii=True, allow_nan=False, separators=(',', ':'))


class KoanPriorityQueue:
    """Thread-safe приоритетная очередь действий.

    Особенности:
    - pop() возвращает элемент с наивысшим приоритетом (наименьший P)
    - При равном приоритете — FIFO (по created_at)
    - pause_below() приостанавливает все элементы с приоритетом ≥ заданного
    - preempt_event: сигнал executor-у что пришло что-то более приоритетное
    - MAX_SIZE: защита от переполнения (отбрасывает MAINTENANCE при переполнении)
    """

    MAX_SIZE = 10000  # Защита от unbounded growth

    def __init__(self):
        self._lock = threading.Lock()
        self._items: List[ActionItem] = []
        self._running: Optional[ActionItem] = None  # Текущий выполняемый
        self._counter = 0  # Для генерации ID
        self._continuation_waiters = {}
        self._continuation_cancellations = {}
        self._body_candidates = {}
        self._body_publication_stopped = False
        self._not_empty = threading.Event()  # Сигнал: есть работа
        self.preempt_event = threading.Event()  # Сигнал: нужна preemption

    def _seal_body_publication(self):
        # Stop takes Q alone and releases it before host close/drain.
        with self._lock:
            self._body_publication_stopped = True

    def _prepare_body_action(self, host, payload, chain_id=None):
        with self._lock:
            if (self._body_publication_stopped or
                    len(self._body_candidates) + sum(i.status == 'pending' for i in self._items)
                    >= self.MAX_SIZE):
                raise RuntimeError('body-publication-unavailable')
            self._counter += 1
            action = ActionItem(self._counter, Priority.USER_IMMEDIATE, 'user_message',
                                payload, chain_id=chain_id, channel='user')
            candidate = _BodyCandidate(action, host, host.executor,
                                       controller=host._delivery_policy)
            self._body_candidates[action.id] = candidate
            return candidate

    def _commit_body_action(self, candidate, binding, entry, cancel):
        # Caller holds L -> gate -> host CV -> admission. No callbacks under Q.
        with self._lock:
            action = candidate.action
            if (self._body_candidates.get(action.id) is not candidate
                    or candidate.published or candidate.uncertain
                    or self._body_publication_stopped or action.status != 'pending'
                    or candidate.binding is not binding or candidate.entry is not entry
                    or candidate.cancel is not cancel
                    or getattr(action, '_body_bound_entry', None) is not entry
                    or getattr(binding, '_retained_entry', None) is not entry
                    or getattr(binding, '_queue', None) is not self
                    or id(action) not in self._continuation_cancellations
                    or sum(i.status == 'pending' for i in self._items) >= self.MAX_SIZE):
                raise RuntimeError('body-publication-unavailable')
            registration = self._continuation_cancellations[id(action)]
            if registration[0] is not action or registration[1] is not cancel:
                raise RuntimeError('body-publication-unavailable')
            # Sorting/signalling may fail. No item is visible until they succeed;
            # a waiter woken by set() still needs Q before it can pop anything.
            items = sorted([*self._items, action], key=lambda i: (i.priority, i.created_at))
            if _body_action_snapshot(action) != binding.admission:
                raise RuntimeError('body-publication-unavailable')
            was_ready, was_preempt = self._not_empty.is_set(), self.preempt_event.is_set()
            try:
                self._not_empty.set()
                if self._running and action.priority < self._running.priority:
                    self.preempt_event.set()
            except BaseException:
                if not was_ready:
                    self._not_empty.clear()
                if not was_preempt:
                    self.preempt_event.clear()
                raise
            self._items = items  # Publication linearization point under Q.
            candidate.published = True
            del self._body_candidates[action.id]

    def _cancel_body_candidate(self, candidate):
        with self._lock:
            if self._body_candidates.get(candidate.action.id) is candidate and not candidate.published:
                candidate.action.status = 'cancelled'
                candidate.action.completed_at = time.time()

    def _finish_body_candidate(self, candidate, *, uncertain=False):
        with self._lock:
            if self._body_candidates.get(candidate.action.id) is candidate:
                candidate.uncertain = uncertain
                if not uncertain:
                    del self._body_candidates[candidate.action.id]

    def push(self, priority: Priority, action_type: str,
             payload: Dict[str, Any] = None,
             parent_id: int = None, chain_id: int = None,
             channel: str = "background", user_image_lease=None) -> ActionItem:
        """Добавить действие в очередь. Возвращает созданный ActionItem."""
        try:
            return self._push_owned(priority, action_type, payload, parent_id, chain_id,
                                    channel, user_image_lease)
        except BaseException:
            if user_image_lease is not None:
                user_image_lease.close()
            raise

    def _push_owned(self, priority, action_type, payload, parent_id, chain_id,
                    channel, user_image_lease):
        with self._lock:
            self._counter += 1
            item = ActionItem(
                id=self._counter,
                priority=priority,
                action_type=action_type,
                payload=payload or {},
                parent_id=parent_id,
                chain_id=chain_id,
                channel=channel,
                _user_image_lease=user_image_lease,
            )
            self._items.append(item)
            self._items.sort(key=lambda x: (x.priority, x.created_at))
            self._not_empty.set()

            # Overflow protection: сбрасываем MAINTENANCE при переполнении
            pending = [i for i in self._items if i.status == "pending"]
            if len(pending) > self.MAX_SIZE:
                for i in reversed(self._items):
                    if i.status == "pending" and i.priority == Priority.MAINTENANCE:
                        i.close_user_image()
                        i.status = "cancelled"
                        i.completed_at = time.time()
                        if len([x for x in self._items if x.status == "pending"]) <= self.MAX_SIZE:
                            break

            # Preemption: если пришло что-то приоритетнее текущего
            if self._running and item.priority < self._running.priority:
                self.preempt_event.set()

        return item

    def pop(self, timeout: float = None) -> Optional[ActionItem]:
        """Получить следующий элемент для выполнения.

        Блокирует до timeout секунд если очередь пуста.
        Пропускает paused элементы.
        """
        if timeout and not self._not_empty.wait(timeout=timeout):
            return None

        with self._lock:
            for i, item in enumerate(self._items):
                if item.status == "pending":
                    item.status = "running"
                    item.started_at = time.time()
                    self._running = item
                    self._items.pop(i)
                    self.preempt_event.clear()
                    if not any(it.status == "pending" for it in self._items):
                        self._not_empty.clear()
                    return item
            self._not_empty.clear()
        return None

    def complete(self, item_id: int, result: Dict = None, error: str = None):
        """Пометить действие как завершённое."""
        with self._lock:
            if self._running and self._running.id == item_id:
                self._running.close_user_image()
                self._running.status = "failed" if error else "done"
                self._running.completed_at = time.time()
                self._running.result = result
                self._running.error = error
                self._running = None

    def pause_current(self) -> Optional[ActionItem]:
        """Приостановить текущее выполняоане действие.

        Возвращает приостановленный ActionItem (с сохранённым state)
        или None если ничего не выполняется.
        """
        with self._lock:
            if self._running:
                self._running.close_user_image()
                self._running.status = "paused"
                paused = self._running
                # Вставляем обратно в очередь
                self._items.append(paused)
                self._items.sort(key=lambda x: (x.priority, x.created_at))
                self._running = None
                return paused
        return None

    def resume_paused(self):
        """Возобновить все приостановленные действия (status: paused → pending)."""
        with self._lock:
            for item in self._items:
                if item.status == "paused":
                    item.status = "pending"
            if any(it.status == "pending" for it in self._items):
                self._not_empty.set()

    def _bind_continuation(self, action, cancel):
        with self._lock:
            self._continuation_cancellations[id(action)] = (action, cancel)

    def _unbind_continuation(self, action):
        with self._lock:
            self._continuation_cancellations.pop(id(action), None)
            self._continuation_waiters.pop(id(action), None)

    def _detach_continuation(self, action):
        with self._lock:
            if self._running is not action:
                raise RuntimeError('body-host-action-mismatch')
            self._running = None
            action.status = 'waiting_body'
            self._continuation_waiters[id(action)] = action

    def _reattach_continuation(self, action):
        with self._lock:
            if self._continuation_waiters.get(id(action)) is not action:
                return False
            if sum(i.status == 'pending' for i in self._items) >= self.MAX_SIZE:
                return False
            self._continuation_waiters.pop(id(action))
            action.status = 'pending'
            self._items.append(action)
            self._items.sort(key=lambda x: (x.priority, x.created_at))
            self._not_empty.set()
            return True

    def cancel(self, item_id: int) -> bool:
        # Capture exact callback while locked; authority retirement must occur
        # outside the queue lock (L -> gate -> queue -> DB).
        callback = None
        candidate_cancelled = False
        with self._lock:
            candidate = self._body_candidates.get(item_id)
            if candidate is not None:
                candidate.action.status = 'cancelled'
                candidate.action.completed_at = time.time()
                candidate_cancelled = True
            for action, cancel in self._continuation_cancellations.values():
                if action.id == item_id:
                    action.status = 'cancelled'
                    self._continuation_waiters.pop(id(action), None)
                    callback = cancel
                    break
        if callback is not None:
            return callback()
        if candidate_cancelled:
            return True
        return self._cancel_ordinary(item_id)

    def _cancel_ordinary(self, item_id: int) -> bool:
        """Отменить действие по ID."""
        with self._lock:
            # Отмена текущего
            if self._running and self._running.id == item_id:
                self._running.close_user_image()
                self._running.status = "cancelled"
                self._running.completed_at = time.time()
                self._running = None
                return True
            # Отмена в очереди
            for item in self._items:
                if item.id == item_id and item.status in ("pending", "paused"):
                    item.close_user_image()
                    item.status = "cancelled"
                    item.completed_at = time.time()
                    return True
        return False

    def cancel_chain(self, chain_id: int):
        """Отменить все действия в цепочке."""
        with self._lock:
            for candidate in self._body_candidates.values():
                if candidate.action.chain_id == chain_id:
                    candidate.action.status = 'cancelled'
                    candidate.action.completed_at = time.time()
            callbacks = [cancel for action, cancel in self._continuation_cancellations.values()
                         if action.chain_id == chain_id]
            for action, _ in self._continuation_cancellations.values():
                if action.chain_id == chain_id:
                    action.status = 'cancelled'
                    self._continuation_waiters.pop(id(action), None)
        for callback in callbacks:
            callback()
        with self._lock:
            for item in self._items + ([self._running] if self._running else []):
                if item.chain_id == chain_id and item.status in ("pending", "paused", "running"):
                    item.close_user_image()
                    item.status = "cancelled"
                    item.completed_at = time.time()

    def close_user_images(self):
        """Revoke queued and executing attachments on shutdown."""
        with self._lock:
            for item in self._items + ([self._running] if self._running else []):
                item.close_user_image()

    def get_running(self) -> Optional[ActionItem]:
        """Текущее выполняоане действие."""
        return self._running

    def pending_count(self) -> int:
        """Количество ожидающих действий."""
        with self._lock:
            return sum(1 for it in self._items if it.status == "pending")

    def has_higher_priority(self, than: Priority) -> bool:
        """Есть ли в очереди что-то с приоритетом выше (меньшим P) чем указанный."""
        with self._lock:
            return any(
                it.status == "pending" and it.priority < than
                for it in self._items
            )

    def peek(self) -> Optional[ActionItem]:
        """Посмотреть следующий элемент без извлечения."""
        with self._lock:
            for item in self._items:
                if item.status == "pending":
                    return item
        return None

    def status(self) -> Dict[str, Any]:
        """Текущее состояние очереди для диагностики."""
        with self._lock:
            by_priority = {}
            for p in Priority:
                count = sum(1 for it in self._items
                            if it.priority == p and it.status in ("pending", "paused"))
                if count:
                    by_priority[p.name] = count
            return {
                "running": self._running.to_dict() if self._running else None,
                "pending": by_priority,
                "total_pending": sum(by_priority.values()),
                "total_processed": self._counter,
            }
