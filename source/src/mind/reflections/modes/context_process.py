"""
context_process.py — режим обработки контекстов через LLM-суммаризацию.
"""

from logger import log, _safe_print
from ..constants import MODE_CONTEXT_PROCESS, CHAIN_BALANCER


class ContextProcessMixin:
    """Mixin: режим обработки и суммаризации контекстов."""

    def _do_context_process(self):
        """Обработать пакет необработанных контекстов через LLM.

        ContextProcessor берёт unprocessed контексты из очереди,
        суммаризирует их через LLM и помечает как processed.
        Обработанные контексты становятся доступны для сознания.
        """
        cp = getattr(self, '_context_processor', None)
        if cp is None:
            return
        if self._interrupted():
            return

        pending = cp.pending_count()
        if pending == 0:
            log.action("reflections", "Обработка контекстов: очередь пуста")
            return

        self._active = True
        self._current_mode = MODE_CONTEXT_PROCESS

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print(f"  \033[95m📝 Обработка контекстов ({pending} в очереди)\033[0m\n")
        log.action("reflections", f"Обработка контекстов: {pending} в очереди")

        self._push_activity("context_process_start",
            f"Обработка контекстов: {pending} в очереди")

        feed_entry = self._push_feed(
            "context_process_live",
            f"📝 Обработка контекстов ({pending})",
            f"В очереди: {pending} контекстов",
            {"status": "processing", "pending": pending},
            source="context_engine",
            chain=CHAIN_BALANCER)
        feed_eid = feed_entry["id"] if feed_entry else None

        try:
            processed = cp.process_batch(max_items=5)

            result_text = f"Обработано {processed} контекстов"
            remaining = cp.pending_count()
            if remaining > 0:
                result_text += f", осталось {remaining}"

            _safe_print(f"  \033[92m✅ {result_text}\033[0m")
            log.ok("reflections", result_text)
            self._push_activity("context_process_done", result_text)

            if feed_eid:
                self._update_feed(feed_eid,
                    type="context_process_done",
                    title=f"📝 {result_text}",
                    body=result_text,
                    data={"status": "completed", "processed": processed,
                          "remaining": remaining})

        except Exception as e:
            log.warn("reflections", f"Ошибка обработки контекстов: {e}")
            _safe_print(f"  \033[91m❌ Ошибка обработки контекстов: {e}\033[0m")
            if feed_eid:
                self._update_feed(feed_eid,
                    type="context_process_done",
                    title="📝 Ошибка обработки контекстов",
                    body=f"❌ {str(e)}",
                    data={"status": "error"})
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None
