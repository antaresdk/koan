"""
task.py — режим выполнения задач: планирование, разведка, агентский цикл, ревью.
"""

import datetime as _dt
import time
from typing import Optional

from logger import log, _safe_print
from ..constants import MODE_RESOURCE_GRAPH_TASK, MODE_TASK, CHAIN_BALANCER, CHAIN_USER
from action_context import ActionContext, build_task_context, build_task_review_context
from action_executor import execute_action
from action import Action
from .resource_learn import execute_resource_recheck_task


# Максимум прерываний задачи (watchdog/chat) перед fail
# Защита от бесконечного цикла: interrupt → pending → pick → interrupt
MAX_INTERRUPT_RETRIES = 5


class TaskMixin:
    """Mixin: режим выполнения фоновых задач."""

    # Current task chain context — set at the start of _do_task, used by sub-methods
    _current_task_chain: dict = None

    def _task_chain(self, task_id=None, task_title=None) -> dict:
        """Build a chain context for the current task."""
        if task_id is not None:
            return {"type": "task", "id": task_id, "title": str(task_title or f"Задача #{task_id}")[:80]}
        return self._current_task_chain or {}

    def _return_task_to_pending(self, task_id: int, phase: str, context_text: str = "") -> bool:
        """Вернуть задачу в pending после interrupt с отслеживанием количества прерываний.

        Returns:
            True если задача возвращена в pending, False если зафейлена (лимит прерываний).
        """
        task_obj = self._task_stack.get_task(task_id)
        if not task_obj or task_obj["status"] != "in_progress":
            return False

        # Инкрементируем счётчик прерываний
        interrupt_count = task_obj.get("interrupt_count", 0) + 1
        task_obj["interrupt_count"] = interrupt_count

        if interrupt_count >= MAX_INTERRUPT_RETRIES:
            # Лимит прерываний — эскалация на внешний LLM
            _task_title = task_obj.get("title", f"Задача #{task_id}")
            _task_desc = task_obj.get("description", "")
            reason = (f"Задача прерывалась {interrupt_count} раз (лимит {MAX_INTERRUPT_RETRIES}). "
                      f"Последняя фаза: {phase}")
            log.warn("reflections", f"⚠ Задача #{task_id}: {reason}")
            _escalated = False
            if hasattr(self, '_auto_enqueue_task_to_copilot'):
                _escalated = self._auto_enqueue_task_to_copilot(
                    title=_task_title,
                    description=(
                        f"{_task_desc}\n\n"
                        f"⚠️ Эскалация: задача прерывалась {interrupt_count} раз. "
                        f"Фаза: {phase}. Локальная модель не справилась."),
                    priority="normal",
                    source="task_escalation",
                    complexity="high")
            self._task_stack.fail(task_id, reason + (" → эскалирована" if _escalated else ""))
            self._stats["tasks_failed"] = self._stats.get("tasks_failed", 0) + 1
            self._push_feed(
                "task_escalated" if _escalated else "task_failed",
                _task_title,
                reason + ("\n🔄 Эскалирована на внешний LLM." if _escalated else ""),
                {"task_id": task_id, "interrupt_count": interrupt_count, "phase": phase, "escalated": _escalated},
                source="task_engine",
                chain=self._task_chain(task_id, _task_title))
            _esc_icon = '\033[93m🔄' if _escalated else '\033[91m❌'
            _esc_sfx = ' → эскалирована' if _escalated else ''
            _safe_print(f"  {_esc_icon} Задача #{task_id}: {interrupt_count} прерываний{_esc_sfx}\033[0m")
            return False

        # Возвращаем в pending
        task_obj["status"] = "pending"
        task_obj["started_at"] = None
        if context_text:
            existing = task_obj.get("attached_context", "")
            task_obj["attached_context"] = (existing + "\n\n" + context_text).strip() if existing else context_text
        self._task_stack._save()
        _safe_print(
            f"  \033[90m(задача #{task_id} → pending, прерывание"
            f" {interrupt_count}/{MAX_INTERRUPT_RETRIES}, фаза: {phase})\033[0m")
        log.action("reflections",
            f"Задача #{task_id} прервана на {phase}, контекст сохранён"
            f" (попытка {interrupt_count}/{MAX_INTERRUPT_RETRIES})")
        self._push_feed("task_interrupted", f"⏸ {task_obj.get('title', f'Задача #{task_id}')}",
            f"Прервана на фазе: {phase} (попытка {interrupt_count}/{MAX_INTERRUPT_RETRIES})"
            f"\nВозвращена в очередь, контекст сохранён.",
            {"task_id": task_id, "phase": phase, "interrupt_count": interrupt_count},
            source="task_engine",
            chain=self._task_chain(task_id, task_obj.get("title", "")))
        return True

    @staticmethod
    def _format_steps_markdown(steps):
        """Форматирует лог шагов в markdown-текст для отображения в фиде."""
        if not steps:
            return ""
        lines = []
        for s in steps:
            icon = "✓" if s.get("success") else "✗"
            tool = s.get("tool", "?")
            # Краткое превью аргументов
            args_raw = s.get("args", "")
            if isinstance(args_raw, str) and len(args_raw) > 80:
                args_raw = args_raw[:80] + "…"
            # Краткое превью результата
            res = s.get("result", "")
            if isinstance(res, str) and len(res) > 120:
                res = res[:120] + "…"
            lines.append(f"{icon} **{tool}** `{args_raw}`")
            if res:
                lines.append(f"  → {res}")
        return "\n".join(lines)

    def _finish_fast_task(self, task: dict, task_desc: str, result: str) -> None:
        task_id = int(task.get("id") or 0)
        task_title = task.get("title", task.get("description", ""))
        is_user_task = task.get("source") == "user"
        self._last_task_steps = []

        if is_user_task:
            self._task_stack.complete(task_id, result)
            self._stats["tasks_completed"] += 1
            self._push_activity("task_done", f"Задача #{task_id} ✅ выполнена (fast-path)")
            self._push_feed(
                "task_done",
                f"✅ {task_title}",
                    (
                        f"✅ Задача от пользователя выполнена fast-path.\n"
                        f"Описание: {task_desc[:300]}\n"
                        f"Результат: {result[:800]}"
                    ),
                {"task_id": task_id, "steps": [], "source": task.get("source", "")},
                source="task_engine",
                context_ref=f"feed#{self._task_feed_eid}" if getattr(self, "_task_feed_eid", None) else "",
                chain=self._task_chain(),
            )
            _safe_print(f"\n  \033[92m✅ Задача #{task_id} (fast-path) выполнена\033[0m")
            return

        self._task_stack.set_reviewing(task_id, result)
        self._stats["tasks_completed"] += 1
        self._push_activity("task_reviewing", f"Задача #{task_id} → ревью (fast-path)")
        self._push_feed(
            "task_reviewing",
            task_title,
            (
                "Задача выполнена fast-path, результат отправлен на ревью.\n"
                f"Описание: {task_desc[:300]}\n"
                f"Результат: {result[:500]}"
            ),
            {"task_id": task_id, "steps": [], "fast_path": True},
            source="task_engine",
            context_ref=f"feed#{self._task_feed_eid}" if getattr(self, "_task_feed_eid", None) else "",
            chain=self._task_chain(),
        )
        _safe_print(f"\n  \033[36m🔍 Фоновая задача #{task_id} → ревью (fast-path)\033[0m")
        self._create_task_review(
            task_id,
            task_title,
            task_desc,
            "reviewing",
            result,
            task_feed_eid=getattr(self, "_task_feed_eid", None),
        )

    def _recover_stuck_tasks(self):
        """Fail задачи зависшие в in_progress/reviewing дольше STUCK_TASK_MAX_AGE секунд."""
        if self._task_stack is None:
            return
        now = _dt.datetime.now()
        for t in self._task_stack._items:
            if t["status"] == "in_progress":
                started_str = t.get("started_at")
                if not started_str:
                    continue
                try:
                    started = _dt.datetime.strptime(started_str, "%Y-%m-%d %H:%M:%S")
                    age_sec = (now - started).total_seconds()
                    if age_sec > self.STUCK_TASK_MAX_AGE:
                        tid = t["id"]
                        log.warn("reflections",
                            f"🔄 Задача #{tid} зависла in_progress {age_sec/60:.0f} мин → failed (авто-recovery)")
                        self._task_stack.fail(tid,
                            f"Зависла {int(age_sec/60)} мин (>{self.STUCK_TASK_MAX_AGE//60} мин), авто-recovery")
                except Exception:
                    pass
            elif t["status"] == "reviewing":
                tid = t["id"]
                started_str = t.get("started_at")
                if not started_str:
                    continue

                # Сначала проверяем абсолютный таймаут — reviewing дольше 60 мин = зависла
                _abs_timeout = getattr(self, 'REVIEWING_ABSOLUTE_TIMEOUT', 3600)
                try:
                    started = _dt.datetime.strptime(started_str, "%Y-%m-%d %H:%M:%S")
                    age_sec = (now - started).total_seconds()
                except Exception:
                    continue

                if age_sec > _abs_timeout:
                    log.warn("reflections",
                        f"🔄 Задача #{tid} зависла в reviewing {age_sec/60:.0f} мин → failed (абсолютный таймаут)")
                    self._task_stack.fail(tid,
                        f"Зависла в reviewing {int(age_sec/60)} мин (лимит {_abs_timeout//60} мин), авто-recovery")
                    continue

                # Обычная проверка: нет ревью в очереди + > STUCK_TASK_MAX_AGE
                has_review = False
                if self._review_manager and hasattr(self._review_manager, '_review_stack'):
                    for r in self._review_manager._review_stack._items:
                        if (r.get("review_type") == "task_review"
                                and r.get("data", {}).get("target_id") == tid
                                and r.get("status") in ("pending", "in_progress", "paused")):
                            has_review = True
                            break
                if not has_review:
                    if age_sec > self.STUCK_TASK_MAX_AGE:
                        log.warn("reflections",
                            f"🔄 Задача #{tid} зависла в reviewing {age_sec/60:.0f} мин без ревью → failed")
                        self._task_stack.fail(tid,
                            f"Зависла в reviewing {int(age_sec/60)} мин без task_review, авто-recovery")

    def _do_task(self):
        """Взять задачу source='reflection' из стека и выполнить через агентский цикл."""
        if self._task_stack is None:
            return
        if self._interrupted():
            return

        self._recover_stuck_tasks()

        task = self._task_stack.pop()
        if task is None:
            self._do_reflect()
            return

        # Rate limit pre-check: if we're still in backoff, return task to pending
        _rl_until = getattr(self, '_rate_limit_until', 0)
        if _rl_until and time.monotonic() < _rl_until:
            _rl_remaining = _rl_until - time.monotonic()
            log.warn("reflections",
                f"⏳ Rate limit active ({_rl_remaining:.0f}с осталось) — "
                f"задача #{task['id']} возвращена в очередь")
            # Return task to pending (re-add to stack)
            self._task_stack.add(
                task.get("title", ""),
                description=task.get("description", ""),
                priority=task.get("priority", "normal"),
                source=task.get("source", ""),
            )
            return

        self._active = True
        self._current_mode = getattr(self, "_task_mode_override", MODE_TASK) or MODE_TASK
        task_id = task["id"]
        task_title = task.get("title", task.get("description", ""))
        task_desc = task.get("description", "") or task_title

        # Контекст от пользователя (после pause → resume_with_context)
        attached = task.get("attached_context", "")
        if attached:
            task_desc = f"{task_desc}\n\n📋 КОНТЕКСТ ОТ ПОЛЬЗОВАТЕЛЯ:\n{attached}"

        self._push_activity("task_start", f"Задача #{task_id}: {task_title[:80]}")
        _task_origin_ref = task.get("context_ref", "") or ""
        # Build chain from task's parent (who spawned this task)
        _task_source = task.get("source", "")
        if _task_source == "user":
            _task_origin_chain = CHAIN_USER
        elif _task_origin_ref and "#" in _task_origin_ref:
            _ref_type, _, _ref_id_str = _task_origin_ref.partition("#")
            try:
                _ref_id = int(_ref_id_str)
            except (ValueError, TypeError):
                _ref_id = _ref_id_str or None
            _task_origin_chain = {"type": _ref_type, "id": _ref_id, "title": task_title[:80]}
        else:
            _task_origin_chain = CHAIN_BALANCER
        # Set current task chain for sub-methods
        self._current_task_chain = self._task_chain(task_id, task_title)
        _task_action = Action.create(
            "task_plan", env=self, goal=task_title,
            feed_title=task_title,
            feed_body=task_desc,
            feed_data={"task_id": task_id, "priority": task.get("priority", "normal"),
                       "source": task.get("source", "")},
            feed_source="task_engine",
            feed_chain=_task_origin_chain,
            feed_contexts=[{"type": "task", "ref": str(task_id), "title": task_title[:80]}])
        self._task_feed_eid = _task_action.feed_entry_id

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print(f"  \033[95m⚡ Фоновая задача #{task_id}\033[0m [{task.get('priority', '?')}]")
        _safe_print(f"  \033[93m{task_title}\033[0m\n")
        log.action("reflections", f"Выполнение задачи #{task_id}", task_title[:60])
        self._stats["tasks_executed"] += 1

        _used_skill_id = None
        _used_plan = None

        # Set current task ID on tools manager so dispatcher can reference it
        # when creating auto-subtasks for missing tools
        if hasattr(self, '_tools_manager') and self._tools_manager:
            self._tools_manager._current_bg_task_id = task_id

        try:
            fast_result = execute_resource_recheck_task(
                getattr(self, "_entity_manager", None),
                task,
            )
            if fast_result.get("handled"):
                self._task_abort_reason = None
                self._finish_fast_task(task, task_desc, str(fast_result.get("result") or ""))
                return

            # ── Фаза 0: Планирование ──
            plan = self._plan_task(task_desc)

            # ── Фаза 0.1: Классификация решения (через SkillManager) ──
            sm = getattr(self, '_skill_manager', None)
            if sm:
                plan_type, plan_data, _used_skill_id = sm.parse_plan_to_skill(plan)
            else:
                plan_type, plan_data = self._parse_plan_type(plan)

            # Паттерн: Нужен контекст от пользователя
            if plan_type == "needs_context":
                if not attached:
                    self._pause_task_for_user(task_id, task_title, plan_data)
                    return
                log.warn("reflections",
                    f"Задача #{task_id}: повторный запрос контекста — игнорируем")
                plan = None

            # Паттерн: Нужна разведка (анализ кода/файлов)
            if plan_type == "needs_discovery" and not self._interrupted():
                self._push_feed("task_discovery", f"🔎 Разведка для #{task_id}",
                    f"Задача требует предварительного анализа.\nЦель: {plan_data[:300]}",
                    {"task_id": task_id, "phase": "discovery", "goal": plan_data[:500]},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if self._task_feed_eid else "",
                    chain=self._task_chain())
                disc_plan = None
                if sm and _used_skill_id:
                    skill_entry = sm.get_skill(_used_skill_id)
                    if skill_entry:
                        disc_plan = skill_entry.get("data", {}).get("plan_template") or None
                discovery = self._discover_task_context(task_desc, plan_data, discovery_plan=disc_plan)
                if self._interrupted():
                    ctx = f"📋 ПРЕРВАННАЯ РАЗВЕДКА (частичный результат):\n{discovery[:2000]}" if discovery else ""
                    self._return_task_to_pending(task_id, "разведка", ctx)
                    return
                if discovery:
                    self._push_feed("task_discovery_done", f"🔎 Разведка #{task_id}: результат",
                        f"Обнаружено:\n{discovery[:600]}",
                        {"task_id": task_id, "phase": "discovery_done",
                         "discovery_len": len(discovery)},
                        source="task_engine",
                        context_ref=f"feed#{self._task_feed_eid}" if self._task_feed_eid else "",
                        chain=self._task_chain())
                    task_obj = self._task_stack.get_task(task_id)
                    if task_obj:
                        existing_ctx = task_obj.get("attached_context", "")
                        discovery_ctx = f"📋 РЕЗУЛЬТАТ РАЗВЕДКИ:\n{discovery[:3000]}"
                        if existing_ctx:
                            task_obj["attached_context"] = existing_ctx + "\n\n" + discovery_ctx
                        else:
                            task_obj["attached_context"] = discovery_ctx
                        self._task_stack._save()
                    task_desc_enriched = f"{task_desc}\n\n{discovery_ctx}"
                    plan = self._plan_task(task_desc_enriched)
                    if sm:
                        re_type, re_data, _ = sm.parse_plan_to_skill(plan)
                    else:
                        re_type, re_data = self._parse_plan_type(plan)
                    if re_type == "needs_context" and not attached:
                        self._pause_task_for_user(task_id, task_title, re_data)
                        return
                else:
                    plan = None

            _used_plan = plan

            # Пушим план в фид
            if plan:
                _plan_preview = plan.strip()[:2000]
                self._push_feed("plan_generated", f"🗺 План задачи #{task_id}",
                    _plan_preview,
                    {"task_id": task_id, "phase": "plan_generated"},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if self._task_feed_eid else "",
                    chain=self._task_chain())
                self._push_activity("plan_ready",
                    plan.strip(),
                    {"plan": plan.strip()})
            if self._interrupted():
                ctx = f"📋 ПРЕРВАННЫЙ ПЛАН (готов к ревью):\n{plan[:2000]}" if plan else ""
                self._return_task_to_pending(task_id, "планирование", ctx)
                return

            # ── Фаза 0.5: Ревью плана (пропускаем для авто-задач — экономим LLM-вызов) ──
            _is_auto_task = task.get("source") == "reflection"
            if plan and not self._interrupted() and not _is_auto_task:
                plan_approved = self._review_plan(task_id, task_desc, plan)
                if self._interrupted():
                    status_label = "одобрен" if plan_approved else "на ревью"
                    ctx = f"📋 ПЛАН ({status_label}):\n{plan[:2000]}"
                    self._return_task_to_pending(task_id, "ревью плана", ctx)
                    return
                if not plan_approved:
                    retry = self._task_stack.increment_retry(task_id)
                    if retry >= 3:
                        # Эскалация на внешний LLM вместо окончательного провала
                        _escalated = False
                        if hasattr(self, '_auto_enqueue_task_to_copilot'):
                            _escalated = self._auto_enqueue_task_to_copilot(
                                title=task_title,
                                description=(
                                    f"{task_desc}\n\n"
                                    f"⚠️ Эскалация: план отклонён {retry} раз "
                                    f"локальной моделью. Требуется более "
                                    f"сильная модель для планирования."),
                                priority="normal",
                                source="task_escalation",
                                context_ref=(f"feed#{self._task_feed_eid}"
                                             if getattr(self, '_task_feed_eid', None) else ""),
                                complexity="high")
                        self._task_stack.fail(
                            task_id, "План отклонён 3 раза подряд" + (" → эскалирована" if _escalated else ""))
                        self._stats["tasks_failed"] += 1
                        self._push_feed(
                            "task_escalated" if _escalated else "task_failed",
                            task_title,
                            (f"План отклонён после 3 попыток.\n"
                             f"{'🔄 Эскалирована на внешний LLM.' if _escalated else ''}"
                             f"\nОписание: {task_desc[:300]}"),
                            {"task_id": task_id, "escalated": _escalated},
                            source="task_engine",
                            context_ref=(f"feed#{self._task_feed_eid}"
                                         if getattr(self, '_task_feed_eid', None) else ""),
                            chain=self._task_chain())
                        _esc_icon2 = '\033[93m🔄' if _escalated else '\033[91m❌'
                        _esc_sfx2 = ' → эскалирована' if _escalated else ''
                        _safe_print(f"\n  {_esc_icon2} Задача #{task_id}: план отклонён {retry} раз{_esc_sfx2}\033[0m")
                    else:
                        task_obj = self._task_stack.get_task(task_id)
                        if task_obj and task_obj["status"] == "in_progress":
                            task_obj["status"] = "pending"
                            task_obj["started_at"] = None
                            self._task_stack._save()
                        _safe_print(f"  \033[93m⟳ План отклонён (попытка {retry}/3) — перепланирование\033[0m")
                    return

            self._task_abort_reason = None
            result = self._execute_task_agent(task_desc, plan=plan)

            # ── Pause-for-subtask: task needs a missing tool to be implemented first ──
            _subtask_id = getattr(self, '_task_pause_subtask', 0)
            if _subtask_id:
                self._task_pause_subtask = 0
                # Pause the parent task
                self._task_stack.pause(task_id,
                    f"Ожидание подзадачи #{_subtask_id}")
                # Store dependency link on the task item
                task_obj = self._task_stack.get_task(task_id)
                if task_obj:
                    task_obj["waiting_for_subtask"] = _subtask_id
                    # Preserve partial work for when task resumes
                    parts = []
                    if plan:
                        parts.append(f"📋 ПЛАН:\n{plan[:1500]}")
                    if result:
                        parts.append(f"📋 ЧАСТИЧНЫЙ РЕЗУЛЬТАТ:\n{result[:2000]}")
                    if parts:
                        existing_ctx = task_obj.get("attached_context", "")
                        new_ctx = "\n\n".join(parts)
                        if existing_ctx:
                            task_obj["attached_context"] = existing_ctx + "\n\n" + new_ctx
                        else:
                            task_obj["attached_context"] = new_ctx
                    self._task_stack._save()
                self._push_feed("task_paused", f"⏸ {task_title}",
                    f"Задача приостановлена: требуется инструмент, "
                    f"который ещё не реализован.\n"
                    f"Создана подзадача #{_subtask_id} на реализацию.\n"
                    f"Задача возобновится автоматически после выполнения подзадачи.",
                    {"task_id": task_id, "subtask_id": _subtask_id,
                     "status": "paused"},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                    chain=self._task_chain())
                _safe_print(f"\n  \033[36m⏸ Задача #{task_id} приостановлена → "
                           f"ожидание подзадачи #{_subtask_id}\033[0m")
                return

            # Получаем лог шагов от агента
            _task_steps = getattr(self, '_last_task_steps', None) or []

            # ── Структурная валидация: агент должен был вызвать хотя бы один write-инструмент ──
            _WRITE_TOOL_NAMES = {
                "write_file", "plugin_new", "plugin_edit",
                "entity_type_create", "entity_add", "entity_update",
                "manager_create", "shell",
            }
            _has_write = any(
                s.get("tool") in _WRITE_TOOL_NAMES and s.get("success")
                for s in _task_steps
            )
            # Также учитываем plugin:* вызовы (они создают данные)
            if not _has_write:
                _has_write = any(
                    s.get("tool", "").startswith("plugin:") and s.get("success")
                    for s in _task_steps
                )
            # Также проверяем динамические entity-инструменты (*_add)
            if not _has_write:
                _has_write = any(
                    s.get("tool", "").endswith("_add") and s.get("success")
                    for s in _task_steps
                )
            if not _has_write and result and len(_task_steps) > 3:
                _read_count = sum(1 for s in _task_steps if s.get("success"))
                # Если агент провёл >10 шагов чтения без единого артефакта — пустой результат
                # Но если шагов ≤10, считаем это аналитической задачей с текстовым отчётом
                if _read_count > 10:
                    log.warn("reflections",
                        f"Задача #{task_id}: {_read_count} шагов, 0 write-инструментов → пустой результат")
                    result = ""  # Принудительно обнуляем — пойдёт в ветку "пустой результат"
                else:
                    log.data("reflections", "task_result",
                        f"Задача #{task_id}: {_read_count} шагов без write, но текстовый результат сохранён")

            if self._interrupted():
                parts = []
                if plan:
                    parts.append(f"📋 ПЛАН:\n{plan[:1500]}")
                if result:
                    parts.append(f"📋 ЧАСТИЧНЫЙ РЕЗУЛЬТАТ ВЫПОЛНЕНИЯ:\n{result[:2000]}")
                ctx = "\n\n".join(parts) if parts else ""
                self._return_task_to_pending(task_id, "выполнение", ctx)
            elif self._task_abort_reason:
                _is_user_abort = task.get("source") == "user"
                if _is_user_abort:
                    self._task_stack.fail(task_id, self._task_abort_reason[:300])
                else:
                    self._task_stack.set_reviewing(task_id, "")
                self._stats["tasks_failed"] += 1
                self._push_activity("task_fail", f"Задача #{task_id}: {self._task_abort_reason}")
                _steps_md = self._format_steps_markdown(_task_steps)
                _abort_body = (
                    f"Причина: {self._task_abort_reason[:500]}\n"
                    f"Описание задачи: {task_desc[:300]}"
                )
                if _steps_md:
                    _abort_body += f"\n\n**Выполненные шаги:**\n{_steps_md}"
                self._push_feed("task_aborted", task_title,
                    _abort_body,
                    {"task_id": task_id, "steps": _task_steps},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                    chain=self._task_chain())
                _safe_print(f"\n  \033[91m❌ Фоновая задача #{task_id}: {self._task_abort_reason}\033[0m")
                if not _is_user_abort:
                    self._create_task_review(task_id, task_title, task_desc,
                        "aborted", self._task_abort_reason[:300],
                        task_feed_eid=getattr(self, '_task_feed_eid', None))
            elif result:
                result_stripped = result.strip()
                if (result_stripped.startswith('```tool') or
                        (result_stripped.startswith('{"tool"') and result_stripped.rstrip().endswith('}'))):
                    log.warn("reflections",
                        f"Задача #{task_id}: результат = необработанный tool-call, считаю failed")
                    self._task_stack.set_reviewing(task_id, "")
                    self._stats["tasks_failed"] += 1
                    self._push_activity("task_fail",
                        f"Задача #{task_id}: tool-call не был выполнен")
                    _safe_print(f"\n  \033[91m❌ Фоновая задача #{task_id}: tool-call не распознан\033[0m")
                    self._create_task_review(task_id, task_title, task_desc,
                        "failed", "Результат = непарсенный tool-call",
                        task_feed_eid=getattr(self, '_task_feed_eid', None))
                else:
                    _is_user_task = task.get("source") == "user"
                    _steps_md = self._format_steps_markdown(_task_steps)

                    if _is_user_task:
                        # User-задачи: auto-complete без ревью
                        self._task_stack.complete(task_id, result)
                        self._stats["tasks_completed"] += 1
                        self._push_activity("task_done", f"Задача #{task_id} ✅ выполнена (user)")
                        _done_body = (
                            f"✅ Задача от пользователя выполнена.\n"
                            f"Описание: {task_desc[:300]}\n"
                            f"Результат: {result[:800]}"
                        )
                        if _steps_md:
                            _done_body += f"\n\n**Выполненные шаги:**\n{_steps_md}"
                        self._push_feed("task_done", f"✅ {task_title}",
                            _done_body,
                            {"task_id": task_id, "steps": _task_steps, "source": "user"},
                            source="task_engine",
                            context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                            chain=self._task_chain())
                        _safe_print(f"\n  \033[92m✅ Задача #{task_id} (user) выполнена\033[0m")
                    else:
                        # Обычные задачи: → reviewing → task_review
                        self._task_stack.set_reviewing(task_id, result)
                        self._stats["tasks_completed"] += 1
                        self._push_activity("task_reviewing", f"Задача #{task_id} → ревью")
                        _review_body = (
                            f"Задача выполнена, результат отправлен на ревью.\n"
                            f"Описание: {task_desc[:300]}\n"
                            f"Результат: {result[:500]}"
                        )
                        if _steps_md:
                            _review_body += f"\n\n**Выполненные шаги:**\n{_steps_md}"
                        self._push_feed("task_reviewing", task_title,
                            _review_body,
                            {"task_id": task_id, "steps": _task_steps},
                            source="task_engine",
                            context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                            chain=self._task_chain())
                        _safe_print(f"\n  \033[36m🔍 Фоновая задача #{task_id} → ревью\033[0m")
                        self._create_task_review(task_id, task_title, task_desc, "reviewing", result,
                            task_feed_eid=getattr(self, '_task_feed_eid', None))
                    self._try_learn_skill(task_desc, _used_plan, result, _used_skill_id)
            else:
                _is_user_empty = task.get("source") == "user"
                # Empty result = definite failure for ALL tasks (no review needed)
                self._task_stack.fail(task_id, "Пустой результат")
                self._stats["tasks_failed"] += 1
                self._push_activity("task_fail", f"Задача #{task_id}: пустой результат")
                _steps_md = self._format_steps_markdown(getattr(self, '_last_task_steps', None) or [])
                _empty_body = f"Описание: {task_desc[:300]}\nРезультат: пустой"
                if _steps_md:
                    _empty_body += f"\n\n**Выполненные шаги:**\n{_steps_md}"
                self._push_feed("task_failed", f"❌ {task_title}",
                    _empty_body,
                    {"task_id": task_id, "reason": "empty_result",
                     "steps": getattr(self, '_last_task_steps', None) or []},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                    chain=self._task_chain())
                _safe_print(f"\n  \033[91m❌ Фоновая задача #{task_id}: пустой результат\033[0m")
                # Check if rate-limited — if so, log it for diagnostics
                _was_rate_limited = getattr(self, '_rate_limited', False)
                if _was_rate_limited:
                    log.warn("reflections",
                        f"Задача #{task_id}: пустой результат вызван rate limit (429)")
                if sm:
                    sm.record_usage(_used_skill_id, False)

        except Exception as e:
            _is_user_exc = task.get("source") == "user"
            # Exceptions are definite failures — fail() directly, no review queue
            self._task_stack.fail(task_id, str(e)[:300])
            self._stats["tasks_failed"] += 1
            _steps_md = self._format_steps_markdown(getattr(self, '_last_task_steps', None) or [])
            _exc_body = f"Описание: {task_desc[:300]}\nИсключение: {e}"
            if _steps_md:
                _exc_body += f"\n\n**Выполненные шаги:**\n{_steps_md}"
            self._push_feed("task_failed", f"❌ {task_title}",
                _exc_body,
                {"task_id": task_id, "reason": "exception", "error": str(e)[:300],
                 "steps": getattr(self, '_last_task_steps', None) or []},
                source="task_engine",
                context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                chain=self._task_chain())
            _safe_print(f"\n  \033[91m❌ Фоновая задача #{task_id}: {e}\033[0m")
            log.warn("reflections", f"Задача #{task_id} провалена: {e}")
            if sm:
                sm.record_usage(_used_skill_id, False)
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            # Resume parent tasks waiting for this subtask
            _task_source = task.get("source", "")
            _task_status = None
            _task_obj = self._task_stack.get_task(task_id) if self._task_stack else None
            if _task_obj:
                _task_status = _task_obj.get("status")
            if (_task_source == "auto_missing_tool"
                    and _task_status in ("done", "failed", "reviewing")):
                self._resume_waiting_parents(task_id, _task_status)
            self._task_feed_eid = None
            self._active = False
            self._current_mode = None
            # Clear current task ID on tools manager
            if hasattr(self, '_tools_manager') and self._tools_manager:
                self._tools_manager._current_bg_task_id = 0

    def _do_resource_graph_task(self):
        """Execute resource-graph maintenance tasks in a separate balancer stack."""
        task_stack = getattr(self, "_resource_graph_task_stack", None)
        if task_stack is None:
            return
        previous_stack = self._task_stack
        previous_override = getattr(self, "_task_mode_override", None)
        self._task_stack = task_stack
        self._task_mode_override = MODE_RESOURCE_GRAPH_TASK
        try:
            self._do_task()
        finally:
            self._task_stack = previous_stack
            self._task_mode_override = previous_override

    def _resume_waiting_parents(self, completed_subtask_id: int, subtask_status: str):
        """Resume parent tasks that were paused waiting for this subtask.

        When an auto_missing_tool subtask completes (or fails), find parent
        tasks that have waiting_for_subtask == completed_subtask_id and
        resume them with context about the subtask result.
        """
        if not self._task_stack:
            return
        resumed = 0
        for item in self._task_stack._items:
            if (item.get("status") == "paused"
                    and item.get("waiting_for_subtask") == completed_subtask_id):
                parent_id = item["id"]
                parent_title = item.get("title", "")[:60]

                # Build context about the subtask result
                subtask_obj = self._task_stack.get_task(completed_subtask_id)
                if subtask_status in ("done", "reviewing"):
                    subtask_result = (subtask_obj or {}).get("result", "") or ""
                    context = (
                        f"📋 ПОДЗАДАЧА #{completed_subtask_id} ВЫПОЛНЕНА\n"
                        f"Статус: {subtask_status}\n"
                        f"Результат: {subtask_result[:1000]}\n\n"
                        f"Продолжи выполнение основной задачи. "
                        f"Новые инструменты могут быть уже доступны."
                    )
                else:
                    subtask_error = (subtask_obj or {}).get("error", "") or ""
                    context = (
                        f"📋 ПОДЗАДАЧА #{completed_subtask_id} ПРОВАЛЕНА\n"
                        f"Ошибка: {subtask_error[:500]}\n\n"
                        f"Продолжи выполнение основной задачи другими "
                        f"доступными средствами."
                    )

                # Clear dependency link
                item.pop("waiting_for_subtask", None)

                self._task_stack.resume_with_context(parent_id, context)
                log.action("reflections",
                    f"▶ Задача #{parent_id} возобновлена "
                    f"(подзадача #{completed_subtask_id} → {subtask_status})")
                _safe_print(
                    f"  \033[36m▶ Задача #{parent_id} ({parent_title}) "
                    f"возобновлена после подзадачи #{completed_subtask_id}\033[0m")

                self._push_feed("task_resumed", f"▶ {parent_title}",
                    f"Задача #{parent_id} возобновлена после завершения "
                    f"подзадачи #{completed_subtask_id} ({subtask_status}).",
                    {"task_id": parent_id, "subtask_id": completed_subtask_id,
                     "subtask_status": subtask_status},
                    source="task_engine",
                    chain=self._task_chain(parent_id, parent_title))
                resumed += 1

        if resumed:
            self._task_stack._save()
            log.ok("reflections",
                   f"Resumed {resumed} parent task(s) after "
                   f"subtask #{completed_subtask_id}")

    def _finalize_task_without_review(self, task_id: int, status: str, result_or_error: str):
        """Завершить задачу напрямую без ревью (когда ревью не удалось создать)."""
        if not self._task_stack:
            return
        task = self._task_stack.get_task(task_id)
        if not task or task.get("status") != "reviewing":
            return
        if status in ("aborted", "failed"):
            # Реальный провал или прерывание
            self._task_stack.fail(task_id, f"Авто-отклонено (ревью пропущено): {result_or_error[:200]}")
            _safe_print(f"  \033[93m⚠ Задача #{task_id}: ревью пропущено → failed\033[0m")
            log.action("reflections", f"Задача #{task_id} → failed (ревью пропущено, статус={status})")
        else:
            # status='reviewing' означает задача ВЫПОЛНЕНА, но ревью не создано (переполнение)
            self._task_stack.complete(task_id, result_or_error[:500])
            _safe_print(f"  \033[93m⚠ Задача #{task_id}: ревью пропущено → auto-done\033[0m")
            log.action("reflections", f"Задача #{task_id} → done (ревью пропущено)")

    def _create_task_review(self, task_id: int, title: str, description: str,
                            status: str, result_or_error: str,
                            task_feed_eid: int | None = None):
        """Создать task_review для завершённой задачи."""
        if not self._review_manager or not self._task_stack:
            self._finalize_task_without_review(task_id, status, result_or_error)
            return
        task = self._task_stack.get_task(task_id)
        if not task:
            return
        source = task.get("source", "")
        if source == "user":
            return
        _task_review_pending = self._review_manager.pending_count(review_type="task_review")
        if _task_review_pending >= 3:
            log.data("reflections",
                "review_skip",
                f"Пропуск ревью задачи #{task_id}: уже {_task_review_pending} task_review pending → авто-решение")
            self._finalize_task_without_review(task_id, status, result_or_error)
            return
        try:
            task_review_desc = (
                f"Задача: {title}\n"
                f"Описание: {description}\n\n"
                f"Статус выполнения: {status}\n"
                f"Результат/ошибка:\n{result_or_error}"
            )
            self._review_manager.create_review(
                review_type="task_review",
                target_id=task_id,
                target_type="task",
                title=f"Ревью задачи #{task_id}: {title}",
                description=task_review_desc,
                extra_data={"task_status": status, "context_ref": f"task#{task_id}"},
            )
            # Подробное описание в feed-посте
            _feed_parts = [f"Статус: {status}"]
            if description:
                _feed_parts.append(f"Описание: {description[:300]}")
            if result_or_error:
                _label = "Ошибка" if status in ("failed", "aborted") else "Результат"
                _feed_parts.append(f"{_label}: {result_or_error[:500]}")
            _feed_body = "\n".join(_feed_parts)
            self._push_feed("review_created", f"Ревью задачи #{task_id}: {title}",
                _feed_body,
                {"review_type": "task_review", "target_id": task_id,
                 "target_type": "task", "task_status": status},
                source="review_engine",
                context_ref=f"feed#{task_feed_eid}" if task_feed_eid else "",
                chain=self._task_chain(task_id, title),
                contexts=[{"type": "task", "ref": str(task_id), "title": title}])
            self._push_activity("review_created",
                f"Ревью задачи #{task_id}",
                {"target_id": task_id, "task_status": status})
        except Exception as e:
            log.warn("reflections", f"Не удалось создать task_review: {e}")

    def _plan_task(self, task_desc: str) -> Optional[str]:
        """Фаза планирования: LLM анализирует варианты и выбирает лучший подход."""
        if not self._ollama_url or not self._ollama_model:
            return None
        if self._interrupted():
            return None

        _safe_print("  \033[94m🗺 Планирование...\033[0m")
        self._push_activity("task_plan", "Планирование задачи...")
        log.action("reflections", "Фаза планирования задачи")

        ctx = build_task_context(self, task_desc=task_desc)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt, kind="text")

        exec_result = execute_action(
            "task_plan", env=self, context=ctx, max_retries=0,
            log_prefix="reflections")

        if exec_result.cancelled:
            return None

        plan = exec_result.response.strip() if exec_result.response else None
        if plan:
            plan_lines = plan.split("\n")
            for line in plan_lines:
                ls = line.strip().upper()
                if ls.startswith("APPROACH:") or ls.startswith("РЕШЕНИЕ:") or ls.startswith("ОБОСНОВАНИЕ:"):
                    _safe_print(f"    \033[92m{line.strip()[:100]}\033[0m")
                elif (ls.startswith("QUESTION:") or ls.startswith("ВОПРОС:")
                      or ls.startswith("GOAL:") or ls.startswith("ЦЕЛЬ:")):
                    _safe_print(f"    \033[93m{line.strip()[:100]}\033[0m")
                elif ls.startswith("INTERNET:") or ls.startswith("ИНТЕРНЕТ:"):
                    _safe_print(f"    \033[94m{line.strip()[:100]}\033[0m")
            in_steps = False
            step_count = 0
            for line in plan_lines:
                ls = line.strip().upper()
                if ls.startswith("STEPS:") or ls.startswith("ШАГИ:"):
                    in_steps = True
                    continue
                if in_steps and line.strip():
                    if ls.startswith(("TEMPLATE:", "ШАБЛОН:", "OPTIONS:", "ВАРИАНТЫ:",
                                      "INTERNET:", "ИНТЕРНЕТ:", "APPROACH:", "РЕШЕНИЕ:",
                                      "RATIONALE:", "ОБОСНОВАНИЕ:")):
                        break
                    step_count += 1
                    if step_count <= 7:
                        _safe_print(f"    \033[36m{line.strip()[:100]}\033[0m")
            _safe_print()
            log.ok("reflections", f"План готов: {len(plan)} символов")
            self._stats["plans_generated"] = self._stats.get("plans_generated", 0) + 1

        return plan

    def _review_plan(self, task_id: int, task_desc: str, plan: str) -> bool:
        """Ревью плана: LLM проверяет качество плана перед выполнением."""
        if not self._ollama_url or not self._ollama_model:
            return True
        if self._interrupted():
            return False

        task_obj = self._task_stack.get_task(task_id)
        current_retries = task_obj.get("retry_count", 0) if task_obj else 0
        if current_retries >= 2:
            _safe_print(f"  \033[93m🔎 Авто-одобрение плана (попытка {current_retries + 1})\033[0m")
            log.action("reflections", f"Ревью плана #{task_id}: авто-одобрен (retry={current_retries})")
            self._push_feed("plan_review", f"Ревью плана #{task_id}: одобрен",
                "Авто-одобрение после нескольких попыток планирования",
                {"task_id": task_id, "approved": True},
                source="task_engine",
                context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                chain=self._task_chain())
            return True

        _safe_print("  \033[36m🔎 Ревью плана...\033[0m")
        self._push_activity("plan_review", f"Ревью плана задачи #{task_id}")
        log.action("reflections", f"Ревью плана задачи #{task_id}")

        ctx = build_task_review_context(self, task_desc=task_desc, plan=plan)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt, kind="text")

        exec_result = execute_action(
            None, env=self, context=ctx, max_retries=0,
            log_prefix="reflections")

        if exec_result.cancelled:
            return False

        result = exec_result.response

        decision = "одобрен"
        reason = ""
        for line in result.split("\n"):
            ls = line.strip()
            upper = ls.upper()
            if upper.startswith("РЕШЕНИЕ:"):
                val = ls.split(":", 1)[1].strip().lower()
                if "отклон" in val or "reject" in val:
                    decision = "отклонён"
                else:
                    decision = "одобрен"
            elif upper.startswith("ПРИЧИНА:"):
                reason = ls.split(":", 1)[1].strip()

        approved = decision == "одобрен"
        icon = "✅" if approved else "❌"
        color = "\033[92m" if approved else "\033[91m"
        _safe_print(f"  {color}{icon} План: {decision} | {reason[:80]}\033[0m")
        log.action("reflections", f"Ревью плана #{task_id}: {decision} — {reason[:60]}")

        self._push_feed("plan_review", f"Ревью плана #{task_id}: {decision}",
            f"{icon} {reason[:300]}" if reason else decision,
            {"task_id": task_id, "approved": approved},
            source="task_engine",
            context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else f"task#{task_id}",
            chain=self._task_chain())
        self._stats["plans_reviewed"] = self._stats.get("plans_reviewed", 0) + 1

        return approved

    def _parse_plan_type(self, plan_text: Optional[str]):
        """Определить тип решения из вывода планировщика.

        LEGACY FALLBACK — используется только если SkillManager недоступен.
        Основной путь: SkillManager.parse_plan_to_skill() (возвращает 3-tuple).

        Returns:
            tuple: ("execute", plan_text) | ("needs_context", question) | ("needs_discovery", goal)
                   NB: 2-tuple, в отличие от SkillManager.parse_plan_to_skill() который возвращает 3-tuple.
        """
        if not plan_text:
            return "execute", plan_text

        for line in plan_text.split("\n"):
            ls = line.strip()
            upper = ls.upper()
            if not (upper.startswith("APPROACH:") or upper.startswith("РЕШЕНИЕ:")):
                continue
            val = ls.split(":", 1)[1].strip().lower()

            if any(k in val for k in ("need context", "need input", "need information",
                                       "need data", "need details",
                                       "нужен контекст", "нужен ввод", "нужна информация",
                                       "нужны данные", "нужны подробности")):
                question = ""
                for ql in plan_text.split("\n"):
                    qu = ql.strip().upper()
                    if qu.startswith("QUESTION:") or qu.startswith("ВОПРОС:"):
                        question = ql.split(":", 1)[1].strip()
                        break
                return "needs_context", question or "Please clarify the task details"

            if any(k in val for k in ("need recon", "need analysis", "need research",
                                       "need review", "need exploration",
                                       "нужна разведка", "нужен анализ", "нужно исследов",
                                       "нужно изучить", "нужен обзор")):
                goal = ""
                for gl in plan_text.split("\n"):
                    gu = gl.strip().upper()
                    if gu.startswith("GOAL:") or gu.startswith("ЦЕЛЬ:"):
                        goal = gl.split(":", 1)[1].strip()
                        break
                return "needs_discovery", goal or val

            break

        return "execute", plan_text

    def _pause_task_for_user(self, task_id: int, task_title: str, question: str):
        """Приостановить задачу и создать запрос пользователю."""
        self._task_stack.pause(task_id, question[:200])

        if self._review_manager:
            self._review_manager.create_user_request(
                source_type="task",
                source_id=task_id,
                question=question,
                context=f"Задача #{task_id}: {task_title[:100]}"
            )
            self._push_activity("user_request_created",
                f"❓ Запрос #{task_id}: {question[:60]}",
                {"task_id": task_id, "question": question[:200]})

        self._push_activity("task_paused",
            f"⏸ Задача #{task_id}: ожидание ответа",
            {"task_id": task_id, "question": question[:200]})
        self._push_feed("task_paused", task_title,
            f"⏸ Нужен ответ пользователя: {question[:300]}",
            {"task_id": task_id, "question": question[:200]},
            source="task_engine",
            context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else f"task#{task_id}",
            chain=self._task_chain())

        _safe_print(f"  \033[93m⏸ Задача #{task_id}: ожидание контекста от пользователя\033[0m")
        _safe_print(f"  \033[93m   Вопрос: {question[:100]}\033[0m")
        log.action("reflections", f"Задача #{task_id} → paused (нужен ввод)", question[:60])

    def _discover_task_context(self, task_desc: str, goal: str,
                               discovery_plan: Optional[str] = None) -> Optional[str]:
        """Мини-агент разведки: изучает файлы/код перед основным планированием."""
        _safe_print(f"  \033[94m🔍 Разведка: {goal[:80]}...\033[0m")
        self._push_activity("task_discovery", f"Разведка: {goal[:60]}")
        log.action("reflections", "Фаза разведки задачи", goal[:60])

        discovery_desc = (
            f"ЗАДАЧА-РАЗВЕДКА (ТОЛЬКО ЧТЕНИЕ — НЕ модифицируй файлы!):\n\n"
            f"Исходная задача: {task_desc}\n\n"
            f"Цель разведки: {goal}\n\n"
            f"Изучи структуру проекта, найди релевантные файлы и код.\n"
            f"Используй ТОЛЬКО инструменты чтения: tree, read_file, grep, list_dir, find, "
            f"extract_functions, file_info, count_lines.\n\n"
            f"Верни КРАТКИЙ СТРУКТУРИРОВАННЫЙ ОТЧЁТ:\n"
            f"- Найденные файлы и их роли\n"
            f"- Ключевые функции/классы\n"
            f"- Структура и зависимости\n"
            f"- Что важно для исходной задачи"
        )
        if not discovery_plan:
            discovery_plan = (
                "РЕШЕНИЕ: Разведка контекста\n\n"
                "ШАГИ:\n"
                "1. Изучить дерево проекта → tree(path=.)\n"
                "2. Найти релевантные файлы → grep/find по ключевым словам\n"
                "3. Прочитать ключевые файлы → read_file\n"
                "4. Извлечь структуру → extract_functions\n"
                "5. Составить отчёт о найденном"
            )

        result = self._execute_task_agent(discovery_desc, plan=discovery_plan, max_steps=8)

        if result:
            _safe_print(f"  \033[92m✅ Разведка завершена ({len(result)} символов)\033[0m")
            log.ok("reflections", f"Разведка: {len(result)} chars")
            self._push_feed("task_discovery_done", f"Разведка: {goal}",
                f"Найдено {len(result)} символов контекста",
                {"goal": goal},
                source="task_engine",
                chain=self._task_chain())
        else:
            _safe_print("  \033[91m❌ Разведка: пустой результат\033[0m")
            log.warn("reflections", "Разведка: пустой результат")

        return result

    def _try_learn_skill(self, task_desc: str, plan: Optional[str],
                         result: str, used_skill_id: Optional[int]):
        """Попытаться создать новый скилл из успешно выполненной задачи."""
        sm = getattr(self, '_skill_manager', None)
        if not sm:
            return

        sm.record_usage(used_skill_id, True)

        try:
            def _llm_call(prompt, system):
                ctx = ActionContext(system_prompt=system or "", user_prompt=prompt)
                ea_result = execute_action(None, env=self, context=ctx, log_prefix="skill_learn")
                return ea_result.response if ea_result.ok else None

            new_skill = sm.learn_from_task(task_desc, plan or "", result or "", _llm_call)
            if new_skill:
                _safe_print(f"  \033[95m🧠 Новый скилл: {new_skill['title']} "
                            f"[{new_skill['skill_type']}]\033[0m")
                self._push_feed("skill_learned", new_skill["title"],
                    f"Создан новый скилл: {new_skill['title']} "
                    f"(тип: {new_skill['skill_type']}, "
                    f"keywords: {', '.join(new_skill.get('keywords', [])[:5])})",
                    {"skill_type": new_skill["skill_type"]},
                    source="task_engine",
                    context_ref=f"feed#{self._task_feed_eid}" if getattr(self, '_task_feed_eid', None) else "",
                    chain=self._task_chain(),
                    contexts=[{"type": "skill", "ref": str(new_skill["id"]), "title": new_skill["title"]}])
        except Exception as e:
            log.warn("skills", f"Ошибка при обучении скилла: {e}")
