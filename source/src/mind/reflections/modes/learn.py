"""
learn.py — режим обучения из интернета: поиск, анализ, сохранение знаний.
"""

import re
import random
from typing import List, Optional

from logger import log, _safe_print
from ..constants import MODE_LEARN, LEARNING_TOPICS, CHAIN_BALANCER
from action_context import build_learn_context
from action_executor import execute_action
from action import Action


LEARN_ENTITY_TYPE = "knowledge_base"

LEARN_ENTITY_SCHEMA = {
    "topic":        {"type": "string", "required": True,  "description": "Тема обучения"},
    "source_url":   {"type": "string", "required": False, "description": "URL источника"},
    "source_title": {"type": "string", "required": False, "description": "Заголовок источника"},
    "content":      {"type": "string", "required": True,
                     "description": "Подробный переработанный текст (основное содержание)"},
    "summary":      {"type": "string", "required": True,  "description": "Краткое резюме (3-5 предложений)"},
    "key_points":   {"type": "string", "required": False, "description": "Ключевые тезисы с пояснениями"},
    "category":     {"type": "string", "required": False, "description": "Категория знания"},
    "quality":      {"type": "string", "required": False, "description": "Оценка качества: high/medium/low"},
}

# Шаблонные маркеры для фильтрации мусорных ответов LLM
_TEMPLATE_MARKERS = [
    "название статьи",
    "краткое описание",
    "заголовок статьи",
    "article title",
    "key points here",
    "summary of article",
    "article summary",
    "описание статьи",
    "вставьте",
    "укажите",
    "[title]",
    "[summary]",
    "[key points]",
    "[название]",
    "[категория]",
]

_SUMMARY_TEMPLATE_MARKERS = [
    "в этой статье рассматривается",
    "статья рассматривает",
    "article covers",
    "this article covers",
    "summary of article content",
    "краткое изложение содержания статьи",
    "краткое содержание статьи",
]

# Домены для пропуска (видео/соцсети)
_SKIP_DOMAINS = (
    "youtube.com", "youtu.be", "vimeo.com", "tiktok.com",
    "instagram.com", "twitter.com", "x.com", "facebook.com",
    "reddit.com/r/", "pinterest.com", "twitch.tv",
)

# Допустимые категории
_VALID_CATEGORIES = {
    # Технические
    "python", "javascript", "rust", "sql",
    "ai", "llm", "ml",
    "веб", "api", "frontend", "backend",
    "базы_данных", "алгоритмы", "архитектура",
    "devops", "тестирование", "безопасность",
    # Прикладные
    "ux", "автоматизация", "продуктивность",
    "инструменты", "git",
    # Концептуальные
    "паттерны", "математика", "сети",
    # Общее
    "другое",
}


