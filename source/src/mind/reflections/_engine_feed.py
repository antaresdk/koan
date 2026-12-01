"""FeedMixin — методы работы с лентой событий для KoanReflections."""
from __future__ import annotations

import threading

from logger import log


class FeedMixin:
    """Методы управления лентой событий (push_activity, push_feed, enrich)."""

    # ── Feed event_type → entity type mapping for RAG enrichment ──
    _EVENT_TO_ENTITY_TYPE = {
        "reflection": "reflections",
        "review_done": "reviews", "review_created": "reviews",
        "skill_learned": "skills",
        "insight_saved": "reflections",
        "learn_done": "knowledge_base", "learn_live": "knowledge_base",
    }

    _ENRICH_SYSTEM = (
        "You create brief descriptions for event feed cards of an AI system.\n"
        "Reply ONLY with the requested text, no markers, no explanations.\n"
        "Response language = input text language."
    )

    def _push_activity(self, action_type: str, detail: str, extra: dict = None):
        """Отправить событие активности в GUI (если подключён)."""
        if self._tools_manager and hasattr(self._tools_manager, '_activity_log'):
            al = self._tools_manager._activity_log
            if al is not None:
                al.push(action_type, detail, extra)

        evt_data = {"type": action_type, "detail": detail}
        if extra:
            evt_data["extra"] = extra

        # Один путь доставки, иначе /api/events получит activity дважды:
        # очередь GUI (в gui_server это мост на шину, в gui_app — legacy-очередь),
        # а без GUI — шина напрямую.
        ge = getattr(self._tools_manager, '_gui_events', None) if self._tools_manager else None
        if ge is not None:
            ge.put({"event": "activity", "data": evt_data})
            return
        try:
            from sse_bus import SSEBus
            bus = SSEBus.instance()
            bus.emit("activity", {"data": evt_data},
                     channel="background")
        except Exception:
            pass

    def _push_feed(self, event_type: str, title: str, body: str = "",
                   data: dict = None, source: str = "system",
                   context_ref: str = "",
                   chain: dict = None,
                   contexts: list = None):
        """Добавить событие в ленту (если подключена). Возвращает entry или None.

        chain:    контекст цепочки (один родитель) — {"type": str, "id": str|int, "title": str}
        contexts: контентные контексты (много) — [{"type": str, "ref": str, "title": str}]

        Авто-обогащение: rag_indexed, semantic_tags — добавляются автоматически
        для entity-related событий, если VectorStore доступен.
        """
        if self._feed:
            try:
                # ── RAG enrichment: rag_indexed + semantic_tags ──
                semantic_tags = None
                if data is None:
                    data = {}
                entity_type = self._EVENT_TO_ENTITY_TYPE.get(event_type)
                entry_id_val = data.get("entry_id") or data.get("saved_id")
                if entity_type:
                    vs = getattr(self._tools_manager, 'vector_store', None) if self._tools_manager else None
                    from vector_store import INDEXABLE_ENTITY_TYPES
                    data["rag_indexed"] = entity_type in INDEXABLE_ENTITY_TYPES
                    # Get semantic tags if VectorStore ready and entity was saved
                    if (vs and vs.ready and entry_id_val
                            and getattr(vs, 'topic_vocabulary_ready', False)):
                        try:
                            semantic_tags = vs.get_semantic_tags(
                                entity_type, int(entry_id_val), top_k=4, min_score=0.3)
                        except Exception:
                            pass
                    # Fallback: get tags from text if no entry_id
                    if not semantic_tags and vs and vs.ready and getattr(vs, 'topic_vocabulary_ready', False):
                        try:
                            _text = f"{title} {body[:500]}" if body else title
                            if _text.strip():
                                semantic_tags = vs.get_semantic_tags_for_text(
                                    _text, top_k=4, min_score=0.3)
                        except Exception:
                            pass

                # LLM context metadata теперь живёт в entity llm_actions
                # (см. docs/architecture/unified_llm_action_pipeline.md).
                # Sticky-поле _last_llm_context удалено в Phase 3.

                # ── Модель, выполняющая действие (для статистики) ──
                _mode_model = getattr(self, '_active_mode_model', None)
                if _mode_model:
                    data["llm_model"] = _mode_model

                # ── Contexts meta enrichment ──
                if contexts:
                    _ENTITY_CTX_TYPES = {
                        "task", "reflection", "review", "skill",
                        "knowledge", "entity",
                    }
                    for ctx in contexts:
                        if not isinstance(ctx, dict):
                            continue
                        if "meta" not in ctx:
                            ctx["meta"] = {}
                        ct = ctx.get("type", "")
                        # Entity contexts: add entity_type for frontend routing
                        if ct in _ENTITY_CTX_TYPES:
                            ctx["meta"]["entity_type"] = ct
                        # URL contexts: extract domain
                        if ct == "url":
                            ref = ctx.get("ref", "")
                            if "://" in ref:
                                try:
                                    from urllib.parse import urlparse as _up
                                    ctx["meta"]["domain"] = _up(ref).netloc
                                except Exception:
                                    pass
                        # Screenshot contexts: mark as image
                        if ct == "screenshot":
                            ctx["meta"]["media_type"] = "image"

                entry = self._feed.push(event_type, title, body, data, source,
                                       context_ref=context_ref,
                                       chain=chain, contexts=contexts,
                                       semantic_tags=semantic_tags)
                # SSE feed_new — отправляется самим FeedManager.push()
                # для всех типов записей (включая user_message/koan_response).
                # LLM enrichment — async summary generation
                try:
                    self._schedule_feed_enrichment(
                        entry["id"], title, body)
                except Exception:
                    pass
                return entry
            except Exception:
                pass
        return None

    def _update_feed(self, entry_id: int, **fields):
        """Обновить существующую запись в ленте."""
        if self._feed and entry_id:
            try:
                self._feed.update_entry(entry_id, **fields)
            except Exception:
                pass

    def _llm_enrich_feed_entry(self, entry_id: int, title: str, body: str):
        """Обогатить запись в ленте через LLM: summary_short, summary_medium.

        Вызывается асинхронно в отдельном потоке после _push_feed.
        """
        if not body or len(body) < 100:
            return
        if not self._llm_provider or self._interrupted():
            return
        try:
            text_for_llm = body[:3000]
            prompt = (
                f"Заголовок: {title}\n\n"
                f"Полный текст:\n{text_for_llm}\n\n"
                f"---\n"
                f"Задание: Напиши ДВА описания этого текста.\n"
                f"1) КРАТКОЕ (1-2 предложения, до 200 символов) — суть и ключевой вывод.\n"
                f"2) СРЕДНЕЕ (2-4 предложения, до 500 символов) — основные идеи и контекст.\n\n"
                f"Формат ответа (строго):\n"
                f"SHORT: <краткое описание>\n"
                f"MEDIUM: <среднее описание>"
            )
            result = self._llm_provider.generate_sync(
                prompt, system=self._ENRICH_SYSTEM,
                options={"temperature": 0.3, "num_predict": 512}
            )
            response = (result or {}).get("response", "")
            if not response:
                return

            summary_short = ""
            summary_medium = ""
            for line in response.split("\n"):
                line_s = line.strip()
                if line_s.upper().startswith("SHORT:"):
                    summary_short = line_s[6:].strip()
                elif line_s.upper().startswith("MEDIUM:"):
                    summary_medium = line_s[7:].strip()

            if not summary_short and not summary_medium:
                parts = response.strip().split("\n", 1)
                if parts:
                    summary_short = parts[0].strip()[:200]
                if len(parts) > 1:
                    summary_medium = parts[1].strip()[:500]

            if summary_short or summary_medium:
                update_fields = {}
                if summary_short:
                    update_fields["data"] = {"summary_short": summary_short[:200]}
                if summary_medium:
                    if "data" not in update_fields:
                        update_fields["data"] = {}
                    update_fields["data"]["summary_medium"] = summary_medium[:500]
                self._feed.update_entry(entry_id, **update_fields)
        except Exception as e:
            log.data("feed-enrich", "error", f"LLM enrichment failed: {e}")

    def _schedule_feed_enrichment(self, entry_id: int, title: str, body: str):
        """Запланировать LLM-обогащение записи в фоне."""
        if not self._feed or not self._llm_provider:
            return
        if not body or len(body) < 200:
            return
        t = threading.Thread(
            target=self._llm_enrich_feed_entry,
            args=(entry_id, title, body),
            daemon=True, name="feed-enrich"
        )
        t.start()
