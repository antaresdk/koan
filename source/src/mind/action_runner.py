"""
action_runner.py — единая точка входа для всех видимых LLM-действий.

Согласно `docs/architecture/unified_llm_action_pipeline.md`:
- Каждое видимое исполнение режима (включая ответ пользователю в чате)
  идёт через ActionRunner.
- ActionRunner создаёт каноническую запись `llm_actions` через EntityManager.
- Записи фида формируются ТОЛЬКО проекцией (FeedProjection) — режимы и
  ActionRunner не пушат фид напрямую.
- Полный промпт хранится в `data.prompt_context.full_prompt`.

Lifecycle:
    runner = ActionRunner(entity_manager)
    handle = runner.start(
        mode="reflect",            # chat | task | review | reflect | learn | ...
        kind="text",               # text | vision
        source="background",       # gui | background | satellite | ...
        goal="Подумать над X",
        prompt_context={
            "system_prompt": "...",
            "user_prompt": "...",
            "full_prompt": "...",
            "tools_schema": [...],
            "extra_context": {...},
        },
        model="qwen2.5:14b",
        parent_action_id=None,
    )
    handle.append_body(token)              # стрим
    handle.add_tool_call(name, args, ok)
    handle.complete(result_data=..., body_final="...")
    # либо: handle.fail(error="..."), handle.cancel()

Замечание про Phase 4 миграцию:
- Этот модуль — фундамент. Подключение к режимам идёт постепенно
  (см. todo Phase 4 в спецификации).
- До завершения миграции старый Action (action.py) и прямые _push_feed
  сосуществуют с ActionRunner.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional


ACTION_ENTITY_TYPE = "llm_actions"


# ── Допустимые значения (для самопроверок) ───────────────────────────

VALID_KINDS = {"text", "vision"}

VALID_STATUSES = {"created", "executing", "done", "failed", "cancelled"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── Handle: тонкая ссылка на запись llm_actions ──────────────────────

@dataclass
class ActionHandle:
    """Ссылка на конкретный llm_action. Обновляет запись в EntityManager."""

    action_id: str
    entity_id: Optional[int]
    mode: str
    kind: str
    source: str
    runner: "ActionRunner"

    # in-memory state
    body_live: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    screenshots: List[str] = field(default_factory=list)
    contexts: List[Dict[str, Any]] = field(default_factory=list)

    started_at_mono: float = field(default_factory=time.monotonic)
    status: str = "created"

    # ── Lifecycle ──

    def mark_executing(self) -> None:
        if self.status != "created":
            return
        self.status = "executing"
        self.runner._transition(self, "executing", extra_data={
            "started_at": _now_iso(),
        })

    def append_body(self, chunk: str) -> None:
        """Добавить кусок к body_live (стриминг)."""
        if not chunk:
            return
        self.body_live += chunk
        self.runner._update_data(self, {"body_live": self.body_live})

    def add_tool_call(self, name: str, args: Optional[Dict] = None,
                      result_snippet: str = "", ok: bool = True) -> None:
        self.tool_calls.append({
            "name": name,
            "args": args or {},
            "result": (result_snippet or "")[:400],
            "ok": ok,
            "ts": _now_iso(),
        })
        self.runner._update_data(self, {"tool_calls": self.tool_calls})

    def add_screenshot(self, path: str, label: str = "") -> None:
        if not path:
            return
        self.screenshots.append(path)
        if label:
            self.contexts.append({"type": "screenshot", "ref": path,
                                  "title": label})
        self.runner._update_data(self, {
            "screenshots": self.screenshots,
            "contexts": self.contexts,
        })

    def complete(self, *, result_data: Optional[Dict] = None,
                 body_final: Optional[str] = None) -> None:
        if self.status in ("done", "failed", "cancelled"):
            return
        self.status = "done"
        extra: Dict[str, Any] = {"completed_at": _now_iso()}
        if result_data is not None:
            extra["result"] = result_data
        if body_final is not None:
            extra["body_final"] = body_final
        elif self.body_live:
            extra["body_final"] = self.body_live
        self.runner._transition(self, "done", extra_data=extra)

    def fail(self, error: str) -> None:
        if self.status in ("done", "failed", "cancelled"):
            return
        self.status = "failed"
        self.runner._transition(self, "failed", extra_data={
            "completed_at": _now_iso(),
            "error": (error or "")[:2000],
        })

    def cancel(self) -> None:
        if self.status in ("done", "failed", "cancelled"):
            return
        self.status = "cancelled"
        self.runner._transition(self, "cancelled", extra_data={
            "completed_at": _now_iso(),
        })


# ── Runner ────────────────────────────────────────────────────────────

class ActionRunner:
    """Создаёт и управляет записями llm_actions через EntityManager.

    Не зависит от feed/SSE: видимость в фиде обеспечивает FeedProjection,
    которая слушает transitions EntityManager.
    """

    def __init__(self, entity_manager: Any,
                 model_resolver: Optional[Callable[..., str]] = None):
        self._em = entity_manager
        self._model_resolver = model_resolver

    def set_model_resolver(self, model_resolver: Optional[Callable[..., str]]) -> None:
        """Установить единый resolver модели для всех llm_actions."""
        self._model_resolver = model_resolver

    def _resolve_model(self, *, mode: str, source: str, explicit_model: str) -> str:
        model = str(explicit_model or "").strip()
        if model or self._model_resolver is None:
            return model
        try:
            return str(
                self._model_resolver(
                    mode=mode, source=source, explicit_model=explicit_model,
                ) or ""
            ).strip()
        except TypeError:
            try:
                return str(self._model_resolver(mode, source, explicit_model) or "").strip()
            except Exception:
                return ""
        except Exception:
            return ""

    def start(
        self,
        *,
        mode: str,
        kind: str = "text",
        source: str = "background",
        goal: str = "",
        title: Optional[str] = None,
        prompt_context: Optional[Dict[str, Any]] = None,
        model: str = "",
        parent_action_id: Optional[str] = None,
        parent_chain: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
    ) -> ActionHandle:
        """Создать новую запись llm_actions в статусе 'created'."""
        if kind not in VALID_KINDS:
            kind = "text"
        model = self._resolve_model(
            mode=mode,
            source=source,
            explicit_model=model,
        )
        action_id = uuid.uuid4().hex[:12]
        entry_title = title or goal or f"{mode} action"
        body_live = ""
        data: Dict[str, Any] = {
            "action_id": action_id,
            "mode": mode,
            "kind": kind,
            "source": source,
            "status": "created",
            "parent_action_id": parent_action_id,
            "parent_chain": parent_chain,
            "goal": goal,
            "body_live": body_live,
            "body_final": "",
            "prompt_context": prompt_context or {},
            "model": model,
            "tool_calls": [],
            "screenshots": [],
            "contexts": [],
            "result": None,
            "error": "",
            "tags": list(tags or []),
            "started_at": "",
            "completed_at": "",
        }

        entity_id: Optional[int] = None
        if self._em is not None:
            try:
                res = self._em.add_entry(
                    ACTION_ENTITY_TYPE, entry_title,
                    description=goal,
                    data=data,
                    status="created",
                    action_uuid=action_id,
                )
                if isinstance(res, dict) and res.get("success", True):
                    eid = res.get("id") or res.get("entry_id")
                    if isinstance(eid, int):
                        entity_id = eid
            except Exception:
                # Не валим LLM-исполнение из-за entity store
                entity_id = None

        return ActionHandle(
            action_id=action_id,
            entity_id=entity_id,
            mode=mode,
            kind=kind,
            source=source,
            runner=self,
        )

    # ── internal mutators ──

    def _update_data(self, handle: ActionHandle,
                     patch: Dict[str, Any]) -> None:
        if self._em is None or handle.entity_id is None:
            return
        try:
            current = self._em.get_entry(ACTION_ENTITY_TYPE, handle.entity_id)
            if not current:
                return
            data = dict(current.get("data") or {})
            data.update(patch)
            self._em.update_entry(ACTION_ENTITY_TYPE, handle.entity_id,
                                  data=data)
        except Exception:
            pass

    def _transition(self, handle: ActionHandle, new_status: str,
                    extra_data: Optional[Dict[str, Any]] = None) -> None:
        if self._em is None or handle.entity_id is None:
            return
        # Обновим data полей до transition: проекция увидит финальные данные
        if extra_data:
            self._update_data(handle, {**extra_data, "status": new_status})
        try:
            self._em.transition(ACTION_ENTITY_TYPE, handle.entity_id,
                                new_status)
        except Exception:
            pass
