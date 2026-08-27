"""
review.py — режим ревью: проверка размышлений и задач через LLM.
"""

from pathlib import Path
from typing import Dict

from logger import log, _safe_print
from ..constants import MODE_REVIEW, CHAIN_BALANCER
from .base import _make_title
from action_context import build_review_context
from action_executor import execute_action
from action import Action


class ReviewMixin:
    """Mixin: режим ревью размышлений и задач."""

    def _do_review(self):
        """Взять ревью из очереди и обработать через LLM."""
        if self._review_manager is None:
            return
        if self._interrupted():
            return

        review = self._review_manager.pop_pending_review()
        if review is None:
            # Нет ревью в очереди — попробовать создать для неотревьюшенных
            created = self._catch_up_unreviewed_reflections(limit=3)
            if created:
                log.action("reflections",
                    f"Создано {created} догоняющих ревью")
                review = self._review_manager.pop_pending_review()
            if review is None:
                # Реально нечего ревьюшить — тогда размышление
                self._do_reflect()
                return

        self._active = True
        self._current_mode = MODE_REVIEW
        review_id = review["id"]
        review_data = review.get("data", {})
        review_type = review_data.get("review_type", "?")
        target_type = review_data.get("target_type", "?")
        target_id = review_data.get("target_id")

        self._push_activity("review_start",
            f"Ревью #{review_id}: {review_type} → {target_type}#{target_id}")

        review_title_short = review.get("title", "") or f"Review #{review_id}"
        _review_ctx = review_data.get("context_ref", "")
        if not _review_ctx and target_type and target_id:
            _review_ctx = f"{target_type}#{target_id}"
        # Chain = parent entity being reviewed
        if target_type and target_id and target_type != "?":
            _review_parent_chain = {"type": target_type, "id": target_id, "title": review_title_short[:80]}
        else:
            _review_parent_chain = CHAIN_BALANCER

        # Parent action chain from reflect→review linkage
        _parent_action_id = review_data.get("parent_action_id")
        _parent_action_chain = review_data.get("parent_action_chain")

        # Phase 3: sticky-поле _last_llm_context удалено. Промпт ревью
        # живёт в entity llm_actions через ActionRunner.

        # Create Action + live feed entry
        self._review_action = Action.create(
            "review", env=self,
            goal=f"Ревью #{review_id}: {review_type} → {target_type}#{target_id}",
            parent_id=_parent_action_id,
            parent_chain=_parent_action_chain,
            feed_title=f"🔍 {review_title_short}",
            feed_body="Анализирую...",
            feed_data={"review_id": review_id, "review_type": review_type,
                       "target_type": target_type, "target_id": target_id, "status": "in_progress"},
            feed_source="review_engine",
            feed_chain=_parent_action_chain or _review_parent_chain,
            feed_contexts=[{"type": target_type or "review", "ref": str(target_id or review_id),
                           "title": review_title_short}])
        self._review_feed_eid = self._review_action.feed_entry_id
        # Store for context chain in spawned entities
        self._review_origin_feed_eid = self._review_feed_eid

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print(f"  \033[95m🔍 Ревью #{review_id}\033[0m [{review_type}]")
        log.action("reflections", f"Ревью #{review_id} [{review_type}]")

        try:
            if review_type == "reflection_review":
                self._review_reflection(review)
            elif review_type == "task_review":
                self._review_task(review)
            else:
                log.warn("reflections", f"Неизвестный тип ревью: {review_type}")
                self._review_manager.complete_review(
                    review_id, "rejected", "Неизвестный тип ревью",
                    action_taken="skipped")
                _action = getattr(self, '_review_action', None)
                if _action:
                    _action.complete(self,
                        feed_type="review_done",
                        feed_title=f"🔍 Ревью #{review_id}: пропущено",
                        feed_body="⚠ Неизвестный тип ревью",
                        feed_data={"review_id": review_id, "result": "skipped", "status": "completed"})
        except Exception as e:
            log.warn("reflections", f"Ошибка ревью #{review_id}: {e}")
            try:
                self._review_manager.complete_review(
                    review_id, "rejected", f"Ошибка: {e}",
                    action_taken="error")
            except Exception:
                pass
            _action = getattr(self, '_review_action', None)
            if _action:
                try:
                    _action.fail(self, str(e),
                        feed_title=f"🔍 Ревью #{review_id}: ошибка",
                        feed_data={"review_id": review_id, "result": "error", "status": "completed"})
                except Exception:
                    pass
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._review_feed_eid = None
            self._review_origin_feed_eid = None
            self._review_action = None
            self._active = False
            self._current_mode = None

    def _review_reflection(self, review: Dict):
        """Ревью размышления: анализ через LLM, решение approve/reject/ask_user."""
        review_id = review["id"]
        review_data = review.get("data", {})
        target_id = review_data.get("target_id")
        title = review.get("title", "")
        description = review.get("description", "")
        proposed_task = review_data.get("proposed_task", "")
        quality = review_data.get("quality", "normal")
        category = review_data.get("category", "?")
        review_type = review_data.get("review_type", "reflection_review")
        _user_response = review_data.get("user_response", "")

        ctx = build_review_context(self, review_type="reflection", review=review)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt)
        _action = getattr(self, '_review_action', None)
        if _action:
            # Phase 3: данные промпта живут в entity llm_actions, не в фид-карточке.
            pass

        # ── Программный контроль качества (до вызова LLM) ──
        auto_reject_reason = None

        # 1. Слишком короткое размышление
        desc_clean = description.strip()
        if len(desc_clean) < 50:
            auto_reject_reason = f"Слишком короткое размышление ({len(desc_clean)} символов)"

        # 2. Continuation-рефлексия с глубиной >= 2 — сразу отклоняем без LLM
        if not auto_reject_reason and target_id:
            _cont_depth = self._get_continuation_depth(target_id)
            if _cont_depth >= 2:
                auto_reject_reason = f"Continuation глубиной {_cont_depth} — цепочка слишком глубокая"

        # 3. Предложенная задача — дубликат существующей
        if not auto_reject_reason and proposed_task:
            if self._is_duplicate_task(proposed_task):
                auto_reject_reason = f"Предложенная задача — дубликат существующей: {proposed_task[:60]}"

        # 4. Размышление слишком похоже на недавно одобренные
        if not auto_reject_reason and self._is_similar_to_recent_reflections(desc_clean, title, exclude_id=target_id):
            auto_reject_reason = "Тематический дубликат недавнего размышления"

        if auto_reject_reason:
            _safe_print(f"  \033[91m✕ Авто-отклонение: {auto_reject_reason[:80]}\033[0m")
            log.action("reflections", f"Ревью #{review_id}: авто-отклонение — {auto_reject_reason}")
            self._review_manager.complete_review(
                review_id, "rejected", auto_reject_reason,
                action_taken="auto_rejected")
            _action = getattr(self, '_review_action', None)
            if _action:
                _action.complete(self,
                    feed_type="review_done",
                    feed_title=f"🔍 Ревью #{review_id}: авто-отклонение",
                    feed_body=f"✖ {auto_reject_reason}",
                    feed_data={"review_id": review_id, "review_type": review_type,
                              "result": "rejected", "status": "completed",
                              "auto_rejected": True})
            if target_id:
                self._entity_manager.update_entry(
                    self.ENTITY_TYPE_ID, target_id,
                    data={"review_status": "rejected"})
            return

        _safe_print("  \033[36m", end="")
        _action = getattr(self, '_review_action', None)
        exec_result = execute_action(
            _action or "review", env=self, context=ctx, max_retries=0,
            validator_kwargs={"review_type": "reflection"},
            log_prefix="reflections")
        _safe_print("\033[0m")

        if exec_result.cancelled:
            # Interrupt path: requeue review back to pending so the
            # work isn't lost. ReviewQueue caps consecutive interrupts
            # to avoid infinite loops on a review that always crashes.
            interrupt_result = self._review_manager.interrupt_review(
                review_id, reason="execution cancelled"
            )
            requeued = bool(interrupt_result.get("requeued"))
            count = int(interrupt_result.get("interrupt_count", 0) or 0)
            if _action:
                _action.cancel(self,
                    feed_title=(
                        f"🔍 Ревью #{review_id}: прервано"
                        + (" → возвращено в очередь" if requeued
                           else " → лимит retry, отклонено")
                    ),
                    feed_data={
                        "review_id": review_id,
                        "status": "interrupted",
                        "requeued": requeued,
                        "interrupt_count": count,
                    })
            return

        # ── Валидация ответа ревью (через execute_action) ──
        if exec_result.ok and exec_result.data:
            decision = exec_result.data["decision"]
            reason = exec_result.data.get("reason", "")
            task_text = exec_result.data.get("task", "") or ""
            memory_text = exec_result.data.get("memory", "") or ""
            continuation_text = exec_result.data.get("continuation", "") or ""
            question = exec_result.data.get("question", "") or ""
        else:
            # Fallback: ручной парсинг (backward compat для слабых ответов)
            log.action("reflections",
                f"review: валидация не пройдена, fallback-парсинг: {(exec_result.error or '')[:80]}")
            decision = "rejected"
            reason = ""
            task_text = ""
            memory_text = ""
            continuation_text = ""
            question = ""

            for line in exec_result.response.split("\n"):
                ls = line.strip()
                upper = ls.upper()
                if upper.startswith("DECISION:") or upper.startswith("РЕШЕНИЕ:"):
                    val = ls.split(":", 1)[1].strip().lower()
                    if "одобр" in val or "approv" in val:
                        decision = "approved"
                    elif "спрос" in val or "ask" in val:
                        decision = "ask"
                    else:
                        decision = "rejected"
                elif upper.startswith("REASON:") or upper.startswith("ПРИЧИНА:"):
                    reason = ls.split(":", 1)[1].strip()
                elif upper.startswith("TASK:") or upper.startswith("ЗАДАЧА:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        task_text = val
                elif upper.startswith("MEMORY:") or upper.startswith("ПАМЯТЬ:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        memory_text = val
                elif upper.startswith("CONTINUATION:") or upper.startswith("ПРОДОЛЖЕНИЕ:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        continuation_text = val
                elif upper.startswith("QUESTION:") or upper.startswith("ВОПРОС:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        question = val

        _safe_print(f"  \033[93m🔍 Decision: {decision} | {reason[:60]}\033[0m")

        if decision == "ask" and question:
            self._review_manager.pause_review(review_id, question)
            _safe_print(f"  \033[94m❓ Question for user: {question[:60]}\033[0m")
            if _action:
                _action.complete(self,
                    feed_type="review_created",
                    feed_title=f"🔍 Review #{review_id}: question for user",
                    feed_body=f"❓ {question}",
                    feed_data={"review_id": review_id, "review_type": review_type,
                              "result": "needs_user_input", "status": "paused"})
            if target_id:
                self._entity_manager.update_entry(
                    self.ENTITY_TYPE_ID, target_id,
                    data={"review_status": "paused"})
            return

        if decision == "approved":
            spawned_task_id = ""
            spawned_insight_ref = ""
            spawned_reflection_id = ""
            actions = []
            # ── Действие 1: Создать задачу ──
            if task_text and self._task_stack:
                # Лимит на pending задачи из рефлексий (анти-мета-цикл)
                _pending_tasks = self._task_stack.list_tasks(status="pending")
                _pending_reflection_tasks = [t for t in _pending_tasks if t.get("source") == "reflection"]
                _MAX_PENDING_REFLECTION_TASKS = 5
                if len(_pending_reflection_tasks) >= _MAX_PENDING_REFLECTION_TASKS:
                    log.warn("reflections",
                        f"Пропуск задачи: уже {len(_pending_reflection_tasks)} pending задач из рефлексий "
                        f"(лимит {_MAX_PENDING_REFLECTION_TASKS})")
                    _safe_print(f"  \033[93m⚠ Пропуск задачи: {len(_pending_reflection_tasks)} "
                                f"pending из рефлексий (лимит {_MAX_PENDING_REFLECTION_TASKS})\033[0m")
                elif not self._is_duplicate_task(task_text):
                    task_priority = "low" if quality != "important" else "normal"
                    # ── Complexity scoring ──
                    scoring = self._adjust_task_for_complexity(
                        task_text, task_text, priority=task_priority, source="reflection")
                    # Auto-enqueue high-complexity tasks directly to external LLM queue
                    if scoring.get("auto_enqueue"):
                        self._auto_enqueue_task_to_copilot(
                            _make_title(task_text, f"Задача из ревью #{review_id}"),
                            task_text,
                            priority=scoring["priority"],
                            source="reflection",
                            context_ref=f"reflection#{target_id}" if target_id else "",
                            complexity=scoring["complexity"])
                        actions.append("task_auto_enqueued")
                        self._stats["tasks_spawned"] += 1
                    else:
                        task_priority = scoring["priority"]
                        task_title = _make_title(task_text, f"Задача из ревью #{review_id}")
                        task = self._task_stack.add(
                            title=task_title,
                            description=task_text,
                            source="reflection",
                            priority=task_priority,
                            context_ref=f"reflection#{target_id}" if target_id else "",
                            complexity=scoring["complexity"],
                            copilot_recommended=scoring["copilot_recommended"],
                        )
                        spawned_task_id = str(task.get("id", ""))
                        actions.append("task_created")
                        self._stats["tasks_spawned"] += 1
                    _safe_print(f"  \033[92m✅ Задача создана #{spawned_task_id}: {task_title[:60]}\033[0m")
                    # Feed: новая задача из ревью (chain от review Action)
                    _spawn_chain = _action.as_chain() if _action else (
                        {"type": "feed", "id": self._review_origin_feed_eid, "title": title or f"Review #{review_id}"}
                        if getattr(self, '_review_origin_feed_eid', None) else None)
                    self._push_feed("task_created", task_title,
                        f"Из ревью #{review_id} (размышление #{target_id})",
                        {"task_id": spawned_task_id, "source": "reflection",
                         "review_id": review_id, "priority": task_priority},
                        source="review_engine",
                        context_ref=(f"feed#{self._review_origin_feed_eid}"
                                     if getattr(self, '_review_origin_feed_eid', None) else ""),
                        chain=_spawn_chain,
                        contexts=[{"type": "reflection", "ref": str(target_id), "title": f"Размышление #{target_id}"},
                                  {"type": "review", "ref": str(review_id), "title": f"Ревью #{review_id}"}])
                    self._push_activity("task_created",
                        f"Задача #{spawned_task_id}: {task_text[:60]}",
                        {"task_id": spawned_task_id})
                else:
                    _safe_print("  \033[93m⚠ Задача-дубликат, пропущена\033[0m")
                    reason += " (задача-дубликат, не создана)"

            # ── Действие 2: Сохранить в память (инсайт) ──
            if memory_text and self._tools_manager:
                try:
                    insight_ctx = f"reflection#{target_id}" if target_id else ""
                    self._tools_manager.introspection.add_insight(
                        text=memory_text,
                        category=category,
                        importance=quality,
                        context_ref=insight_ctx,
                    )
                    spawned_insight_ref = insight_ctx
                    actions.append("insight_created")
                    _safe_print(f"  \033[92m🧠 Инсайт сохранён: {memory_text[:60]}\033[0m")
                    log.ok("reflections", f"Инсайт из ревью #{review_id}: {memory_text[:60]}")
                    # Feed: инсайт сохранён (chain от review Action)
                    _insight_chain = _action.as_chain() if _action else (
                        {"type": "feed", "id": self._review_origin_feed_eid, "title": title or f"Review #{review_id}"}
                        if getattr(self, '_review_origin_feed_eid', None) else None)
                    self._push_feed("insight_saved", _make_title(memory_text, "Инсайт"),
                        f"Из ревью #{review_id}, категория: {category}",
                        {"category": category, "importance": quality,
                         "review_id": review_id, "context_ref": insight_ctx},
                        source="review_engine",
                        context_ref=(f"feed#{self._review_origin_feed_eid}"
                                     if getattr(self, '_review_origin_feed_eid', None) else ""),
                        chain=_insight_chain,
                        contexts=(
                            [{"type": "reflection", "ref": str(target_id), "title": f"Размышление #{target_id}"}]
                            if target_id else None))
                    self._push_activity("insight_saved",
                        f"Инсайт: {memory_text[:60]}",
                        {"category": category})
                except Exception as e:
                    log.warn("reflections", f"Ошибка сохранения инсайта: {e}")

            # ── Действие 3: Создать следующее размышление ──
            # Ограничение глубины цепочки продолжений (макс. 2 уровня)
            _MAX_CONTINUATION_DEPTH = 2
            _cont_depth = self._get_continuation_depth(target_id) if target_id else 0
            if continuation_text and _cont_depth >= _MAX_CONTINUATION_DEPTH:
                _safe_print(
                    f"  \033[93m⚠ Продолжение пропущено: глубина цепочки"
                    f" {_cont_depth} >= {_MAX_CONTINUATION_DEPTH}\033[0m")
                log.action("reflections",
                    f"Пропуск продолжения из ревью #{review_id}: "
                    f"глубина цепочки {_cont_depth} >= {_MAX_CONTINUATION_DEPTH}")
                continuation_text = ""  # Сбросить — не создавать

            # Пропуск: если это уже ревью continuation — не плодить ещё одно
            if continuation_text and review_data.get("continuation_of"):
                _safe_print("  \033[93m⚠ Продолжение пропущено: это уже ревью continuation-рефлексии\033[0m")
                log.action("reflections",
                    f"Пропуск продолжения из ревью #{review_id}: "
                    f"ревью уже является continuation (continuation_of={review_data.get('continuation_of')})")
                continuation_text = ""

            if continuation_text and self._entity_manager:
                try:
                    cont_data = {
                        "category": category,
                        "quality": "normal",
                        "topic": continuation_text,
                        "review_status": "approved",  # НЕ pending_review — чтобы не попадать в цикл ревью
                        "context_ref": f"reflection#{target_id}" if target_id else "",
                        "continuation_of": target_id,
                    }
                    cont_title = _make_title(continuation_text, f"Продолжение размышления #{target_id}")
                    if not cont_title or len(cont_title) < 5:
                        cont_title = f"Продолжение размышления #{target_id}"
                    cont_result = self._entity_manager.add_entry(
                        self.ENTITY_TYPE_ID,
                        title=f"→ {cont_title}",
                        description=f"Продолжение размышления #{target_id}: {continuation_text}",
                        data=cont_data,
                    )
                    if cont_result.get("success"):
                        cont_entry_id = cont_result.get("entry", {}).get("id")
                        spawned_reflection_id = str(cont_entry_id)
                        actions.append("reflection_created")
                        _safe_print(f"  \033[92m💭 Следующее размышление #{cont_entry_id}: {cont_title[:60]}\033[0m")
                        log.ok("reflections", f"Продолжение #{cont_entry_id} из ревью #{review_id}")
                        # Feed: продолжение размышления
                        self._push_feed("reflection", f"→ {cont_title}",
                            f"Продолжение размышления #{target_id} из ревью #{review_id}",
                            {"category": category, "quality": "normal",
                             "entry_id": cont_entry_id, "continuation_of": target_id,
                             "status": "approved"},
                            source="reflection_engine",
                            context_ref=(f"feed#{self._review_origin_feed_eid}"
                                         if getattr(self, '_review_origin_feed_eid', None) else ""),
                            chain={"type": "reflection", "id": target_id, "title": f"Размышление #{target_id}"},
                            contexts=[{"type": "review", "ref": str(review_id), "title": f"Ревью #{review_id}"}])

                        # НЕ создаём ревью для continuation-рефлексий:
                        # это главная причина бесконечного цикла reflect→review→continuation.
                        # Continuation сохраняется как approved, без нового ревью.
                        log.data("reflections",
                            "continuation_saved",
                            f"Continuation #{cont_entry_id} сохранён без ревью (anti-loop)")
                except Exception as e:
                    log.warn("reflections", f"Ошибка создания продолжения: {e}")

            action = "+".join(actions) if actions else "approved"

            self._review_manager.complete_review(
                review_id, "approved", reason,
                action_taken=action, spawned_task_id=spawned_task_id)

            # Update feed via Action or fallback
            verdict_body = f"✅ Одобрено: {reason}"
            if spawned_task_id:
                verdict_body += f"\n📋 Задача #{spawned_task_id}: {task_text}"
            if spawned_insight_ref:
                verdict_body += f"\n🧠 Инсайт: {memory_text}"
            if spawned_reflection_id:
                verdict_body += f"\n💭 Продолжение #{spawned_reflection_id}: {continuation_text}"
            _feed_data = {"review_id": review_id, "review_type": review_type,
                         "result": "approved", "action": action,
                         "status": "completed"}
            if _action:
                _action.complete(self,
                    feed_type="review_done",
                    feed_title=f"🔍 Ревью #{review_id}: одобрено",
                    feed_body=verdict_body,
                    feed_data=_feed_data)
            elif getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_done",
                    title=f"🔍 Ревью #{review_id}: одобрено",
                    body=verdict_body,
                    data=_feed_data)

            if target_id:
                new_status = "task_created" if spawned_task_id else "approved"
                upd = {"review_status": new_status}
                if spawned_task_id:
                    upd["spawned_task"] = spawned_task_id
                if spawned_reflection_id:
                    upd["spawned_reflection"] = spawned_reflection_id
                self._entity_manager.update_entry(
                    self.ENTITY_TYPE_ID, target_id, data=upd)
        else:
            self._review_manager.complete_review(
                review_id, "rejected", reason,
                action_taken="rejected")
            _reject_data = {"review_id": review_id, "review_type": review_type,
                           "result": "rejected", "status": "completed"}
            if _action:
                _action.complete(self,
                    feed_type="review_done",
                    feed_title=f"🔍 Ревью #{review_id}: отклонено",
                    feed_body=f"✖ Отклонено: {reason}",
                    feed_data=_reject_data)
            elif getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_done",
                    title=f"🔍 Ревью #{review_id}: отклонено",
                    body=f"✖ Отклонено: {reason}",
                    data=_reject_data)
            if target_id:
                self._entity_manager.update_entry(
                    self.ENTITY_TYPE_ID, target_id,
                    data={"review_status": "rejected"})
            _safe_print(f"  \033[91m✕ Отклонено: {reason[:60]}\033[0m")

            # Feedback loop: снижаем вес reflect при накоплении отклонений
            self._apply_review_feedback("rejected")

        # Feedback loop: при одобрении — мягко поддерживаем вес reflect
        if decision == "approved":
            self._apply_review_feedback("approved")

    def _review_task(self, review: Dict):
        """Ревью завершённой задачи: анализ результата через LLM."""
        review_id = review["id"]
        review_data = review.get("data", {})
        target_id = review_data.get("target_id")
        title = review.get("title", "")
        _description = review.get("description", "")
        _user_response = review_data.get("user_response", "")

        task = self._task_stack.get_task(target_id) if self._task_stack and target_id else None
        task_status = task.get("status", "?") if task else "?"
        task_result = task.get("result", "") if task else ""
        task_error = task.get("error", "") if task else ""

        # ── Авто-проверка: если создан реальный плагин — подсказать ревьюеру ──
        _plugin_quality_hint = ""
        _plugin_descriptor_problems = ""
        if task_result and self._tools_manager and hasattr(self._tools_manager, 'plugin_loader'):
            import re as _re_local
            _mentioned_plugins = _re_local.findall(r'plugin[:\s]+[`]*([a-z_][a-z0-9_]*)', task_result.lower())
            for _pname in set(_mentioned_plugins):
                _pinfo = self._tools_manager.plugin_loader.get_plugin_info(_pname)
                if _pinfo:
                    try:
                        _psrc = Path(_pinfo["path"]).read_text(encoding='utf-8')
                        _real = [line for line in _psrc.split('\n')
                                 if line.strip() and not line.strip().startswith('#')
                                 and not line.strip().startswith('\"\"\"')
                                 and line.strip() not in ('pass', '...', '')]
                        if len(_real) > 10:
                            try:
                                compile(_psrc, f'{_pname}.py', 'exec')
                                _plugin_quality_hint = (
                                    f"\n📊 ФАКТ: плагин `{_pname}` существует, содержит "
                                    f"{len(_real)} строк реального кода, синтаксис корректный. "
                                    f"Если код осмыслен — ОДОБРЯЙ.\n"
                                )
                            except SyntaxError:
                                pass
                    except Exception:
                        pass

                    # ── Проверка дескрипторов плагина ──
                    if hasattr(self._tools_manager, '_validate_descriptors'):
                        _dw = self._tools_manager._validate_descriptors(_pinfo, _pname)
                        if _dw:
                            _plugin_descriptor_problems = (
                                f"\n⚠️ ДЕСКРИПТОРЫ ПЛАГИНА `{_pname}` ТРЕБУЮТ ДОРАБОТКИ:\n"
                                + "\n".join(f"  • {w}" for w in _dw)
                                + "\n\nБез качественных дескрипторов плагин НЕ будет найден через "
                                  "RAG-поиск и AI не поймёт когда его вызывать. "
                                  "DECISION: rework — пусть автор заполнит TOOL_TAGS, "
                                  "TOOL_DESCRIPTION, TOOL_INSTRUCTIONS.\n"
                            )

        # ── Авто-одобрение: если плагин реально создан, компилируется и содержит код ──
        # НО: если дескрипторы плохие — НЕ авто-одобрять, отправить на ревью
        if _plugin_quality_hint and not _plugin_descriptor_problems and not task_error and task_status == "reviewing":
            log.ok("reflections",
                f"Ревью #{review_id}: авто-одобрение — плагин верифицирован")
            _safe_print("  \033[92m✅ Авто-одобрение: плагин верифицирован\033[0m")
            if task and task.get("status") == "reviewing":
                self._task_stack.complete(target_id, task_result or "Плагин создан и верифицирован")
            self._review_manager.complete_review(
                review_id, "approved",
                f"Авто-одобрено: {_plugin_quality_hint.strip()}",
                action_taken="auto_approved_plugin")
            _action = getattr(self, '_review_action', None)
            if _action:
                _action.complete(self,
                    feed_type="review_done",
                    feed_title=f"🔍 Ревью задачи #{review_id}: авто-одобрено",
                    feed_body=f"✅ {_plugin_quality_hint.strip()}",
                    feed_data={"review_id": review_id, "review_type": "task_review",
                              "result": "approved", "status": "completed",
                              "auto_approved": True})
            elif getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_done",
                    title=f"🔍 Ревью задачи #{review_id}: авто-одобрено",
                    body=f"✅ {_plugin_quality_hint.strip()}",
                    data={"review_id": review_id, "review_type": "task_review",
                          "result": "approved", "status": "completed",
                          "auto_approved": True})
            return

        ctx = build_review_context(self, review_type="task", review=review,
                                   plugin_quality_hint=_plugin_quality_hint + _plugin_descriptor_problems)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt)
        # Phase 3: llm_context теперь в entity llm_actions.

        _safe_print("  \033[36m", end="")
        _action = getattr(self, '_review_action', None)
        exec_result = execute_action(
            _action or "review", env=self, context=ctx, max_retries=0,
            validator_kwargs={"review_type": "task"},
            log_prefix="reflections")
        _safe_print("\033[0m")

        if exec_result.cancelled:
            # Возвращаем в очередь стека: in_progress → pending
            if self._review_manager._review_stack:
                item = self._review_manager._review_stack.get_item(review_id)
                if item:
                    item["status"] = "pending"
                    item["started_at"] = None
                    self._review_manager._review_stack.save_items()
            if _action:
                _action.cancel(self,
                    feed_title=f"🔍 Ревью задачи #{review_id}: прервано",
                    feed_data={"review_id": review_id, "review_type": "task_review",
                              "result": "interrupted", "status": "pending"})
            elif getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_created",
                    title=f"🔍 Ревью задачи #{review_id}: прервано",
                    body="⏸ Прервано, вернётся в очередь",
                    data={"review_id": review_id, "review_type": "task_review",
                          "result": "interrupted", "status": "pending"})
            return

        # ── Валидация ответа ревью задачи (через execute_action) ──
        if exec_result.ok and exec_result.data:
            decision = exec_result.data["decision"]
            reason = exec_result.data.get("reason", "")
            analysis = exec_result.data.get("analysis", "")
            task_text = exec_result.data.get("task", "") or ""
            question = exec_result.data.get("question", "") or ""
        else:
            # Fallback: ручной парсинг (backward compat)
            log.action("reflections",
                f"task review: валидация не пройдена, fallback-парсинг: {(exec_result.error or '')[:80]}")
            decision = "rejected"
            reason = ""
            analysis = ""
            task_text = ""
            question = ""

            for line in exec_result.response.split("\n"):
                ls = line.strip()
                upper = ls.upper()
                if upper.startswith("DECISION:") or upper.startswith("РЕШЕНИЕ:"):
                    val = ls.split(":", 1)[1].strip().lower()
                    if "одобр" in val or "approv" in val:
                        decision = "approved"
                    elif "дораб" in val or "rework" in val or "follow" in val:
                        decision = "rework"
                    elif "спрос" in val or "ask" in val:
                        decision = "ask"
                    else:
                        decision = "rejected"
                elif upper.startswith("ANALYSIS:") or upper.startswith("АНАЛИЗ:"):
                    analysis = ls.split(":", 1)[1].strip()
                elif upper.startswith("REASON:") or upper.startswith("ПРИЧИНА:"):
                    reason = ls.split(":", 1)[1].strip()
                elif upper.startswith("TASK:") or upper.startswith("ЗАДАЧА:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        task_text = val
                elif upper.startswith("QUESTION:") or upper.startswith("ВОПРОС:"):
                    val = ls.split(":", 1)[1].strip()
                    if val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                        question = val

        # Объединяем анализ и причину для подробного body
        _full_reason = reason
        if analysis:
            _full_reason = f"{analysis}\n{reason}" if reason else analysis

        _safe_print(f"  \033[93m🔍 Решение: {decision} | {reason[:60]}\033[0m")

        if decision == "ask" and question:
            self._review_manager.pause_review(review_id, question)
            if getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_created",
                    title=f"🔍 Ревью задачи #{review_id}: вопрос",
                    body=f"❓ {question}",
                    data={"review_id": review_id, "review_type": "task_review",
                          "result": "paused", "status": "paused",
                          "question": question})
            _safe_print(f"  \033[94m❓ Вопрос пользователю: {question[:60]}\033[0m")
            return

        if decision == "rework" and task_text and self._task_stack:
            # ── Лимит цепочки доработок: макс 2 рeworkа от оригинала ──
            _rework_depth = 0
            _walk_id = target_id
            while _walk_id and _rework_depth < 10:
                _walk_task = self._task_stack.get_task(_walk_id)
                if not _walk_task or not _walk_task.get("recreated_from"):
                    break
                _rework_depth += 1
                _walk_id = _walk_task["recreated_from"]
            if _rework_depth >= 2:
                log.warn("reflections",
                    f"Ревью #{review_id}: доработка отклонена — цепочка rework={_rework_depth} (лимит 2)")
                if task and task.get("status") == "reviewing":
                    self._task_stack.fail(target_id, f"Отклонено: лимит доработок ({_rework_depth})")
                self._review_manager.complete_review(
                    review_id, "rejected",
                    f"Лимит доработок: цепочка из {_rework_depth} попыток, задача отклонена",
                    action_taken="rework_chain_limit")
                if getattr(self, '_review_feed_eid', None):
                    self._update_feed(self._review_feed_eid,
                        type="review_done",
                        title=f"🔍 Ревью задачи #{review_id}: лимит доработок",
                        body=f"✖ Отклонено: {_rework_depth} попыток доработки, задача закрыта",
                        data={"review_id": review_id, "review_type": "task_review",
                              "result": "rejected", "status": "completed"})
                _safe_print(f"  \033[91m✕ Лимит доработок ({_rework_depth}) — задача закрыта\033[0m")
                return

            if task and task.get("status") == "reviewing":
                self._task_stack.fail(target_id, f"Доработка: {reason}")
            if not self._is_duplicate_task(task_text):
                follow_title = _make_title(task_text, f"Доработка задачи #{target_id}")
                follow_task = self._task_stack.add(
                    title=follow_title,
                    description=f"Доработка: {reason}\n"
                                f"Оригинальная задача: {title}",
                    source="reflection",
                    priority="normal",
                    context_ref=f"task#{target_id}",
                    recreated_from=target_id if target_id else 0,
                )
                spawned_id = str(follow_task.get("id", ""))
                self._review_manager.complete_review(
                    review_id, "follow_up", reason,
                    action_taken="follow_up_task_created",
                    spawned_task_id=spawned_id)
                if getattr(self, '_review_feed_eid', None):
                    self._update_feed(self._review_feed_eid,
                        type="review_done",
                        title=f"🔍 Ревью задачи #{review_id}: доработка",
                        body=f"🔄 {_full_reason}\n→ Задача #{spawned_id} (из #{target_id})",
                        data={"review_id": review_id, "review_type": "task_review",
                              "result": "follow_up", "status": "completed",
                              "spawned_task_id": spawned_id,
                              "recreated_from": target_id})
                _safe_print(f"  \033[92m🔄 Задача-продолжение #{spawned_id} (из #{target_id}): {task_text[:60]}\033[0m")
                # Feed: задача-продолжение создана
                self._push_feed("task_created", follow_title,
                    f"Доработка из ревью #{review_id} (задача #{target_id})",
                    {"task_id": spawned_id, "source": "reflection",
                     "review_id": review_id, "recreated_from": target_id},
                    source="review_engine",
                    context_ref=(f"feed#{self._review_origin_feed_eid}"
                                 if getattr(self, '_review_origin_feed_eid', None) else ""),
                    chain={"type": "task", "id": target_id, "title": f"Задача #{target_id}"},
                    contexts=[{"type": "review", "ref": str(review_id), "title": f"Ревью #{review_id}"}])
                self._push_activity("task_created",
                    f"Задача #{spawned_id}: {task_text[:60]}",
                    {"task_id": spawned_id})
            else:
                if task and task.get("status") == "reviewing":
                    self._task_stack.fail(target_id, f"Дубликат доработки: {reason}")
                self._review_manager.complete_review(
                    review_id, "approved", reason + " (дубликат доработки)",
                    action_taken="duplicate_follow_up")
                if getattr(self, '_review_feed_eid', None):
                    self._update_feed(self._review_feed_eid,
                        type="review_done",
                        title=f"🔍 Ревью задачи #{review_id}: отклонено",
                        body=f"✖ {_full_reason} (дубликат доработки)",
                        data={"review_id": review_id, "review_type": "task_review",
                              "result": "rejected", "status": "completed"})
        elif decision == "approved":
            if task and task.get("status") == "reviewing":
                self._task_stack.complete(target_id, task_result or reason)
            self._review_manager.complete_review(
                review_id, "approved", reason,
                action_taken="approved")
            if getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_done",
                    title=f"🔍 Ревью задачи #{review_id}: одобрено",
                    body=f"✅ {_full_reason}",
                    data={"review_id": review_id, "review_type": "task_review",
                          "result": "approved", "status": "completed"})
            _safe_print("  \033[92m✅ Задача одобрена → done\033[0m")
        else:
            if task and task.get("status") == "reviewing":
                self._task_stack.fail(target_id, f"Отклонено: {reason}")
            self._review_manager.complete_review(
                review_id, "rejected", reason,
                action_taken="rejected")
            if getattr(self, '_review_feed_eid', None):
                self._update_feed(self._review_feed_eid,
                    type="review_done",
                    title=f"🔍 Ревью задачи #{review_id}: отклонено",
                    body=f"✖ Отклонено: {_full_reason}",
                    data={"review_id": review_id, "review_type": "task_review",
                          "result": "rejected", "status": "completed"})
            _safe_print(f"  \033[91m✕ Отклонено → failed: {reason[:60]}\033[0m")

    # ── Feedback loop: review results → balancer weights ──

    _REVIEW_FEEDBACK_WINDOW = 20   # последних N ревью для расчёта approval ratio
    _REVIEW_LOW_RATIO = 0.3       # < 30% одобрений → снижать вес reflect
    _REVIEW_DAMPEN = 0.92         # множитель снижения
    _REVIEW_BOOST = 1.03          # множитель поддержки при одобрениях

    def _apply_review_feedback(self, verdict: str):
        """Обратная связь: результаты ревью влияют на веса балансировщика.

        При низком approval ratio — снижаем вес reflect, чтобы не плодить плохие рефлексии.
        При высоком — мягко поддерживаем.
        """
        balancer = getattr(self, '_balancer', None)
        review_mgr = self._review_manager
        if not balancer or not review_mgr:
            return

        try:
            # Считаем approval ratio по последним N ревью reflection_review
            recent = review_mgr.get_recent_completed(
                limit=self._REVIEW_FEEDBACK_WINDOW,
                review_type="reflection_review",
            ) if hasattr(review_mgr, 'get_recent_completed') else []

            if len(recent) < 5:
                return  # слишком мало данных

            approved = sum(1 for r in recent if r.get("result") == "approved")
            ratio = approved / len(recent)

            reflect_stack = balancer._stacks.get("reflect")
            if not reflect_stack:
                return

            if ratio < self._REVIEW_LOW_RATIO:
                old_w = reflect_stack.weight
                reflect_stack.weight = max(0.03, old_w * self._REVIEW_DAMPEN)
                log.action("reflections",
                    f"Review feedback: ratio={ratio:.0%} < {self._REVIEW_LOW_RATIO:.0%}, "
                    f"reflect weight {old_w:.3f} → {reflect_stack.weight:.3f}")
            elif verdict == "approved" and ratio > 0.6:
                old_w = reflect_stack.weight
                reflect_stack.weight = min(0.80, old_w * self._REVIEW_BOOST)
        except Exception as e:
            log.warn("reflections", f"Review feedback error: {e}")
