"""
action.py — прослеживаемая сущность для каждого LLM-действия.

Каждое фоновое действие (рефлексия, ревью, обучение, аудит, планирование)
создаёт Action → выполняет через execute_action() → завершает lifecycle.

Архитектура:
  ActionStatus — enum состояний (created → executing → done/failed/cancelled)
  Action       — dataclass: id, type, status, parent_id, feed интеграция
  ACTION_FEED_TYPES — маппинг action_type → (live_type, done_type)

Lifecycle:
  action = Action.create("reflect", env=self, goal="...", ...)
  action.start()                          # status=executing
  exec_result = execute_action(action, env=self, context=ctx, ...)
  action.complete(env, feed_title=..., feed_body=..., feed_data=...)
  # или: action.fail(env, error=...) / action.cancel(env)

Parent chains:
  child = Action.create("review", env=self, parent=reflect_action, ...)
  # auto chain → {"type": "reflect", "id": ..., "title": ...}
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# ═══════════════════════════════════════════════════════════════════════
#  ActionStatus
# ═══════════════════════════════════════════════════════════════════════

class ActionStatus(str, Enum):
    """Состояния Action."""
    CREATED = "created"
    EXECUTING = "executing"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


# ═══════════════════════════════════════════════════════════════════════
#  Feed type маппинг
# ═══════════════════════════════════════════════════════════════════════

# action_type → (live_type, done_type)
ACTION_FEED_TYPES: Dict[str, tuple] = {
    "reflect":      ("reflection_live", "reflection"),
    "review":       ("review_live", "review_done"),
    "learn":        ("learn_started", "learn_done"),
    "audit_gap":    ("audit_started", "audit_done"),
    "task_plan":    ("task_started", "task_started"),
    "task_review":  ("plan_review", "plan_review"),
}

# action_type → default feed source
ACTION_FEED_SOURCES: Dict[str, str] = {
    "reflect":      "reflection_engine",
    "review":       "review_engine",
    "learn":        "learn_engine",
    "audit_gap":    "audit_engine",
    "task_plan":    "task_engine",
    "task_review":  "task_engine",
}

# Per-call LLM telemetry in the feed. Declared here so readers that filter it
# need no literal of their own (test_unified_llm_action_lockdown).
LLM_TELEMETRY_TYPES = frozenset({"llm_busy", "llm_done"})


# ═══════════════════════════════════════════════════════════════════════
#  Action dataclass
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class Action:
    """Прослеживаемая сущность для LLM-действия.

    Лёгкий in-memory объект (не ORM, не персистентный).
    Трассируоансть обеспечивается через action_id в feed entries.
    """
    id: str = ""
    type: str = ""
    status: ActionStatus = ActionStatus.CREATED
    goal: str = ""

    # ── Parent chain ──
    parent_id: Optional[str] = None
    parent_chain: Optional[Dict[str, Any]] = None  # Chain dict от родителя

    # ── Tags ──
    tags: List[str] = field(default_factory=list)

    # ── Результат ──
    result_data: Optional[Dict[str, Any]] = None
    result_response: str = ""
    error: str = ""
    retry_count: int = 0

    # ── Timestamps ──
    created_at: float = 0.0
    started_at: Optional[float] = None
    completed_at: Optional[float] = None

    # ── Feed ──
    feed_entry_id: Optional[int] = None

    # ── Metadata (mode-specific) ──
    metadata: Dict[str, Any] = field(default_factory=dict)

    # ── Entity-backed mirror (Phase 2 transition) ──
    handle: Optional[Any] = None  # ActionHandle from action_runner.py

    # ─────────────────────────────────────────────────────────────────
    #  Factory
    # ─────────────────────────────────────────────────────────────────

    @classmethod
    def create(
        cls,
        action_type: str,
        *,
        env=None,
        goal: str = "",
        parent: Optional[Action] = None,
        parent_id: Optional[str] = None,
        parent_chain: Optional[Dict] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict] = None,
        # Feed params (optional — if env has _push_feed)
        feed_type: Optional[str] = None,
        feed_title: Optional[str] = None,
        feed_body: str = "",
        feed_data: Optional[Dict] = None,
        feed_chain: Optional[Dict] = None,
        feed_source: Optional[str] = None,
        feed_contexts: Optional[List[Dict]] = None,
    ) -> Action:
        """Создать Action + опциональный push в feed.

        Args:
            action_type: Тип действия ("reflect", "review", "learn", ...)
            env: Mixin self (должен иметь _push_feed для feed интеграции)
            goal: Человекочитаемая цель
            parent: Родительский Action (для цепочки reflect→review→task)
            parent_id: ID родителя (альтернатива parent)
            parent_chain: Chain dict родителя (альтернатива parent)
            tags: Теги действия
            metadata: Доп. данные (mode-specific)
            feed_type: Override live feed type (по умолчанию из ACTION_FEED_TYPES)
            feed_title: Заголовок feed entry (по умолчанию goal)
            feed_body: Тело feed entry
            feed_data: Доп. данные feed entry
            feed_chain: Override feed chain (по умолчанию из parent)
            feed_source: Override feed source
            feed_contexts: Feed contexts list

        Returns:
            Новый Action с feed_entry_id если push прошёл.
        """
        # Resolve parent
        _parent_id = parent_id or (parent.id if parent else None)
        _parent_chain = parent_chain or (parent.as_chain() if parent else None)

        action = cls(
            id=uuid.uuid4().hex[:12],
            type=action_type,
            status=ActionStatus.CREATED,
            goal=goal,
            parent_id=_parent_id,
            parent_chain=_parent_chain,
            tags=tags or [],
            created_at=time.time(),
            metadata=metadata or {},
        )

        # Auto-push feed entry
        if env and hasattr(env, '_push_feed'):
            live_type = feed_type or ACTION_FEED_TYPES.get(
                action_type, (action_type, action_type))[0]
            title = feed_title or goal or f"Action: {action_type}"
            source = feed_source or ACTION_FEED_SOURCES.get(action_type, "system")
            chain = feed_chain or _parent_chain

            data = {**(feed_data or {}), **action._action_fields()}
            try:
                entry = env._push_feed(
                    live_type, title, feed_body,
                    data=data,
                    source=source,
                    chain=chain,
                    contexts=feed_contexts,
                )
                if entry:
                    action.feed_entry_id = entry.get("id")
            except Exception:
                pass  # Feed unavailable — action still created

        # Mirror в entity llm_actions через ActionRunner (Phase 2 transition).
        # legacy_feed_managed=True → FeedProjection пропускает (карточки уже
        # отрендерены через _push_feed выше).
        try:
            runner = None
            tools = getattr(env, "tools", None) if env else None
            if tools is not None:
                runner = getattr(tools, "action_runner", None)
            if runner is None and env is not None:
                runner = getattr(env, "action_runner", None)
            if runner is not None:
                source = feed_source or ACTION_FEED_SOURCES.get(action_type, "background")
                handle = runner.start(
                    mode=action_type,
                    kind="text",
                    source=source,
                    goal=goal or "",
                    title=(feed_title or goal or f"Action: {action_type}")[:120],
                    parent_action_id=_parent_id,
                    parent_chain=_parent_chain,
                    tags=tags or [],
                )
                # Пометить как legacy-managed чтобы FeedProjection не дублировал
                try:
                    runner._update_data(handle, {"legacy_feed_managed": True})
                except Exception:
                    pass
                action.handle = handle
        except Exception:
            pass

        return action

    # ─────────────────────────────────────────────────────────────────
    #  Lifecycle
    # ─────────────────────────────────────────────────────────────────

    def start(self) -> Action:
        """Перевести в executing."""
        self.status = ActionStatus.EXECUTING
        self.started_at = time.time()
        if self.handle is not None:
            try:
                self.handle.mark_executing()
            except Exception:
                pass
        return self

    def complete(
        self,
        env=None,
        *,
        result_data: Optional[Dict] = None,
        response: str = "",
        feed_type: Optional[str] = None,
        feed_title: Optional[str] = None,
        feed_body: Optional[str] = None,
        feed_data: Optional[Dict] = None,
    ) -> Action:
        """Завершить успешно. Обновляет feed entry если есть.

        Args:
            env: Mixin self (для _update_feed)
            result_data: Parsed данные из валидатора
            response: Очищенный ответ LLM
            feed_type: Override done feed type
            feed_title: Обновить заголовок feed entry
            feed_body: Обновить тело feed entry
            feed_data: Доп. данные для feed entry (мержатся)
        """
        self.status = ActionStatus.DONE
        self.completed_at = time.time()
        if result_data is not None:
            self.result_data = result_data
        if response:
            self.result_response = response

        if self.feed_entry_id and env and hasattr(env, '_update_feed'):
            done_type = feed_type or ACTION_FEED_TYPES.get(
                self.type, (self.type, self.type))[1]
            kw: Dict[str, Any] = {
                "data": {**(feed_data or {}), **self._action_fields()},
            }
            if done_type:
                kw["type"] = done_type
            if feed_title:
                kw["title"] = feed_title
            if feed_body is not None:
                kw["body"] = feed_body
            try:
                env._update_feed(self.feed_entry_id, **kw)
            except Exception:
                pass

        if self.handle is not None:
            try:
                self.handle.complete(
                    result_data=result_data,
                    body_final=response or feed_body or "",
                )
            except Exception:
                pass

        return self

    def fail(
        self,
        env=None,
        error: str = "",
        *,
        feed_title: Optional[str] = None,
        feed_data: Optional[Dict] = None,
    ) -> Action:
        """Завершить с ошибкой."""
        self.status = ActionStatus.FAILED
        self.completed_at = time.time()
        if error:
            self.error = error

        if self.feed_entry_id and env and hasattr(env, '_update_feed'):
            data = {
                **(feed_data or {}),
                **self._action_fields(),
                "status": "error",
            }
            kw: Dict[str, Any] = {"data": data}
            if feed_title:
                kw["title"] = feed_title
            try:
                env._update_feed(self.feed_entry_id, **kw)
            except Exception:
                pass

        if self.handle is not None:
            try:
                self.handle.fail(error=error or "")
            except Exception:
                pass

        return self

    def cancel(
        self,
        env=None,
        *,
        feed_title: Optional[str] = None,
        feed_data: Optional[Dict] = None,
    ) -> Action:
        """Отменить (прервано)."""
        self.status = ActionStatus.CANCELLED
        self.completed_at = time.time()

        if self.feed_entry_id and env and hasattr(env, '_update_feed'):
            data = {
                **(feed_data or {}),
                **self._action_fields(),
                "status": "cancelled",
            }
            kw: Dict[str, Any] = {"data": data}
            if feed_title:
                kw["title"] = feed_title
            try:
                env._update_feed(self.feed_entry_id, **kw)
            except Exception:
                pass

        if self.handle is not None:
            try:
                self.handle.cancel()
            except Exception:
                pass

        return self

    # ─────────────────────────────────────────────────────────────────
    #  Feed helpers
    # ─────────────────────────────────────────────────────────────────

    def update_feed(self, env, **kwargs) -> None:
        """Proxy для промежуточных обновлений feed entry.

        Используется для streaming progress, статусов и т.п.
        Автоматически мержит action_id в data.
        """
        if not self.feed_entry_id or not env or not hasattr(env, '_update_feed'):
            return
        # Ensure action_id is in data
        if "data" in kwargs and isinstance(kwargs["data"], dict):
            kwargs["data"].setdefault("action_id", self.id)
        try:
            env._update_feed(self.feed_entry_id, **kwargs)
        except Exception:
            pass

    def as_chain(self) -> Dict[str, Any]:
        """Chain dict для дочерних Actions / feed entries.

        Используется как chain= при создании child Action
        или child feed entry.
        """
        return {
            "type": self.type,
            "id": self.feed_entry_id or self.id,
            "title": self.goal[:80] if self.goal else f"Action:{self.type}",
        }

    # ─────────────────────────────────────────────────────────────────
    #  Serialization
    # ─────────────────────────────────────────────────────────────────

    def _action_fields(self) -> Dict[str, Any]:
        """Action-поля для включения в feed data (backward compat).

        Новые поля — не ломают старый GUI (игнорируются),
        но позволяют новым фичам отслеживать цепочки.
        """
        d: Dict[str, Any] = {
            "action_id": self.id,
            "action_type": self.type,
            "action_status": self.status.value if isinstance(self.status, ActionStatus) else self.status,
        }
        if self.parent_id:
            d["parent_action_id"] = self.parent_id
        if self.retry_count:
            d["retry_count"] = self.retry_count
        return d

    @property
    def duration(self) -> Optional[float]:
        """Длительность выполнения (секунды) или None."""
        if self.started_at and self.completed_at:
            return self.completed_at - self.started_at
        return None

    def __repr__(self) -> str:
        dur = f" {self.duration:.1f}s" if self.duration else ""
        parent = f" ←{self.parent_id[:8]}" if self.parent_id else ""
        return (
            f"Action({self.type}/{self.id[:8]} "
            f"{self.status.value}{dur}{parent})"
        )
