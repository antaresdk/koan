"""
rebalance.py — режим ребалансировки: LLM пересматривает веса очередей.
"""

from logger import log, _safe_print
from ..constants import MODE_REBALANCE, CHAIN_BALANCER
from ..parsing import strip_think_tags
from .base import REBALANCE_PROMPT_TEMPLATE


class RebalanceMixin:
    """Mixin: режим ребалансировки весов стеков."""

    def _do_rebalance(self):
        """LLM пересматривает веса и порядок очередей."""
        if not self._ollama_url or not self._ollama_model:
            self._balancer.mark_rebalance()
            return
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_REBALANCE

        bal = self._balancer

        # Early-exit: недостаточно данных для ребалансировки при старте
        if bal.dispatch_counter < 10:
            log.data("reflections", "rebalance_skip",
                f"Пропуск ребаланса: мало данных (dispatched={bal.dispatch_counter})")
            _safe_print(f"  \033[90m⏭ Ребаланс пропущен: "
                        f"dispatched={bal.dispatch_counter} < 10\033[0m")
            bal.mark_rebalance()
            self._active = False
            self._current_mode = None
            return
        total_pending = self._task_stack.pending_count() if self._task_stack else 0
        in_progress = len(self._task_stack.list_tasks(status="in_progress")) if self._task_stack else 0
        done_count = len(self._task_stack.list_tasks(status="done")) if self._task_stack else 0
        failed_count = len(self._task_stack.list_tasks(status="failed")) if self._task_stack else 0
        reviews_pending = self._review_manager.pending_count() if self._review_manager else 0
        contexts_pending = self._context_processor.pending_count() if self._context_processor else 0
        reflections_total = self._stats.get("reflections_generated", 0)

        weights_str = ", ".join(f"{k}={v:.2f}" for k, v in bal.weights.items())
        order_str = ", ".join(bal.queue_order)

        prompt = REBALANCE_PROMPT_TEMPLATE.format(
            weights=weights_str,
            queue_order=order_str,
            tasks_pending=total_pending,
            tasks_in_progress=in_progress,
            tasks_done=done_count,
            tasks_failed=failed_count,
            reviews_pending=reviews_pending,
            contexts_pending=contexts_pending,
            reflections_total=reflections_total,
            consecutive_reflects=bal.consecutive_reflects,
            cycle_counter=bal.cycle_counter,
            dispatch_counter=bal.dispatch_counter,
        )

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print("  \033[95m⚖ Queue rebalancing\033[0m")
        _safe_print(f"  \033[90mCurrent weights: {weights_str}\033[0m")
        _safe_print(f"  \033[90mQueue: {order_str}\033[0m")
        _safe_print(f"  \033[90mTasks={total_pending} Reviews={reviews_pending} "
                    f"ConsecReflects={bal.consecutive_reflects}\033[0m")
        log.action("reflections",
            f"⚖ Rebalance: tasks={total_pending}, reviews={reviews_pending}, "
            f"dispatched={bal.dispatch_counter}")

        self._push_activity("rebalance_start",
            f"⚖ Rebalance: tasks={total_pending}, reviews={reviews_pending}")

        system = "AI queue balancer. Answer briefly in the specified format."
        self._set_llm_context(system, prompt)

        feed_entry = self._push_feed(
            "rebalance_live", "⚖ Queue rebalancing",
            f"Tasks={total_pending}, Reviews={reviews_pending}, Weights={weights_str}",
            {"status": "analyzing", "weights": bal.weights,
             "queue_order": bal.queue_order},
            source="reflection_engine",
            chain=CHAIN_BALANCER)
        feed_eid = feed_entry["id"] if feed_entry else None

        provider = getattr(self, '_llm_provider', None)
        if not provider:
            log.warn("reflections", "LLM provider not connected (rebalance)")
            if feed_eid:
                self._update_feed(feed_eid, type="rebalance_done",
                    title="⚖ Rebalance: LLM not connected",
                    data={"status": "error"})
            return
        try:
            rb_options = {
                **self._ollama_options,
                "temperature": 0.1,
                "num_ctx": 2048,
                "num_predict": 400,   # Ollama: strict output limit
                "max_tokens": 400,    # OpenAI-compat: strict output limit
            }
            # Non-streaming: rebalance is a simple structured response,
            # no need for token-by-token display (prevents infinite thinking spam)
            resp = provider.generate(prompt, system=system, stream=False, options=rb_options)

            # Extract response text from non-streaming result
            raw_resp = ""
            if isinstance(resp, dict):
                raw_resp = resp.get("response", "")
            elif hasattr(resp, "text"):
                raw_resp = resp.text
            elif hasattr(resp, "json"):
                try:
                    raw_resp = resp.json().get("response", "")
                except Exception:
                    raw_resp = str(resp)

            if self._interrupted():
                if feed_eid:
                    self._update_feed(feed_eid,
                        type="rebalance_done",
                        title="⚖ Ребаланс: прервано",
                        data={"status": "interrupted"})
                self._push_activity("rebalance_done", "Ребаланс: interrupted")
                return

            result_text = strip_think_tags(raw_resp)
            log.data("reflections", "rebalance_raw", result_text[:300])
            _safe_print(f"  \033[36m{result_text[:300]}\033[0m")

            # Парсим ответ
            new_weights = {}
            new_order = []
            reason = ""

            for line in result_text.split("\n"):
                ls = line.strip()
                upper = ls.upper()

                if upper.startswith("ВЕСА:") or upper.startswith("WEIGHTS:"):
                    vals = ls.split(":", 1)[1].strip()
                    for part in vals.replace(",", " ").split():
                        if "=" in part:
                            k, v = part.split("=", 1)
                            k = k.strip().lower()
                            try:
                                new_weights[k] = float(v.strip())
                            except ValueError:
                                pass

                elif upper.startswith("ПОРЯДОК:") or upper.startswith("ORDER:"):
                    vals = ls.split(":", 1)[1].strip()
                    new_order = [m.strip().lower() for m in vals.split(",") if m.strip()]

                elif upper.startswith("ПРИЧИНА:") or upper.startswith("REASON:"):
                    reason = ls.split(":", 1)[1].strip()

            # Валидация и применение через StackManager
            valid_modes = {
                "reflect", "task", "review", "context_process",
                "housekeep", "audit", "research", "learn",
                "digest", "knowledge_process", "self_review",
                "strategy", "device_learn", "resource_learn",
            }
            weights_changed = False
            order_changed = False

            if new_weights:
                if all(k in valid_modes for k in new_weights):
                    old_w = dict(bal.weights)
                    try:
                        bal.set_weights(new_weights)
                        weights_changed = old_w != bal.weights
                    except ValueError as e:
                        _safe_print(f"  \033[93m⚠ {e}\033[0m")
                    if weights_changed:
                        _safe_print(f"  \033[92m✅ Новые веса: "
                                    f"{', '.join(f'{k}={v:.0%}' for k, v in bal.weights.items())}\033[0m")
                else:
                    _safe_print("  \033[93m⚠ Невалидные ключи в весах, пропущено\033[0m")

            if new_order:
                if all(m in valid_modes for m in new_order):
                    old_order = list(bal.queue_order)
                    try:
                        bal.set_order(new_order)
                        order_changed = old_order != bal.queue_order
                    except ValueError as e:
                        _safe_print(f"  \033[93m⚠ {e}\033[0m")
                    if order_changed:
                        _safe_print(f"  \033[92m✅ Новый порядок: {', '.join(bal.queue_order)}\033[0m")

            if reason:
                bal.reason = reason
                _safe_print(f"  \033[90mПричина: {reason}\033[0m")

            if not weights_changed and not order_changed:
                _safe_print("  \033[90m— Баланс не изменён\033[0m")
            else:
                bal.save()

            self._stats["rebalance_runs"] += 1

            if feed_eid:
                new_w_str = ", ".join(f"{k}={v:.0%}" for k, v in bal.weights.items())
                self._update_feed(feed_eid,
                    type="rebalance_done",
                    title="⚖ Ребаланс: " + ("изменён" if weights_changed or order_changed else "ок"),
                    body=f"Веса: {new_w_str}\nПорядок: {', '.join(bal.queue_order)}"
                         + (f"\nПричина: {reason}" if reason else ""),
                    data={"status": "completed", "weights": bal.weights,
                          "queue_order": bal.queue_order,
                          "changed": weights_changed or order_changed})

            self._push_activity("rebalance_done",
                "Ребаланс: " + ("изменён" if weights_changed or order_changed else "ок"))

        except Exception as e:
            log.warn("reflections", f"Ошибка ребаланса: {e}")
            _safe_print(f"  \033[91m❌ Ошибка ребаланса: {e}\033[0m")
            if feed_eid:
                self._update_feed(feed_eid,
                    type="rebalance_done",
                    title="⚖ Ребаланс: ошибка",
                    body=f"❌ {str(e)}",
                    data={"status": "error"})
            raise  # Propagate to engine for adaptive error backoff
        finally:
            bal.mark_rebalance()
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None