class LearnMixin:
    """Mixin: режим обучения из интернета."""

    def _ensure_knowledge_type(self):
        """Создать тип сущности knowledge_base если ещё нет."""
        em = getattr(self, '_entity_manager', None)
        if not em:
            return
        if em.has_type(LEARN_ENTITY_TYPE):
            return
        try:
            em.create_type(
                type_id=LEARN_ENTITY_TYPE,
                title="База знаний",
                description="Знания из интернета",
                schema=LEARN_ENTITY_SCHEMA,
            )
            log.ok("reflections", f"Создан тип сущности: {LEARN_ENTITY_TYPE}")
        except Exception as e:
            log.warn("reflections", f"Не удалось создать тип {LEARN_ENTITY_TYPE}: {e}")

    def _do_learn(self):
        """Режим обучения: поиск в интернете + сохранение знаний."""
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_LEARN
        self._stats["learn_cycles"] = self._stats.get("learn_cycles", 0) + 1

        # ── Проверка инструментов web_search ──
        tm = self._tools_manager
        if not tm:
            _safe_print("  \033[90m(learn: нет tools_manager)\033[0m")
            return

        search_tool = None
        for name in ("plugin:web_search", "web_search"):
            if name in tm._registry:
                search_tool = name
                break
        if not search_tool:
            _safe_print("  \033[90m(learn: нет plugin:web_search)\033[0m")
            log.warn("reflections", "learn: нет web_search — пропуск")
            return

        fetch_tool = None
        for name in ("plugin:web_fetch", "web_fetch"):
            if name in tm._registry:
                fetch_tool = name
                break
        if not fetch_tool:
            _safe_print("  \033[90m(learn: нет plugin:web_fetch)\033[0m")
            log.warn("reflections", "learn: нет web_fetch — пропуск")
            return

        # ── Circuit breaker проверка ──
        if hasattr(tm, '_tg_check_circuit'):
            guard_alive = tm._tg_check_circuit(search_tool)
            if not guard_alive:
                _safe_print("  \033[90m(learn: web_search circuit broken, пропуск)\033[0m")
                log.warn("reflections", "learn: web_search circuit breaker open → пропуск")
                return

        self._ensure_knowledge_type()

        topic = self._learn_pick_topic()
        query = self._learn_build_query(topic)

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print(f"  \033[34m📚 Обучение: {topic}\033[0m")
        _safe_print(f"  \033[90m   Запрос: {query}\033[0m")
        log.action("reflections", "Обучение", f"{topic} → {query}")

        feed_eid_obj = Action.create(
            "learn", env=self, goal=f"Обучение: {topic}",
            feed_title=f"📚 Обучение: {topic}",
            feed_body=f"Поиск: {query}",
            feed_data={"topic": topic, "query": query},
            feed_source="learn_engine",
            feed_chain=CHAIN_BALANCER)
        feed_eid = feed_eid_obj.feed_entry_id
        _learn_action = feed_eid_obj  # Action object for lifecycle

        articles = []
        knowledge = None

        try:
            # ── Поиск ──
            _safe_print("  \033[90m   🔍 Поиск...\033[0m")
            search_result = tm.call(search_tool, query=query, count=5)

            if not search_result.get("success"):
                err = search_result.get("error", "неизвестная ошибка")
                self._learn_fail_feed(feed_eid, topic, f"Ошибка поиска: {err}")
                _safe_print(f"  \033[91m❌ Поиск: {err[:80]}\033[0m")
                log.warn("reflections", f"learn search failed: {err}")
                return

            results = search_result.get("results", [])
            if not results:
                self._learn_fail_feed(feed_eid, topic, "Поиск не вернул результатов")
                _safe_print("  \033[90m   ⚠ Нет результатов поиска\033[0m")
                return

            # Логируем найденные результаты поиска в фид
            search_urls = [r.get("url", r.get("link", ""))[:80] for r in results[:5]]
            search_titles = [r.get("title", "")[:60] for r in results[:5]]
            search_preview = "\n".join(
                f"• {t} \u2014 {u}" for t, u in zip(search_titles, search_urls) if u
            )
            self._update_feed(
                feed_eid,
                body=(
                    f"Поиск: {query}\n\n"
                    f"**Найдено {len(results)} результатов:**\n{search_preview}\n\n"
                    f"Читаю статьи..."
                ),
            )

            if self._interrupted():
                return

            # ── Фетч ──
            fetched_count = 0
            for res in results:
                if fetched_count >= 3:
                    break
                if self._interrupted():
                    break

                url = res.get("url", "") or res.get("link", "")
                if not url:
                    continue
                if any(domain in url.lower() for domain in _SKIP_DOMAINS):
                    _safe_print(f"  \033[90m   ⏭ Пропуск медиа: {url[:60]}\033[0m")
                    continue

                _safe_print(f"  \033[90m   🌐 {url[:70]}\033[0m")
                fetch_result = tm.call(fetch_tool, url=url)
                if not fetch_result.get("success"):
                    continue

                content = fetch_result.get("content", "") or fetch_result.get("text", "")
                if not content or len(content) < 200:
                    continue

                articles.append({
                    "url": url,
                    "title": res.get("title", ""),
                    "content": content[:15000],
                })
                fetched_count += 1

            # Логируем результат фетча статей в фид
            if feed_eid:
                fetch_lines = []
                for a in articles:
                    fetch_lines.append(f"✅ {a['title'][:50]} ({len(a['content'])} сим.)\n   {a['url'][:70]}")
                skipped_count = len(results) - fetched_count
                fetch_summary = "\n".join(fetch_lines) if fetch_lines else "Нет прочитанных статей"
                if skipped_count > 0:
                    fetch_summary += f"\n⏭ Пропущено: {skipped_count} (медиа/короткие/ошибки)"
                self._update_feed(
                    feed_eid,
                    body=(
                        f"Поиск: {query}\n\n"
                        f"**Прочитано {len(articles)} статей:**\n{fetch_summary}\n\n"
                        f"🧠 Анализирую..."
                    ),
                )

            if not articles:
                self._learn_fail_feed(feed_eid, topic, "Нет читабельных статей")
                _safe_print("  \033[91m❌ Нет читабельных статей\033[0m")
                return

            if self._interrupted():
                return

            # ── Анализ ──
            knowledge = self._learn_analyze(topic, articles)
            if not knowledge:
                self._learn_fail_feed(feed_eid, topic, "Анализ не дал результата")
                _safe_print("  \033[91m❌ Анализ: нет результата\033[0m")
                return

            # ── Сохранение ──
            self._learn_save(topic, articles, knowledge)

            summary_short = knowledge.get("summary", "")[:150]
            quality = knowledge.get("quality", "?")
            _safe_print(f"  \033[32m✅ Знание сохранено [{quality}]: {summary_short}\033[0m")
            log.ok("reflections",
                f"Обучение: сохранено знание по теме '{topic}' (качество: {quality})")

            # Обновляем feed-запись через Action lifecycle
            saved_id = knowledge.get("_saved_id")
            content_preview = knowledge.get('content', '')[:800]
            _learn_action.complete(self,
                result_data={"topic": topic, "quality": quality, "saved_id": saved_id},
                feed_title=f"📚 Обучение завершено: {topic}",
                feed_body=(
                    f"**{knowledge.get('title', topic)}** [{quality}]\n\n"
                    f"### Содержание\n{content_preview}\n\n"
                    f"### Резюме\n{knowledge.get('summary', '')}\n\n"
                    f"📌 **Тезисы:**\n{knowledge.get('key_points', '')}\n\n"
                    f"💡 **Применение:**\n{knowledge.get('application', '')}\n\n"
                    f"📎 Источники: {', '.join(a['url'] for a in articles[:3])}"
                ),
                feed_data={"topic": topic, "quality": quality, "saved_id": saved_id},
            )

            self._stats["learn_saved"] = self._stats.get("learn_saved", 0) + 1

        except Exception as e:
            _learn_action.fail(self, f"Исключение: {e}",
                               feed_title=f"📚 Обучение прервано: {topic}",
                               feed_data={"topic": topic, "error": str(e)})
            _safe_print(f"\n  \033[91m❌ Обучение: {e}\033[0m")
            log.warn("reflections", f"learn exception: {e}")
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None

    def _learn_fail_feed(self, feed_eid: Optional[int], topic: str, error_msg: str):
        """Обновить или создать feed-запись о неудаче обучения."""
        if feed_eid is not None:
            self._update_feed(
                feed_eid,
                title=f"📚 Обучение прервано: {topic}",
                body=f"❌ {error_msg}",
                data={"topic": topic, "error": error_msg},
            )
        else:
            self._push_feed("learn_failed", f"📚 Обучение: {topic}",
                f"❌ {error_msg}",
                {"topic": topic, "error": error_msg},
                source="learn_engine",
                chain=CHAIN_BALANCER)

    def _learn_pick_topic(self) -> str:
        """Выбрать тему для обучения — приоритет на контекст пользователя."""
        em = getattr(self, '_entity_manager', None)

        # Сначала пытаемся выбрать тему из контекста пользователя
        am = getattr(self, '_activity_monitor', None)
        if am:
            try:
                window = am.get_current_window()
                title = (window.get("title") or "")
                process = (window.get("process") or "")
                # Извлекаем контекстные подсказки из окна пользователя
                context_topics = self._learn_extract_context_topics(title, process)
                if context_topics:
                    # Исключаем недавно изученные
                    if em:
                        recent = em.list_entries(
                            LEARN_ENTITY_TYPE, limit=15,
                            sort_by="created_at", sort_order="desc",
                            fields=["data.topic"],
                        )
                        recent_topics = {
                            (entry.get("data", {}).get("topic", "")).lower()
                            for entry in recent.get("items", [])
                        }
                        context_topics = [
                            t for t in context_topics
                            if t.lower() not in recent_topics
                        ]
                    if context_topics:
                        return random.choice(context_topics)
            except Exception:
                pass

        # Fallback на стандартные темы
        if not em:
            return random.choice(LEARNING_TOPICS)

        try:
            recent = em.list_entries(
                LEARN_ENTITY_TYPE,
                limit=20,
                sort_by="created_at",
                sort_order="desc",
                fields=["data.topic"],
            )
            recent_topics = set()
            for entry in recent.get("items", []):
                t = entry.get("data", {}).get("topic", "")
                if t:
                    recent_topics.add(t.lower())

            available = [t for t in LEARNING_TOPICS if t.lower() not in recent_topics]
            if not available:
                available = LEARNING_TOPICS
            return random.choice(available)
        except Exception:
            return random.choice(LEARNING_TOPICS)

    def _learn_extract_context_topics(self, window_title: str, process: str) -> List[str]:
        """Извлечь темы обучения из контекста активного окна."""
        topics = []
        combined = f"{window_title} {process}".lower()

        # Маппинг паттернов окна → релевантные темы обучения
        context_map = {
            "python": "Python: продвинутые паттерны, метапрограммирование, async, оптимизация производительности",
            ".py": "Python: продвинутые паттерны, метапрограммирование, async, оптимизация производительности",
            "javascript": "JavaScript/TypeScript: современные API, паттерны, Node.js, Deno",
            ".js": "JavaScript/TypeScript: современные API, паттерны, Node.js",
            ".ts": "TypeScript: продвинутые типы, utility types, conditional types",
            "react": "React: серверные компоненты, concurrent features, оптимизация рендеринга",
            "docker": "Docker и контейнеризация: оптимизация образов, multi-stage builds, Compose",
            "git": "Git: продвинутые стратегии ветвления, rebase workflows, bisect",
            "sql": "SQL: оптимизация запросов, оконные функции, CTE, индексирование",
            "sqlite": "SQLite: FTS5, virtual tables, WAL mode, оптимизация для embedded",
            "rust": "Rust: ownership, lifetimes, async, error handling patterns",
            "llm": "LLM: новые модели, агентные архитектуры, prompt engineering, tool calling",
            "ollama": "Ollama и локальные LLM: оптимизация inference, quantization, model serving",
            "telegram": "Telegram Bot API: webhooks, inline mode, payments, mini apps",
            "vscode": "VS Code extensions: API, webview, language server protocol",
        }

        for pattern, topic in context_map.items():
            if pattern in combined:
                topics.append(topic)

        return topics[:3]

    def _learn_build_query(self, topic: str) -> str:
        """Строим поисковый запрос для темы."""
        suffixes = [
            "best practices", "tutorial", "guide",
            "modern approach", "cheat sheet",
        ]
        return f"{topic} {random.choice(suffixes)}"

    def _learn_analyze(self, topic: str, articles: list) -> Optional[dict]:
        """LLM-анализ статей: извлечение знания."""
        if not self._ollama_url or not self._ollama_model:
            return None
        if self._interrupted():
            return None

        _safe_print(f"  \033[90m   🧠 Анализ {len(articles)} статей...\033[0m")
        self._push_activity("learn_analyze",
            f"Анализ знаний по теме: {topic}")
        log.action("reflections", f"Анализ знаний: {topic}")

        ctx = build_learn_context(self, topic=topic, articles=articles)
        self._set_llm_context(ctx.system_prompt, ctx.user_prompt)

        def _clean_cot(text: str) -> str:
            """Очистка английского CoT (цепочки рассуждений)."""
            return re.sub(
                r'\s+(etc\.|But that|Let me|We can|In summary|First,|The article|The text)',
                '', text, flags=re.S)

        exec_result = execute_action(
            "learn", env=self, context=ctx, max_retries=2,
            validator_kwargs={"topic": topic},
            post_process=_clean_cot,
            log_prefix="reflections")

        if exec_result.cancelled:
            return None

        if exec_result.ok and exec_result.data:
            return exec_result.data  # Уже распарсенный dict с title/category/content/...

        if not exec_result.ok:
            log.warn("reflections", f"learn: валидация провалена: {(exec_result.error or '')[:80]}")
            return None

        # Fallback: если валидатор вернул ok но без data — парсим вручную
        # (не должно случиться, но backward compat)
        validated_response = exec_result.response

        # Проверка на шаблонные ответы (legacy — валидатор уже проверяет, но оставляем)
        response_lower = validated_response.lower()
        for marker in _TEMPLATE_MARKERS:
            if marker.lower() in response_lower:
                log.warn("reflections", f"learn: шаблонный ответ LLM, пропуск ({marker})")
                return None

        # Парсинг (legacy fallback)
        knowledge = {}
        current_field = None
        buffer = []

        for line in validated_response.split("\n"):
            ls = line.strip()
            # Убираем маркдаун-форматирование заголовков: **НАЗВАНИЕ:** / ### НАЗВАНИЕ: / # НАЗВАНИЕ:
            ls_clean = re.sub(r'^[#*_\s]*', '', ls).strip()
            ls_clean = re.sub(r'\*+$', '', ls_clean).strip()
            upper = ls_clean.upper()

            # Маппинг заголовков → поля (English primary, Russian fallback)
            field_map = {
                "TITLE:": "title",
                "НАЗВАНИЕ:": "title",
                "CATEGORY:": "category",
                "КАТЕГОРИЯ:": "category",
                "CONTENT:": "content",
                "СОДЕРЖАНИЕ:": "content",
                "SUMMARY:": "summary",
                "РЕЗЮМЕ:": "summary",
                "KEY_POINTS:": "key_points",
                "ТЕЗИСЫ:": "key_points",
                "QUALITY:": "quality",
                "КАЧЕСТВО:": "quality",
                "APPLICATION:": "application",
                "ПРИМЕНЕНИЕ:": "application",
            }
            matched_field = None
            for header, field_name in field_map.items():
                if upper.startswith(header):
                    matched_field = field_name
                    break

            if matched_field:
                if current_field and buffer:
                    knowledge[current_field] = "\n".join(buffer).strip()
                current_field = matched_field
                val = ls_clean.split(":", 1)[1].strip() if ":" in ls_clean else ""
                # Убираем остаточное маркдаун-оформление из значения
                val = re.sub(r'^[*_]+|[*_]+$', '', val).strip()
                buffer = [val] if val else []
            elif current_field and ls:
                buffer.append(ls)

        if current_field and buffer:
            knowledge[current_field] = "\n".join(buffer).strip()

        # Debug: логируем распознанные поля
        parsed_fields = {k: len(str(v)) for k, v in knowledge.items()}
        log.action("reflections", f"learn parse: {parsed_fields}")

        if not knowledge.get("title") or not knowledge.get("summary"):
            # Попробуем fallback: может LLM ответил текстом без маркеров
            if not knowledge.get("title") and not knowledge.get("summary"):
                # Весь ответ — сплошной текст? Используем первую строку как title
                lines = [line.strip() for line in validated_response.split("\n") if line.strip()]
                if len(lines) >= 3:
                    knowledge["title"] = lines[0][:120]
                    knowledge["summary"] = " ".join(lines[1:4])[:500]
                    knowledge["content"] = validated_response[:3000]
                    log.action("reflections", "learn: fallback — взяли текст как есть")
                else:
                    log.warn("reflections", f"learn: пустые обязательные поля — пропуск (parsed: {parsed_fields})")
                    return None
            elif not knowledge.get("title"):
                knowledge["title"] = knowledge.get("summary", "")[:80]
            elif not knowledge.get("summary"):
                knowledge["summary"] = knowledge.get("content", knowledge.get("title", ""))[:300]

        # Если нет СОДЕРЖАНИЕ — собрать из того, что есть
        content_text = knowledge.get("content", "")
        if len(content_text) < 100:
            # Попробуем собрать content из summary + key_points + application
            parts = []
            if knowledge.get("summary"):
                parts.append(knowledge["summary"])
            if knowledge.get("key_points"):
                parts.append(knowledge["key_points"])
            if knowledge.get("application"):
                parts.append(knowledge["application"])
            combined = "\n\n".join(parts)
            if len(combined) > len(content_text):
                knowledge["content"] = combined
                content_text = combined

        summary = knowledge.get("summary", "")
        if len(summary) < 30:
            log.warn("reflections", f"learn: резюме слишком короткое ({len(summary)} символов) — пропуск")
            return None

        # Проверка summary на шаблоны
        summary_lower = summary.lower()
        for marker in _SUMMARY_TEMPLATE_MARKERS:
            if marker.lower() in summary_lower:
                log.warn("reflections", f"learn: шаблонное резюме — пропуск ({marker})")
                return None

        # Нормализация категории
        cat = knowledge.get("category", "").lower().strip()
        if cat not in _VALID_CATEGORIES:
            # Попытка частичного совпадения
            matched = False
            for valid in _VALID_CATEGORIES:
                if valid in knowledge.get("category", "").lower():
                    cat = valid
                    matched = True
                    break
            if not matched:
                # Синонимы для расширенных категорий
                _LEARN_SYNONYMS = {
                    "web": "веб", "database": "базы_данных", "db": "базы_данных",
                    "security": "безопасность", "automation": "автоматизация",
                    "productivity": "продуктивность", "algorithm": "алгоритмы",
                    "architecture": "архитектура", "pattern": "паттерны",
                    "patterns": "паттерны", "testing": "тестирование",
                    "tools": "инструменты", "network": "сети", "networking": "сети",
                    "machine learning": "ml", "deep learning": "ml",
                }
                raw_lower = knowledge.get("category", "").lower().strip()
                cat = _LEARN_SYNONYMS.get(raw_lower, "другое")
                if cat not in _VALID_CATEGORIES:
                    cat = "другое"
        knowledge["category"] = cat

        # Нормализация качества
        q = knowledge.get("quality", "").lower().strip()
        if "high" in q or "высок" in q:
            knowledge["quality"] = "high"
        elif "low" in q or "низк" in q:
            knowledge["quality"] = "low"
        else:
            knowledge["quality"] = "medium"

        _safe_print(f"  \033[90m   📋 [{knowledge['quality']}] {knowledge.get('title', '')[:60]}\033[0m")
        return knowledge

    def _learn_save(self, topic: str, articles: list, knowledge: dict):
        """Сохранить знание в knowledge_base."""
        em = getattr(self, '_entity_manager', None)
        if not em:
            knowledge["_saved_id"] = None
            return

        try:
            title = knowledge.get("title", topic[:80])
            if not isinstance(title, str):
                title = str(title)[:120]

            content_text = knowledge.get("content", "")
            summary_text = knowledge.get("summary", "")
            # description = первые 300 символов содержания
            description = content_text[:300] if content_text else summary_text[:300]

            data = {
                "topic": topic,
                "source_url": articles[0]["url"] if articles else "",
                "source_title": articles[0].get("title", "") if articles else "",
                "content": content_text,
                "summary": summary_text,
                "key_points": knowledge.get("key_points", ""),
                "category": knowledge.get("category", ""),
                "quality": knowledge.get("quality", "medium"),
                "application": knowledge.get("application", ""),
            }
            entry = em.add_entry(
                LEARN_ENTITY_TYPE,
                title=title,
                description=description,
                data=data,
            )
            saved_id = entry.get("id")
            knowledge["_saved_id"] = saved_id
            log.ok("reflections", f"Знание сохранено: id={saved_id}, topic={topic}")

            # Добавить инсайт в журнал
            if hasattr(self, '_introspection') and self._introspection:
                try:
                    self._introspection.self_insight_add(
                        f"📚 Новое знание [{knowledge['quality']}]: "
                        f"{knowledge.get('title', topic)} — "
                        f"{knowledge.get('summary', '')[:200]}"
                    )
                except Exception:
                    pass

        except Exception as e:
            log.warn("reflections", f"Не удалось сохранить знание: {e}")
            knowledge["_saved_id"] = None
