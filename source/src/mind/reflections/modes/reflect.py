"""
reflect.py — режим размышлений: генерация, дедупликация и сохранение рефлексий.
"""

import random
import requests
from typing import Optional

from logger import log, _safe_print
from streaming_executor import StreamingExecutor, response_to_chunks, create_compat_chunk_parser
from ..constants import REFLECTION_TOPICS, REFLECTION_CATEGORIES, MODE_REFLECT, CHAIN_BALANCER
from ..parsing import strip_think_tags, clean_reflection_description
from .base import _validate_title, _make_title
from action_context import build_reflect_context
from action_executor import execute_action
from action import Action
from model_usage_owner import track_token_call


class ReflectMixin:
    """Mixin: режим генерации и сохранения размышлений."""

    def _get_reflection_topic_pool(self):
        """Собрать пул тем: базовые + динамические из стратегии/исследований."""
        topics = list(REFLECTION_TOPICS)
        dynamic = []
        em = getattr(self, '_entity_manager', None)
        if not em:
            return topics, {}

        topic_categories = {}
        try:
            if em.has_type("behavior_strategies"):
                st = em.list_entries("behavior_strategies", limit=10, fields=["*"])
                items = st.get("items", [])
                for item in reversed(items):
                    data = item.get("data", {}) or {}
                    if data.get("status") != "active":
                        continue
                    for t in data.get("reflection_topics", []) or []:
                        if isinstance(t, str) and t.strip():
                            dynamic.append(t.strip())
                    topic_categories.update(data.get("topic_categories", {}) or {})
                    break

            if em.has_type("research_topics"):
                rt = em.list_entries("research_topics", limit=30, fields=["*"])
                for item in rt.get("items", []):
                    data = item.get("data", {}) or {}
                    if not data.get("enabled", True):
                        continue
                    topic_text = data.get("reflection_prompt") or item.get("title", "")
                    if topic_text:
                        dynamic.append(topic_text.strip())
                        cat = data.get("category") or data.get("area")
                        if cat:
                            topic_categories[topic_text.strip()] = cat
        except Exception:
            return topics, {}

        seen = {t.strip() for t in topics}
        for topic in dynamic:
            if topic and topic not in seen:
                topics.append(topic)
                seen.add(topic)
        return topics, topic_categories

    def _do_reflect(self):
        """Сгенерировать одно размышление. Может породить задачу."""
        if not self._ollama_url or not self._ollama_model:
            return
        if self._interrupted():
            return

        # Подавление: не создавать новые если слишком много неотревьюшенных
        unreviewed = self._count_unreviewed_reflections()
        if unreviewed >= self.MAX_UNREVIEWED_REFLECTIONS:
            log.action("reflections",
                f"Пропуск размышления: {unreviewed} неотревьюшенных "
                f"(лимит {self.MAX_UNREVIEWED_REFLECTIONS})")
            # Вместо нового размышления — создаём ревью для старых
            created = self._catch_up_unreviewed_reflections(limit=3)
            if created:
                self._push_activity("review_catchup",
                    f"Создано {created} догоняющих ревью (бэклог: {unreviewed})")
            return

        self._active = True
        self._current_mode = MODE_REFLECT
        try:
            self._push_activity("reflection_start", "Размышление...")
            self._generate_reflection()
            self._push_activity("reflection_done", "Размышление завершено")
        finally:
            self._active = False
            self._current_mode = None

    def _get_next_topic(self) -> str:
        """Выбрать тему с учётом истории: избегать перегруженных категорий и недавних тем."""
        topic_pool, dynamic_categories = self._get_reflection_topic_pool()
        if not topic_pool:
            topic_pool = list(REFLECTION_TOPICS)
        if not self._entity_manager:
            return random.choice(topic_pool)
        try:
            data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
            entries = data.get("entries", []) if data else []

            # ── 1. Cooldown: темы, использованные в последних len(REFLECTION_TOPICS) рефлексиях ──
            cooldown = len(topic_pool)  # полный цикл тем
            recent_topics = set()
            for entry in entries[-cooldown:]:
                t = entry.get("data", {}).get("topic", "")
                if t:
                    recent_topics.add(t)

            available = [t for t in topic_pool if t not in recent_topics]

            # ── 2. Если все темы в cooldown — берём наименее использованную ──
            if not available:
                topic_counts = {}
                for t in topic_pool:
                    topic_counts[t] = 0
                for entry in entries:
                    t = entry.get("data", {}).get("topic", "")
                    if t in topic_counts:
                        topic_counts[t] += 1
                # Сортируем по частоте, берём наименее частые
                sorted_topics = sorted(topic_pool, key=lambda t: topic_counts.get(t, 0))
                min_count = topic_counts.get(sorted_topics[0], 0)
                available = [t for t in sorted_topics if topic_counts.get(t, 0) <= min_count + 1]

            # ── 3. Категорийный баланс: предпочитаем недопредставленные категории ──
            cat_counts = {}
            for entry in entries:
                c = entry.get("data", {}).get("category", "")
                if c:
                    cat_counts[c] = cat_counts.get(c, 0) + 1

            # Маппинг тема→примерная категория (по порядку в REFLECTION_TOPICS / REFLECTION_CATEGORIES)
            topic_to_cat = {}
            for i, t in enumerate(REFLECTION_TOPICS):
                if i < len(REFLECTION_CATEGORIES):
                    topic_to_cat[t] = REFLECTION_CATEGORIES[i]
            topic_to_cat.update(dynamic_categories)

            # Вес = 1 / (1 + count_категории) — реже используемые категории получают больше шансов
            weights = []
            for t in available:
                cat = topic_to_cat.get(t, "")
                w = 1.0 / (1 + cat_counts.get(cat, 0))
                weights.append(w)

            if weights:
                total = sum(weights)
                weights = [w / total for w in weights]
                return random.choices(available, weights=weights, k=1)[0]
            return random.choice(available)
        except Exception:
            return random.choice(topic_pool)

    @track_token_call
    def _generate_reflection(self):
        """Сгенерировать размышление через StreamingExecutor."""
        topic = self._get_next_topic()
        ctx = build_reflect_context(self, topic=topic)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt)
        category_hint = random.choice(REFLECTION_CATEGORIES)

        # Create Action + live feed entry at start
        action = Action.create(
            "reflect", env=self, goal=f"Размышление: {topic}",
            feed_title="💭 Размышление...",
            feed_data={"status": "generating", "category": category_hint},
            feed_source="reflection_engine",
            feed_chain=CHAIN_BALANCER)

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print("  \033[95m💭 Размышление...\033[0m\n")

        # ── LLM streaming call ──
        options = {**self._ollama_options, "temperature": 0.7}
        provider = getattr(self, '_llm_provider', None)
        if not provider:
            log.warn("reflections", "LLM provider не подключён")
            action.fail(self, "LLM provider не подключён")
            return
        try:
            resp = provider.generate(ctx.user_prompt, system=ctx.system_prompt,
                                    stream=True, options=options)
        except requests.exceptions.ConnectionError:
            log.warn("reflections", "Ollama недоступен")
            action.fail(self, "Ollama недоступен", feed_title="💭 Размышление (ошибка)")
            return
        except requests.exceptions.Timeout:
            log.warn("reflections", "Таймаут размышления")
            action.fail(self, "Таймаут", feed_title="💭 Размышление (таймаут)")
            return
        except Exception as e:
            log.warn("reflections", f"Ошибка подключения: {e}")
            action.fail(self, str(e))
            return

        # ── Streaming через StreamingExecutor ──
        self._current_response = resp
        ee = getattr(self, '_entity_executor', None)
        se = ee.streaming_executor if ee and ee.streaming_executor else StreamingExecutor()
        chunk_parser = create_compat_chunk_parser(getattr(self, "_ollama_compat", {}))
        try:
            sr = se.execute(
                response_to_chunks(resp),
                chunk_parser=chunk_parser,
                on_token=lambda t: _safe_print(f"\033[36m{t}\033[0m", end="", flush=True),
                on_progress=lambda text, n: self._push_activity(
                    "reflection_progress",
                    text.strip()[:200] or "Размышление...",
                    {"thinking": text.strip(), "tokens": n}),
                on_feed_update=lambda text, n: action.update_feed(
                    self, body=text.strip(),
                    title=f"💭 Размышление [{category_hint}]..."),
                interrupt_fn=self._interrupted,
                progress_interval=8,
                feed_interval=3.0,
            )
        finally:
            self._current_response = None
            try:
                resp.close()
            except Exception:
                pass

        _safe_print()
        _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")

        # ── Обработка результата ──
        if not sr.ok or sr.cancelled:
            if sr.cancelled or self._interrupted():
                log.action("reflections", "размышление прервано")
                action.cancel(self, feed_title="💭 Размышление (прервано)",
                              feed_data={"status": "interrupted"})
            else:
                log.warn("reflections", f"Ошибка генерации: {sr.error}")
                action.fail(self, sr.error)
            return

        full_response = sr.response
        if not full_response.strip():
            log.action("reflections", "Пропуск: пустой ответ")
            action.cancel(self, feed_title="💭 Размышление (прервано)",
                          feed_data={"status": "interrupted"})
            return

        # Final progress push (с мыслями для GUI)
        if sr.display_response.strip():
            self._push_activity("reflection_progress",
                sr.display_response.strip(),
                {"thinking": sr.display_response.strip(), "tokens": sr.token_count})

        log.action("reflections", f"Размышление: {sr.token_count} токенов")

        # Token tracking
        try:
            from token_tracker import token_tracker
            token_tracker.record(
                model=self._ollama_model,
                provider=getattr(getattr(self, '_llm_provider', None), 'provider_type', 'ollama'),
                context='reflect',
                prompt_text=ctx.user_prompt,
                completion_text=full_response,
            )
        except Exception:
            pass

        # Clean thinking tokens
        full_response = strip_think_tags(full_response)
        if not full_response.strip():
            log.action("reflections", "Пропуск: пустой ответ после очистки think-тегов")
            action.fail(self, "пусто после очистки",
                        feed_title="💭 Размышление (пусто)",
                        feed_data={"status": "empty"})
            return

        # ── Валидация ответа (уровни 1-4) через execute_action ──
        exec_result = execute_action(
            action, env=self, context=ctx,
            response=full_response,
            validator_kwargs={"topic": topic},
            log_prefix="reflections")
        if not exec_result.ok:
            action.fail(self, exec_result.error or "validation_failed",
                        feed_title="💭 Размышление (не прошло проверку)",
                        feed_data={"status": "validation_failed"})
            return

        self._save_reflection(exec_result.response, category_hint, topic=topic, action=action)
        self._stats["reflections_generated"] += 1

    def _save_reflection(self, text: str, fallback_category: str, topic: str = "", action: Optional[Action] = None):
        """Парсить ответ, сохранить как сущность с review_status=pending_review."""
        if self._entity_manager is None:
            return

        feed_entry_id = action.feed_entry_id if action else None

        category = fallback_category
        thought = text.strip()
        quality = "normal"
        task_text = None
        explicit_title = None

        lines = text.strip().split("\n")
        parsed_thought_lines = []
        for line in lines:
            ls = line.strip()
            upper = ls.upper()
            if upper.startswith("CATEGORY:") or upper.startswith("КАТЕГОРИЯ:"):
                cat_val = ls.split(":", 1)[1].strip().lower()
                if cat_val in REFLECTION_CATEGORIES:
                    category = cat_val
            elif upper.startswith("TITLE:") or upper.startswith("НАЗВАНИЕ:"):
                name_val = ls.split(":", 1)[1].strip()
                if name_val and name_val.lower() not in ("нет", "none", "no", "-", ""):
                    explicit_title = name_val
            elif upper.startswith("THOUGHT:") or upper.startswith("МЫСЛЬ:"):
                parsed_thought_lines.append(ls.split(":", 1)[1].strip())
            elif upper.startswith("RATING:") or upper.startswith("ОЦЕНКА:"):
                q_val = ls.split(":", 1)[1].strip().lower()
                if q_val in ("important", "normal", "minor"):
                    quality = q_val
            elif upper.startswith("TASK:") or upper.startswith("ЗАДАЧА:"):
                task_val = ls.split(":", 1)[1].strip()
                if task_val.lower() not in ("нет", "нет.", "none", "no", "-", ""):
                    task_text = task_val
            elif parsed_thought_lines:
                parsed_thought_lines.append(ls)

        if parsed_thought_lines:
            thought = " ".join(parsed_thought_lines)

        # ── Очистка описания от leaked chain-of-thought ──
        thought = clean_reflection_description(thought)
        if not thought or len(thought.strip()) < 15:
            log.warn("reflections", "Пропуск: пустое описание после очистки от мета-рассуждений")
            if action:
                action.fail(self, "пусто после очистки",
                            feed_title="💭 Размышление (пусто после очистки)",
                            feed_data={"status": "empty"})
            elif feed_entry_id:
                self._update_feed(feed_entry_id, data={"status": "empty"}, title="💭 Размышление (пусто после очистки)")
            return

        # ── Очистка названия и задачи от CoT ──
        if explicit_title:
            explicit_title = clean_reflection_description(explicit_title)
            if not explicit_title or len(explicit_title.strip()) < 3:
                explicit_title = None  # Сбросить — _make_title создаст из текста
        if task_text:
            task_text = clean_reflection_description(task_text)
            if not task_text or len(task_text.strip()) < 5:
                task_text = None

        # ── Проверка тематического разнообразия (антиповтор) ──
        if self._is_similar_to_recent_reflections(thought, explicit_title):
            log.warn("reflections", f"Пропуск: тематический дубликат — '{(explicit_title or thought)[:60]}'")
            if action:
                action.fail(self, "тематический дубликат",
                            feed_title="💭 Размышление (дубликат)",
                            feed_data={"status": "duplicate"})
            elif feed_entry_id:
                self._update_feed(feed_entry_id, data={"status": "duplicate"}, title="💭 Размышление (дубликат)")
            return

        # ── Автокоррекция quality: не всё может быть important ──
        quality = self._adjust_quality(quality)

        # Название: приоритет — явно указанное LLM, иначе — краткое из текста
        if explicit_title:
            title = _validate_title(explicit_title, f"Размышление [{category}]")
        else:
            title = _make_title(thought, f"Размышление [{category}]")

        review_status = "pending_review"

        try:
            entry_data = {
                "category": category,
                "quality": quality,
                "topic": topic,
                "review_status": review_status,
            }
            if task_text:
                entry_data["proposed_task"] = task_text
                _safe_print(f"  \033[93m📋 Предложена задача (на проверку): {task_text[:60]}\033[0m")
                log.ok("reflections", f"Предложена задача (pending_review): {task_text[:60]}")

                # ── Skill usage logging: match proposed task against known skills ──
                sm = getattr(self, "_skill_manager", None)
                if sm:
                    try:
                        matched = sm.match_skills(task_text, top_n=3)
                        if matched:
                            skill_refs = []
                            for s in matched:
                                sid = s.get("id")
                                stitle = s.get("title", "?")
                                sd = s.get("data", {})
                                skill_refs.append({
                                    "id": sid, "title": stitle,
                                    "skill_type": sd.get("skill_type", "?"),
                                    "uses": sd.get("uses", 0),
                                })
                            entry_data["matched_skills"] = skill_refs
                            log.ok("reflections",
                                f"Matched {len(skill_refs)} skills for proposed task")
                    except Exception:
                        pass

            result = self._entity_manager.add_entry(
                self.ENTITY_TYPE_ID,
                title=title,
                description=thought,
                data=entry_data,
            )
            if result.get("success"):
                entry_id = result.get("entry", {}).get("id")
                log.ok("reflections", f"Сохранено: [{category}] {title[:60]}")

                feed_data = {
                    "category": category, "quality": quality,
                    "proposed_task": task_text if task_text else None,
                    "entry_id": entry_id, "status": "done",
                }

                if action:
                    action.complete(self, result_data=feed_data,
                        feed_type="reflection",
                        feed_title=title,
                        feed_body=thought,
                        feed_data=feed_data)
                    _refl_feed_eid = action.feed_entry_id
                elif feed_entry_id:
                    self._update_feed(feed_entry_id,
                        type="reflection",
                        title=title,
                        body=thought,
                        data=feed_data)
                    _refl_feed_eid = feed_entry_id
                else:
                    _r = self._push_feed("reflection", title, thought,
                        feed_data, source="reflection_engine",
                        context_ref=f"reflection#{entry_id}" if entry_id else "",
                        chain={"type": "reflection", "id": entry_id, "title": title} if entry_id else None)
                    _refl_feed_eid = _r["id"] if _r else None

                # Создаём ревью для этого размышления (всегда)
                if self._review_manager and entry_id:
                    review_extra = {}
                    if task_text:
                        review_extra["proposed_task"] = task_text
                    review_extra["quality"] = quality
                    review_extra["category"] = category
                    review_extra["context_ref"] = f"reflection#{entry_id}"
                    # Parent action chain для review→reflect трассировки
                    if action:
                        review_extra["parent_action_id"] = action.id
                        review_extra["parent_action_chain"] = action.as_chain()
                    # Описание ревью = полное размышление для полноценного анализа
                    review_desc = (
                        f"Категория: {category}\n"
                        f"Качество: {quality}\n\n"
                        f"{thought}"
                    )
                    self._review_manager.create_review(
                        review_type="reflection_review",
                        target_id=entry_id,
                        target_type="reflection",
                        title=f"Ревью размышления: {title}",
                        description=review_desc,
                        extra_data=review_extra,
                    )
                    # Feed: ревью создано (chain от Action или от feed entry)
                    _chain = action.as_chain() if action else (
                        {"type": "feed", "id": _refl_feed_eid, "title": title} if _refl_feed_eid else None)
                    self._push_feed("review_created", f"Ревью: {title}",
                        f"Создано ревью для размышления #{entry_id}",
                        {"review_type": "reflection_review", "target_id": entry_id,
                         "target_type": "reflection", "quality": quality,
                         "category": category},
                        source="review_engine",
                        context_ref=f"feed#{_refl_feed_eid}" if _refl_feed_eid else "",
                        chain=_chain)
                    self._push_activity("review_created",
                        f"Ревью создано для #{entry_id}",
                        {"target_id": entry_id})
            else:
                log.warn("reflections", f"Не удалось сохранить: {result.get('error', '?')}")
        except Exception as e:
            log.warn("reflections", f"Ошибка сохранения: {e}")
