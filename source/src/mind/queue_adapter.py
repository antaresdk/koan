"""
Queue Adapter — Stack-compatible wrappers around EntityQueue.

Provides drop-in replacements for the old Stack and ReviewManager classes
backed by EntityQueue (SQLite) instead of JSON files.

Classes:
    ModeState      — Lightweight scheduling state for non-item modes
                     (reflect, housekeep, audit, learn, etc.)
    QueueAdapter   — Full Stack-compatible queue with scheduling metadata.
                     Wraps EntityQueue; used for task, context_process, research.
    ReviewQueue    — ReviewManager-compatible wrapper.
                     Extends QueueAdapter with review-specific operations.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from concurrency import check_max_concurrent
from entity_queue import EntityQueue, STATUS_PENDING, STATUS_ACTIVE, STATUS_DONE, STATUS_FAILED, STATUS_PAUSED
from logger import log

# ═══════════════════════════════════════════════════════
#  Status mapping: EntityQueue lifecycle ↔ Stack display
# ═══════════════════════════════════════════════════════

_STATUS_TO_DISPLAY: Dict[str, str] = {
    STATUS_PENDING: "pending",
    STATUS_ACTIVE:  "in_progress",
    STATUS_DONE:    "done",
    STATUS_FAILED:  "failed",
    STATUS_PAUSED:  "paused",
}

_STATUS_FROM_DISPLAY: Dict[str, str] = {v: k for k, v in _STATUS_TO_DISPLAY.items()}
# Extra mapping for "reviewing" — stored as executing + data.reviewing
_STATUS_FROM_DISPLAY["reviewing"] = STATUS_ACTIVE
_STATUS_FROM_DISPLAY["in_progress"] = STATUS_ACTIVE

# ═══════════════════════════════════════════════════════
#  Mode metadata (icons & titles)
# ═══════════════════════════════════════════════════════

_MODE_META: Dict[str, Dict[str, str]] = {
    "reflect":         {"title": "Размышления",          "icon": "💭"},
    "task":            {"title": "Задачи",               "icon": "⚡"},
    "review":          {"title": "Ревью",                "icon": "🔍"},
    "context_process": {"title": "Обработка контекстов", "icon": "📄"},
    "housekeep":       {"title": "Уборка",               "icon": "🧹"},
    "audit":           {"title": "Аудит",                "icon": "📊"},
    "rebalance":       {"title": "Ребаланс",             "icon": "⚖"},
    "learn":           {"title": "Обучение",             "icon": "📚"},
    "digest":          {"title": "Дайджест",             "icon": "📋"},
    "knowledge_process": {"title": "Обработка знаний",   "icon": "🧠"},
    "self_review":     {"title": "Самоанализ",           "icon": "🪞"},
    "research":        {"title": "Исследования",         "icon": "🧭"},
    "strategy":        {"title": "Стратегия",            "icon": "🧠"},
}


# ═══════════════════════════════════════════════════════
#  ModeState — non-item scheduling state
# ═══════════════════════════════════════════════════════

class ModeState:
    """Lightweight scheduling state for modes without item queues.

    Used for: reflect, housekeep, audit, learn, digest, knowledge_process,
    self_review, rebalance, strategy.

    These modes don't have their own item queues — their ``pending``
    count comes from a callback or is always 1 (always available).
    """

    __slots__ = (
        "mode", "title", "icon", "weight", "interval", "min_seconds",
        "type", "pending_fn", "enabled", "last_run", "_last_run_time",
        "run_count", "has_items",
    )

    def __init__(
        self,
        mode: str,
        *,
        weight: float = 0.0,
        pending_fn: Optional[Callable[[], int]] = None,
        interval: int = 0,
        min_seconds: float = 0,
    ):
        meta = _MODE_META.get(mode, {})
        self.mode = mode
        self.title = meta.get("title", mode.replace("_", " ").title())
        self.icon = meta.get("icon", "📦")
        self.weight = weight
        self.interval = interval
        self.min_seconds = min_seconds
        self.type = "periodic" if interval > 0 else "weighted"
        self.pending_fn = pending_fn
        self.enabled = True
        self.last_run: int = -interval if interval > 0 else 0
        self._last_run_time: float = 0.0
        self.run_count: int = 0
        self.has_items = False

    # ── Scheduling ──

    @property
    def pending(self) -> int:
        if self.pending_fn is None:
            return 1
        try:
            return self.pending_fn()
        except Exception:
            return 0

    @property
    def has_work(self) -> bool:
        return self.enabled and self.pending > 0

    def is_due(self, cycle: int) -> bool:
        if not self.enabled:
            return False
        if self.interval <= 0:
            return False
        # Защита от рестарта: cycle_counter сбрасывается в 0, last_run персистится.
        if self.last_run > cycle:
            self.last_run = max(0, cycle - self.interval)
        if (cycle - self.last_run) < self.interval:
            return False
        return self.is_time_ready()

    def is_time_ready(self) -> bool:
        if self.min_seconds > 0 and self._last_run_time > 0:
            if time.monotonic() - self._last_run_time < self.min_seconds:
                return False
        return True

    def mark_run(self, cycle: int):
        self.last_run = cycle
        self.run_count += 1
        self._last_run_time = time.monotonic()

    # ── Serialization ──

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "title": self.title,
            "icon": self.icon,
            "type": self.type,
            "weight": round(self.weight, 4),
            "interval": self.interval,
            "min_seconds": self.min_seconds,
            "pending": self.pending,
            "enabled": self.enabled,
            "last_run": self.last_run,
            "run_count": self.run_count,
            "has_items": False,
        }

    @classmethod
    def from_dict(
        cls,
        data: Dict[str, Any],
        pending_fn: Optional[Callable[[], int]] = None,
    ) -> ModeState:
        ms = cls(
            data["mode"],
            weight=data.get("weight", 0.0),
            pending_fn=pending_fn,
            interval=data.get("interval", 0),
            min_seconds=data.get("min_seconds", 0),
        )
        ms.enabled = data.get("enabled", True)
        ms.last_run = data.get("last_run", ms.last_run)
        ms.run_count = data.get("run_count", 0)
        return ms


# ═══════════════════════════════════════════════════════
#  QueueAdapter — Stack-compatible EntityQueue wrapper
# ═══════════════════════════════════════════════════════

class QueueAdapter:
    """Stack-compatible wrapper around EntityQueue.

    Provides the SAME interface as the old Stack class:
      add, pop, complete, fail, pause, resume, set_reviewing,
      list_items, get_task, summary, etc.

    Under the hood, all operations go through EntityQueue → SQLite.
    No JSON files. Automatic persistence.

    Also includes scheduling metadata (weight, interval, etc.)
    so CognitiveBalancer can treat it identically to ModeState.
    """

    description_generator: Optional[Callable[[str, str, dict], str]] = None

    MAX_COMPLETED = 100

    def __init__(
        self,
        entity_queue: EntityQueue,
        *,
        mode: str = "",
        title: str = "",
        icon: str = "",
    ):
        self._q = entity_queue
        meta = _MODE_META.get(mode, {})
        self.mode = mode
        self.title = title or meta.get("title", mode.replace("_", " ").title())
        self.icon = icon or meta.get("icon", "📦")

        # ── Scheduling state (set externally by CognitiveBalancer) ──
        self.weight: float = 0.0
        self.interval: int = 0
        self.min_seconds: float = 0
        self.type: str = "weighted"
        self.pending_fn: Optional[Callable] = None  # unused for queue modes
        self.enabled: bool = True
        self.last_run: int = 0
        self._last_run_time: float = 0.0
        self.run_count: int = 0

    # ── Internal helpers ──

    @staticmethod
    def _flatten(entry: dict) -> dict:
        """Convert EntityManager entry to flat Stack-compatible dict.

        - Maps lifecycle status to display names (created→pending, etc.)
        - Merges data{} fields to top level for flat access
        """
        if not entry:
            return entry
        flat = dict(entry)
        # Status mapping
        raw_status = flat.get("status", "")
        flat["status"] = _STATUS_TO_DISPLAY.get(raw_status, raw_status)
        # Check reviewing flag
        data = flat.get("data")
        if isinstance(data, dict) and data.get("reviewing"):
            flat["status"] = "reviewing"
        # Merge data fields to top level
        data = flat.pop("data", None) or {}
        for k, v in data.items():
            if k not in flat:
                flat[k] = v
        return flat

    @staticmethod
    def _to_internal(status: str) -> str:
        """Convert display status to internal lifecycle status."""
        return _STATUS_FROM_DISPLAY.get(status, status)

    # ════════════════════════════════════════════
    #  Properties (Stack-compatible)
    # ════════════════════════════════════════════

    @property
    def pending(self) -> int:
        return self._q.pending_count()

    @property
    def has_items(self) -> bool:
        return True

    @property
    def has_work(self) -> bool:
        return self.enabled and self._q.pending_count() > 0

    def count_pending(self) -> int:
        """Stack-compatible alias: number of pending items in the queue."""
        try:
            return int(self._q.pending_count())
        except Exception:
            try:
                return int(self.pending)
            except Exception:
                return 0

    # ════════════════════════════════════════════
    #  CRUD — Stack-compatible
    # ════════════════════════════════════════════

    def peek(self, *, source: Optional[str] = None,
             skip_titles: Optional[set] = None) -> Optional[Dict[str, Any]]:
        """View the next pending item WITHOUT transitioning it.

        Args:
            source: filter by data.source.
            skip_titles: set of titles to skip (e.g. cooldown-blocked).

        Returns flat dict (Stack-compatible) or None.
        """
        if skip_titles:
            # Iterate pending items in priority order, skip blocked titles.
            try:
                pending = self._q._pending_items()
            except Exception:
                pending = []
            if source:
                pending = [
                    i for i in pending
                    if i.get("data", {}).get("source") == source
                ]
            pending = [
                i for i in pending
                if (i.get("title") or "") not in skip_titles
            ]
            if not pending:
                return None
            try:
                chosen = EntityQueue._highest_priority(pending)
            except Exception:
                chosen = pending[0]
            return self._flatten(chosen) if chosen else None
        entry = self._q.peek(source=source)
        return self._flatten(entry) if entry else None

    def add(
        self,
        title: str = "",
        description: str = "",
        source: str = "user",
        priority: str = "normal",
        context_ref: str = "",
        recreated_from: int = 0,
        **extra,
    ) -> Dict[str, Any]:
        """Add an item. Returns flat dict (Stack-compatible)."""
        kw = dict(extra)
        if context_ref:
            kw["context_ref"] = context_ref
        if recreated_from:
            kw["recreated_from"] = recreated_from
        entry_status = STATUS_PENDING

        if not (description or "").strip() and title.strip():
            gen = type(self).description_generator
            if gen is not None:
                try:
                    extra_ctx = {
                        "queue_mode": self.mode,
                        "queue_type": getattr(self._q, "type_id", self.mode),
                        "priority": priority,
                        "source": source,
                        "context_ref": context_ref,
                    }
                    for key, value in kw.items():
                        if isinstance(value, (str, int, float, bool)):
                            extra_ctx[key] = value
                    generated = gen(self.mode, title, extra_ctx)
                except Exception as e:
                    log.warn(f"queue:{self.mode}",
                             f"description_generator error: {e}")
                    generated = ""
                if generated:
                    description = generated.strip()
                    log.action(
                        f"queue:{self.mode}",
                        f"📝 Auto-description: {title[:40]} → "
                        f"{description[:60]}",
                    )

            if not (description or "").strip():
                entry_status = STATUS_PAUSED
                kw["pending_description"] = True
                kw.setdefault("description_status", "pending")
                kw.setdefault("pause_reason", "pending_description")
                log.warn(
                    f"queue:{self.mode}",
                    f"add: empty description for '{title[:60]}' → paused pending_description",
                )

        entry = self._q.add(
            title,
            description=description,
            source=source,
            priority=priority,
            status=entry_status,
            **kw,
        )
        return self._flatten(entry) if entry else {}

    def pop(
        self,
        *,
        source: Optional[str] = None,
        exclude_source: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Pop highest-priority pending item. Returns flat dict or None."""
        if exclude_source:
            # EntityQueue doesn't support exclude_source natively
            pending = self._q._pending_items()
            filtered = [
                i for i in pending
                if i.get("data", {}).get("source") != exclude_source
            ]
            if not filtered:
                return None
            chosen = EntityQueue._highest_priority(filtered)
            try:
                result = self._q._em.transition(
                    self._q._type_id, chosen["id"], STATUS_ACTIVE,
                )
                if result and result.get("success"):
                    return self._flatten(result["entry"])
            except Exception:
                pass
            return None
        entry = self._q.pop(source=source)
        return self._flatten(entry) if entry else None

    def pop_by_source(self, source: str) -> Optional[Dict[str, Any]]:
        return self.pop(source=source)

    def pop_user(self) -> Optional[Dict[str, Any]]:
        return self.pop(exclude_source="reflection")

    def get_item(self, item_id: int) -> Optional[Dict[str, Any]]:
        """Get item by ID. Returns flat dict or None."""
        entry = self._q.get(item_id)
        return self._flatten(entry) if entry else None

    get_task = get_item

    def list_items(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """List items. Status uses display names (pending/in_progress/done/...)."""
        if status == "reviewing":
            # Special: reviewing = executing + data.reviewing=True
            items = self._q.list_items(status=STATUS_ACTIVE)
            flat = [self._flatten(i) for i in items]
            return [i for i in flat if i.get("reviewing")]
        internal = self._to_internal(status) if status else None
        items = self._q.list_items(status=internal)
        return [self._flatten(i) for i in items]

    list_tasks = list_items

    def list_compact(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Compact list: id, title, status, priority."""
        items = self.list_items(status)
        return [
            {
                "id": i["id"],
                "title": i.get("title", "")[:80],
                "status": i.get("status", ""),
                "priority": i.get("priority", ""),
            }
            for i in items
        ]

    list_titles = list_compact

    def pending_count(self) -> int:
        return self._q.pending_count()

    def pending_by_source(self, source: str) -> int:
        """Count of pending items from a specific source."""
        return len(self._q.pending_by_source(source))

    def pending_user(self) -> int:
        """Count of pending items NOT from 'reflection' source."""
        all_pending = self._q._pending_items()
        return len([
            i for i in all_pending
            if i.get("data", {}).get("source") != "reflection"
        ])

    # ════════════════════════════════════════════
    #  Status transitions — Stack-compatible
    # ════════════════════════════════════════════

    def _clear_reviewing_flag(self, item_id: int) -> None:
        """Drop data.reviewing so terminal items don't masquerade as 'reviewing'.

        Without this, _flatten() keeps reporting status='reviewing' for
        done/failed items and stuck-task recovery re-fails them forever.
        """
        try:
            entry = self._q.get(item_id)
            if entry and (entry.get("data") or {}).get("reviewing"):
                self._q._em.update_entry(
                    self._q._type_id, item_id, data={"reviewing": False},
                )
        except Exception:
            pass

    def complete(self, item_id: int, result: str = "") -> bool:
        """Mark item as done. Returns True on success."""
        self._clear_reviewing_flag(item_id)
        try:
            self._q.complete(item_id, result=result)
            return True
        except Exception:
            return False

    def fail(self, item_id: int, error: str = "") -> bool:
        """Mark item as failed. Returns True on success."""
        # Clear the flag BEFORE the transition: even if the item is already
        # terminal (failed→failed raises), the masquerade must end.
        self._clear_reviewing_flag(item_id)
        try:
            self._q.fail(item_id, error=error)
        except Exception:
            return False
        # Optional hook: notify subscriber so a postmortem review can be
        # created for tasks that bypass the normal review pipeline
        # (e.g. tool dispatcher errors, ToolGuard circuit breaker, etc.).
        cb = getattr(self, "on_fail", None)
        if callable(cb):
            try:
                item = self.get_item(item_id)
                cb(item or {"id": item_id}, error)
            except Exception:
                pass
        return True

    def pause(self, item_id: int, reason: str = "") -> bool:
        """Pause item (→ cancelled in lifecycle). Returns True on success."""
        try:
            self._q.cancel(item_id, reason=reason)
            return True
        except Exception:
            return False

    def resume(self, item_id: int) -> bool:
        """Resume paused item (→ pending). Returns True on success."""
        try:
            self._q.retry(item_id)
            return True
        except Exception:
            return False

    def resume_with_context(self, item_id: int, context: str) -> bool:
        """Resume item with attached context from user."""
        try:
            # Read existing attached_context
            entry = self._q.get(item_id)
            if entry:
                old_ctx = entry.get("data", {}).get("attached_context", "")
                new_ctx = (old_ctx + "\n\n" + context.strip()) if old_ctx else context.strip()
                self._q._em.update_entry(
                    self._q._type_id, item_id,
                    data={"attached_context": new_ctx},
                )
            self._q.retry(item_id)
            return True
        except Exception:
            return False

    def set_reviewing(self, item_id: int, result: str = "") -> bool:
        """Mark in-progress item as 'reviewing' (stored as data flag)."""
        try:
            updates: Dict[str, Any] = {"reviewing": True}
            if result:
                updates["result"] = result
            self._q._em.update_entry(
                self._q._type_id, item_id, data=updates,
            )
            return True
        except Exception:
            return False

    def increment_retry(self, item_id: int) -> int:
        """Increment retry counter. Returns new count."""
        entry = self._q.get(item_id)
        if entry:
            count = entry.get("data", {}).get("retry_count", 0) + 1
            self._q._em.update_entry(
                self._q._type_id, item_id,
                data={"retry_count": count},
            )
            return count
        return 0

    def reset_to_pending(self, item_id: int) -> bool:
        """Reset item to pending from any status.

        Uses valid lifecycle transitions:
          executing → cancelled → created
          failed/cancelled → created
          done → cancelled → created
        """
        try:
            entry = self._q.get(item_id)
            if not entry:
                return False
            status = entry.get("status", "")
            if status == STATUS_PENDING:
                return True
            # Clear reviewing flag if set
            self._q._em.update_entry(
                self._q._type_id, item_id,
                data={"reviewing": False},
            )
            if status in (STATUS_ACTIVE, STATUS_DONE):
                self._q.cancel(item_id)
                self._q.retry(item_id)
            elif status in (STATUS_FAILED, STATUS_PAUSED):
                self._q.retry(item_id)
            return True
        except Exception:
            return False

    # ════════════════════════════════════════════
    #  Update / Remove — Stack-compatible
    # ════════════════════════════════════════════

    def update(
        self,
        item_id: int,
        title: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Update item fields. Returns updated flat dict."""
        kwargs: Dict[str, Any] = {}
        if title is not None:
            kwargs["title"] = title
        if description is not None:
            kwargs["description"] = description
        data_updates: Dict[str, Any] = {}
        if priority is not None and priority in ("high", "normal", "low"):
            data_updates["priority"] = priority
        if data_updates:
            kwargs["data"] = data_updates
        if kwargs:
            self._q._em.update_entry(self._q._type_id, item_id, **kwargs)
        if status is not None:
            if status == "pending":
                self.reset_to_pending(item_id)
            elif status == "reviewing":
                self.set_reviewing(item_id)
            else:
                internal = self._to_internal(status)
                try:
                    self._q._em.transition(self._q._type_id, item_id, internal)
                except Exception:
                    pass
        entry = self._q.get(item_id)
        return self._flatten(entry) if entry else None

    def remove(self, item_id: int) -> bool:
        """Remove item by ID."""
        result = self._q._em.remove_entry(self._q._type_id, item_id)
        return bool(result and result.get("success"))

    def remove_multiple(self, item_ids: List[int]) -> int:
        """Remove multiple items. Returns count removed."""
        removed = 0
        for eid in item_ids:
            if self.remove(eid):
                removed += 1
        return removed

    def clear_done(self) -> int:
        """Remove all done and failed items."""
        items = (
            self._q.list_items(status=STATUS_DONE)
            + self._q.list_items(status=STATUS_FAILED)
        )
        return self.remove_multiple([i["id"] for i in items])

    # ════════════════════════════════════════════
    #  Summary / Stats — Stack-compatible
    # ════════════════════════════════════════════

    def summary(self) -> Dict[str, Any]:
        """Status breakdown in Stack format."""
        s = self._q.summary()
        # Count reviewing items separately
        reviewing = 0
        try:
            active = self._q.list_items(status=STATUS_ACTIVE)
            reviewing = len([
                i for i in active
                if i.get("data", {}).get("reviewing")
            ])
        except Exception:
            pass
        return {
            "total": s.get("total", 0),
            "pending": s.get("pending", 0),
            "in_progress": s.get("active", 0) - reviewing,
            "reviewing": reviewing,
            "paused": s.get("paused", 0),
            "done": s.get("done", 0),
            "failed": s.get("failed", 0),
        }

    # ════════════════════════════════════════════
    #  Compatibility properties
    # ════════════════════════════════════════════

    @property
    def _items(self) -> List[Dict[str, Any]]:
        """Compat: access all items as flat list (read-only snapshot)."""
        return self.list_items()

    def save_items(self):
        """No-op: SQLite auto-persists."""
        pass

    _save = save_items

    # ════════════════════════════════════════════
    #  Scheduling (same interface as ModeState)
    # ════════════════════════════════════════════

    def is_due(self, cycle: int) -> bool:
        if not self.enabled:
            return False
        if self.interval <= 0:
            return False
        # Защита от рестарта: cycle_counter сбрасывается в 0, last_run персистится.
        if self.last_run > cycle:
            self.last_run = max(0, cycle - self.interval)
        if (cycle - self.last_run) < self.interval:
            return False
        return self.is_time_ready()

    def is_time_ready(self) -> bool:
        if self.min_seconds > 0 and self._last_run_time > 0:
            if time.monotonic() - self._last_run_time < self.min_seconds:
                return False
        return True

    def mark_run(self, cycle: int):
        self.last_run = cycle
        self.run_count += 1
        self._last_run_time = time.monotonic()

    # ════════════════════════════════════════════
    #  Serialization
    # ════════════════════════════════════════════

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "title": self.title,
            "icon": self.icon,
            "type": self.type,
            "weight": round(self.weight, 4),
            "interval": self.interval,
            "min_seconds": self.min_seconds,
            "pending": self.pending,
            "enabled": self.enabled,
            "last_run": self.last_run,
            "run_count": self.run_count,
            "has_items": True,
            "item_count": len(self._q),
        }


class FilteredQueueAdapter(QueueAdapter):
    """QueueAdapter view over a single EntityQueue filtered by source.

    Useful when one entity type should be exposed as multiple balancer stacks
    with independent weights, while storage stays unified.
    """

    def __init__(
        self,
        entity_queue: EntityQueue,
        *,
        mode: str = "",
        title: str = "",
        icon: str = "",
        include_source: str = "",
        exclude_source: str = "",
    ):
        super().__init__(entity_queue, mode=mode, title=title, icon=icon)
        self._include_source = str(include_source or "").strip()
        self._exclude_source = str(exclude_source or "").strip()

    @staticmethod
    def _entry_source(entry: dict) -> str:
        data = entry.get("data") if isinstance(entry, dict) else None
        if isinstance(data, dict):
            return str(data.get("source") or entry.get("source") or "")
        return str(entry.get("source") or "") if isinstance(entry, dict) else ""

    def _matches_entry(self, entry: dict) -> bool:
        source = self._entry_source(entry)
        if self._include_source and source != self._include_source:
            return False
        if self._exclude_source and source == self._exclude_source:
            return False
        return True

    def _filtered_pending_entries(
        self,
        *,
        source: Optional[str] = None,
        exclude_source: Optional[str] = None,
    ) -> List[dict]:
        items = self._q._pending_items()
        rows: List[dict] = []
        for item in items:
            if not self._matches_entry(item):
                continue
            item_source = self._entry_source(item)
            if source is not None and item_source != source:
                continue
            if exclude_source is not None and item_source == exclude_source:
                continue
            rows.append(item)
        return rows

    def _filtered_entries(self, entries: List[dict]) -> List[dict]:
        return [item for item in entries if self._matches_entry(item)]

    @property
    def pending(self) -> int:
        return self.pending_count()

    @property
    def has_work(self) -> bool:
        return self.enabled and self.pending_count() > 0

    def peek(self, *, source: Optional[str] = None,
             skip_titles: Optional[set] = None) -> Optional[Dict[str, Any]]:
        items = self._filtered_pending_entries(source=source)
        if skip_titles:
            items = [i for i in items
                     if (i.get("title") or "") not in skip_titles]
        if not items:
            return None
        return self._flatten(EntityQueue._highest_priority(items))

    def pop(
        self,
        *,
        source: Optional[str] = None,
        exclude_source: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # Share EntityQueue.pop's lock across views of this queue: the capacity
        # check, filtered selection and transition form one dispatch operation.
        with self._q._lock:
            if not check_max_concurrent(self._q.active_count(), self._q.max_concurrent):
                return None
            items = self._filtered_pending_entries(source=source, exclude_source=exclude_source)
            if not items:
                return None
            chosen = EntityQueue._highest_priority(items)
            try:
                result = self._q._em.transition(self._q._type_id, chosen["id"], STATUS_ACTIVE)
                if result and result.get("success"):
                    return self._flatten(result["entry"])
            except Exception:
                pass
            return None

    def list_items(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        if status == "reviewing":
            items = self._filtered_entries(self._q.list_items(status=STATUS_ACTIVE))
            flat = [self._flatten(i) for i in items]
            return [i for i in flat if i.get("reviewing")]
        internal = self._to_internal(status) if status else None
        items = self._filtered_entries(self._q.list_items(status=internal))
        return [self._flatten(i) for i in items]

    def pending_count(self) -> int:
        return len(self._filtered_pending_entries())

    def pending_by_source(self, source: str) -> int:
        return len(self._filtered_pending_entries(source=source))

    def pending_user(self) -> int:
        return len(self._filtered_pending_entries(exclude_source="reflection"))

    def summary(self) -> Dict[str, Any]:
        items = self.list_items()
        return {
            "total": len(items),
            "pending": len([i for i in items if i.get("status") == "pending"]),
            "in_progress": len([i for i in items if i.get("status") == "in_progress"]),
            "reviewing": len([i for i in items if i.get("status") == "reviewing"]),
            "paused": len([i for i in items if i.get("status") == "paused"]),
            "done": len([i for i in items if i.get("status") == "done"]),
            "failed": len([i for i in items if i.get("status") == "failed"]),
        }

    def to_dict(self) -> Dict[str, Any]:
        items = self.list_items()
        data = super().to_dict()
        data["pending"] = self.pending_count()
        data["item_count"] = len(items)
        if self._include_source:
            data["include_source"] = self._include_source
        if self._exclude_source:
            data["exclude_source"] = self._exclude_source
        return data


# ═══════════════════════════════════════════════════════
#  ReviewQueue — ReviewManager-compatible wrapper
# ═══════════════════════════════════════════════════════

class ReviewQueue(QueueAdapter):
    """ReviewManager-compatible queue backed by EntityQueue.

    Provides the SAME interface as the old ReviewManager:
      create_review, pop_pending_review, complete_review,
      pause_review, resume_review, etc.

    Also manages user_requests through EntityManager directly.
    """

    USER_REQUESTS_TYPE_ID = "user_requests"
    USER_REQUESTS_SCHEMA = {
        "source_type":  {"type": "string", "required": True,
                         "description": "Источник запроса: review / reflection / task / ask_user"},
        "source_id":    {"type": "number", "required": True,
                         "description": "ID источника"},
        "question":     {"type": "string", "required": True,
                         "description": "Вопрос пользователю"},
        "status":       {"type": "string", "required": True,
                         "description": "pending / answered"},
        "response":     {"type": "string", "required": False,
                         "description": "Ответ пользователя"},
        "tool_request_id": {"type": "string", "required": False,
                         "description": "Внутренний request_id для ask_user"},
        "context":      {"type": "string", "required": False,
                         "description": "Дополнительный контекст"},
        "context_ref":  {"type": "string", "required": False,
                         "description": "Ссылка на контекст: type#id"},
        "closed_reason": {"type": "string", "required": False,
                         "description": "Почему запрос был закрыт"},
        "answered_at":  {"type": "string", "required": False,
                         "description": "Когда запрос был закрыт/отвечен"},
    }

    def __init__(
        self,
        entity_queue: EntityQueue,
        entity_manager,
        *,
        task_queue: Optional[QueueAdapter] = None,
    ):
        super().__init__(entity_queue, mode="review", title="Ревью", icon="🔍")
        self._em_ref = entity_manager
        self._task_queue = task_queue
        # Compat: self._review_manager._review_stack → self
        self._review_stack = self
        self._ensure_user_requests_type()

    def _ensure_user_requests_type(self):
        """Ensure user_requests entity type exists."""
        em = self._em_ref
        if em is None:
            return
        if not em.has_type(self.USER_REQUESTS_TYPE_ID):
            em.create_type(
                type_id=self.USER_REQUESTS_TYPE_ID,
                title="Запросы к пользователю",
                description="Очередь вопросов от Koan, ожидающих ответа пользователя",
                icon="❓",
                schema=self.USER_REQUESTS_SCHEMA,
            )
        else:
            em.update_type(
                self.USER_REQUESTS_TYPE_ID,
                schema=self.USER_REQUESTS_SCHEMA,
            )

    # ═══════════════════════════════════════
    #  Reviews CRUD (ReviewManager-compatible)
    # ═══════════════════════════════════════

    def create_review(
        self,
        review_type: str,
        target_id: int,
        target_type: str,
        title: str,
        description: str = "",
        extra_data: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        """Create a new review (pending)."""
        extra: Dict[str, Any] = {
            "review_type": review_type,
            "target_id": target_id,
            "target_type": target_type,
            "verdict": "",
            "action_taken": "",
            "spawned_task_id": "",
            "user_question": "",
        }
        if extra_data:
            extra.update(extra_data)
        context_ref = extra.pop("context_ref", "")
        item = self.add(
            title=title,
            description=description,
            source="review_engine",
            context_ref=context_ref,
            **extra,
        )
        return {"success": True, "entry": item}

    def pop_pending_review(self) -> Optional[Dict[str, Any]]:
        """Pop next pending review. Returns flat dict with 'data' wrapper for compat."""
        item = self.pop()
        if item is None:
            return None
        # Mode files expect review["data"]["review_type"] etc.
        item["data"] = {
            "review_type": item.get("review_type", ""),
            "target_id": item.get("target_id"),
            "target_type": item.get("target_type", ""),
            "status": "in_progress",
            "proposed_task": item.get("proposed_task", ""),
            "quality": item.get("quality", "normal"),
            "category": item.get("category", ""),
            "context_ref": item.get("context_ref", ""),
            "user_response": item.get("attached_context", ""),
            "task_status": item.get("task_status", ""),
        }
        return item

    def complete_review(
        self,
        review_id: int,
        result: str,
        verdict: str,
        action_taken: str = "",
        spawned_task_id: str = "",
    ) -> Dict[str, Any]:
        """Complete review with verdict and action."""
        data_updates: Dict[str, Any] = {"verdict": verdict}
        if action_taken:
            data_updates["action_taken"] = action_taken
        if spawned_task_id:
            data_updates["spawned_task_id"] = str(spawned_task_id)
        self._q._em.update_entry(
            self._q._type_id, review_id, data=data_updates,
        )
        self._q.complete(review_id, result=result)
        return {"success": True, "result": result}

    # ── Interruption / requeue ──

    INTERRUPT_MAX_RETRIES = 3

    def interrupt_review(
        self,
        review_id: int,
        reason: str = "interrupted",
    ) -> Dict[str, Any]:
        """Return an executing review back to the pending queue.

        Used when execution was cancelled mid-flight (chat hold, manual
        interrupt, restart). The review item itself is durable — its
        title and description carry the work — so we requeue it instead
        of marking it terminal.

        Path: executing → cancelled → created.
        Increments ``data.interrupt_count``. After
        :data:`INTERRUPT_MAX_RETRIES` consecutive interruptions, the
        review is failed instead, to avoid infinite loops on a review
        that always crashes.
        """
        item = self.get_item(review_id)
        if not item:
            return {"success": False, "error": "review not found"}
        count = int(item.get("interrupt_count", 0) or 0) + 1
        if count > self.INTERRUPT_MAX_RETRIES:
            self._q._em.update_entry(
                self._q._type_id, review_id,
                data={
                    "verdict": "Прервано (лимит)",
                    "action_taken": "interrupt_giveup",
                    "interrupt_count": count,
                },
            )
            self.fail(
                review_id,
                error=(
                    f"interrupt_review: retry budget exhausted "
                    f"({self.INTERRUPT_MAX_RETRIES})"
                ),
            )
            return {
                "success": True, "requeued": False, "failed": True,
                "interrupt_count": count,
            }

        self._q._em.update_entry(
            self._q._type_id, review_id,
            data={
                "verdict": "Прервано",
                "action_taken": "interrupted",
                "interrupt_count": count,
                "reviewing": False,
                "last_heartbeat": "",
                "interrupt_reason": reason,
            },
        )
        try:
            r1 = self._q._em.transition(
                self._q._type_id, review_id, "cancelled", error=reason,
            )
            if not (r1 and r1.get("success")):
                return {"success": False, "error": "cancel failed"}
            r2 = self._q._em.transition(
                self._q._type_id, review_id, "created",
            )
            if not (r2 and r2.get("success")):
                return {"success": False, "error": "retry failed"}
        except Exception as e:
            return {"success": False, "error": str(e)}
        return {
            "success": True, "requeued": True, "failed": False,
            "interrupt_count": count,
        }

    def pause_review(
        self, review_id: int, question: str,
    ) -> Dict[str, Any]:
        """Pause review and create user request."""
        self._q._em.update_entry(
            self._q._type_id, review_id,
            data={"user_question": question},
        )
        self.pause(review_id, reason=question)
        # Get review title for user request context
        item = self.get_item(review_id)
        review_title = item.get("title", "") if item else ""
        req_result = self.create_user_request(
            source_type="review",
            source_id=review_id,
            question=question,
            context=f"Ревью: {review_title}",
        )
        return {"success": True, "paused": True, "user_request": req_result}

    def resume_review(
        self, review_id: int, user_response: str = "",
    ) -> Dict[str, Any]:
        """Resume review after user response."""
        if user_response:
            ok = self.resume_with_context(review_id, user_response)
        else:
            ok = self.resume(review_id)
        if ok:
            return {"success": True, "resumed": True}
        return {"success": False, "error": f"Ревью #{review_id} не на паузе"}

    def list_pending_reviews(
        self,
        review_type: Optional[str] = None,
        last_n: int = 50,
    ) -> Dict[str, Any]:
        """List pending reviews, optionally filtered by type."""
        pending = self.list_items(status="pending")
        if review_type:
            pending = [
                i for i in pending
                if i.get("review_type") == review_type
            ]
        pending = pending[-last_n:]
        items = []
        for i in pending:
            items.append({
                "id": i["id"],
                "title": i.get("title", ""),
                "description": i.get("description", ""),
                "review_type": i.get("review_type", "?"),
                "target_id": i.get("target_id"),
                "target_type": i.get("target_type", "?"),
                "status": "pending",
                "created": i.get("created_at", ""),
            })
        return {"success": True, "items": items, "count": len(items)}

    def list_all_reviews(self, last_n: int = 50) -> Dict[str, Any]:
        """List all reviews (all statuses)."""
        all_items = self.list_items()
        entries = all_items[-last_n:]
        items = []
        for i in entries:
            status = i.get("status", "?")
            if status == "done":
                status = "completed"
            items.append({
                "id": i["id"],
                "title": i.get("title", ""),
                "description": i.get("description", ""),
                "review_type": i.get("review_type", "?"),
                "target_id": i.get("target_id"),
                "target_type": i.get("target_type", "?"),
                "status": status,
                "result": i.get("result", ""),
                "verdict": i.get("verdict", ""),
                "action_taken": i.get("action_taken", ""),
                "spawned_task_id": i.get("spawned_task_id", ""),
                "user_question": i.get("user_question", ""),
                "created": i.get("created_at", ""),
            })
        return {"success": True, "items": items, "count": len(items)}

    def get_review(self, review_id: int) -> Optional[Dict]:
        return self.get_item(review_id)

    def pending_count(self, review_type: Optional[str] = None) -> int:
        """Count pending reviews, optionally by type."""
        if review_type:
            pending = self.list_items(status="pending")
            return len([
                i for i in pending
                if i.get("review_type") == review_type
            ])
        return self._q.pending_count()

    def paused_count(self) -> int:
        return len(self.list_items(status="paused"))

    def get_recent_completed(
        self,
        limit: int = 20,
        review_type: Optional[str] = None,
    ) -> list:
        done = self.list_items(status="done")
        if review_type:
            done = [i for i in done if i.get("review_type") == review_type]
        return done[-limit:]

    # ═══════════════════════════════════════
    #  User Requests CRUD
    # ═══════════════════════════════════════

    def create_user_request(
        self,
        source_type: str,
        source_id: int,
        question: str,
        context: str = "",
    ) -> Dict[str, Any]:
        if self._em_ref is None:
            return {"success": False, "error": "EntityManager не подключён"}
        data = {
            "source_type": source_type,
            "source_id": source_id,
            "question": question,
            "status": "pending",
            "context": context,
        }
        return self._em_ref.add_entry(
            self.USER_REQUESTS_TYPE_ID,
            title=question,
            description=f"[{source_type}#{source_id}] {question}",
            data=data,
        )

    def list_user_requests(
        self,
        status: Optional[str] = None,
        last_n: int = 50,
    ) -> Dict[str, Any]:
        if self._em_ref is None:
            return {"success": False, "error": "EntityManager не подключён"}
        result = self._em_ref.list_entries(
            self.USER_REQUESTS_TYPE_ID, fields=["*"], limit=last_n,
        )
        entries = result.get("items", []) if result else []
        if status:
            entries = [
                e for e in entries
                if e.get("data", {}).get("status") == status
            ]
        items = []
        for e in entries:
            d = e.get("data", {})
            items.append({
                "id": e["id"],
                "question": d.get("question", ""),
                "type": d.get("type", ""),
                "source_type": d.get("source_type", "?"),
                "source_id": d.get("source_id"),
                "status": d.get("status", "?"),
                "response": d.get("response", ""),
                "context": d.get("context", ""),
                "data": dict(d),
                "created": e.get("created_at", ""),
            })
        return {"success": True, "items": items, "count": len(items)}

    def answer_user_request(
        self, request_id: int, response: str,
    ) -> Dict[str, Any]:
        if self._em_ref is None:
            return {"success": False, "error": "EntityManager не подключён"}
        entry_result = self._em_ref.get_entry(
            self.USER_REQUESTS_TYPE_ID, request_id,
        )
        current_data = {}
        if entry_result and entry_result.get("success"):
            current_data = dict(entry_result["entry"].get("data", {}) or {})
        self._em_ref.update_entry(
            self.USER_REQUESTS_TYPE_ID, request_id,
            data={**current_data, "status": "answered", "response": response},
        )
        resumed = False
        source_type = current_data.get("source_type")
        source_id = current_data.get("source_id")
        if source_type == "review" and source_id:
            self.resume_review(int(source_id), response)
            resumed = True
        elif source_type == "task" and source_id and self._task_queue:
            resumed = self._task_queue.resume_with_context(
                int(source_id), response,
            )
        return {"success": True, "answered": True, "resumed": resumed}

    def pending_user_requests_count(self) -> int:
        if self._em_ref is None:
            return 0
        result = self._em_ref.list_entries(
            self.USER_REQUESTS_TYPE_ID, fields=["*"],
        )
        items = result.get("items", []) if result else []
        return len([
            e for e in items
            if e.get("data", {}).get("status") == "pending"
        ])

    def get_status(self) -> Dict[str, Any]:
        return {
            "reviews_pending": self.pending_count(),
            "reviews_pending_reflection": self.pending_count("reflection_review"),
            "reviews_pending_task": self.pending_count("task_review"),
            "reviews_paused": self.paused_count(),
            "user_requests_pending": self.pending_user_requests_count(),
        }
