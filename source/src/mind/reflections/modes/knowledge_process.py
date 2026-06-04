"""
knowledge_process.py — обработка знаний и инсайтов: категоризация, дедупликация, очистка.

Запускается периодически (каждые N циклов) и делает:
1. Категоризация записей knowledge_base без категории / с неточной категорией
2. Поиск и удаление дубликатов + низкокачественных записей
3. Обработка инсайтов из журнала: категоризация, дедупликация, очистка
"""

import re
from typing import Optional

from logger import log, _safe_print
from ..constants import MODE_KNOWLEDGE_PROCESS, CHAIN_BALANCER
from .learn import LEARN_ENTITY_TYPE
from action_executor import execute_action
from action_context import ActionContext


# Расширенные категории знаний (shared with learn.py)
KNOWLEDGE_CATEGORIES = {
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

# Категории инсайтов
INSIGHT_CATEGORIES = {
    "архитектура", "ux", "надёжность", "производительность",
    "безопасность", "инструменты", "плагины", "паттерны",
    "саморазвитие", "ошибки", "задачи", "рефлексии",
    "знания", "навыки", "общее",
}

# Маркеры бесполезных знаний
_USELESS_MARKERS = [
    "не удалось получить",
    "article title",
    "placeholder",
    "lorem ipsum",
    "test entry",
    "краткое описание",
    "article summary",
    "summary of article",
    "[title]",
    "[summary]",
]


class KnowledgeProcessMixin:
    """Mixin: обработка знаний и инсайтов — категоризация, дедупликация, очистка."""

    def _do_knowledge_process(self):
        """Основная точка входа: обработка знаний и инсайтов."""
        if self._interrupted():
            return

        self._active = True
        self._current_mode = MODE_KNOWLEDGE_PROCESS

        _safe_print(f"\n  \033[90m{'─' * 50}\033[0m")
        _safe_print("  \033[35m🧠 Knowledge and insights processing\033[0m")
        log.action("reflections", "Knowledge and insights processing")

        feed_entry = self._push_feed(
            "knowledge_process_live",
            "🧠 Knowledge and insights processing",
            "Analyzing knowledge base and insights journal...",
            {"status": "processing"},
            source="knowledge_engine",
            chain=CHAIN_BALANCER,
        )
        feed_eid = feed_entry["id"] if feed_entry else None

        results = []

        try:
            # ── Фаза 1: Очистка мусорных знаний ──
            cleaned = self._kp_cleanup_garbage()
            if cleaned:
                results.append(cleaned)

            if self._interrupted():
                return

            # ── Фаза 2: Дедупликация знаний (семантическая) ──
            deduped = self._kp_deduplicate_knowledge()
            if deduped:
                results.append(deduped)

            if self._interrupted():
                return

            # ── Фаза 3: Категоризация знаний без категории ──
            categorized = self._kp_categorize_knowledge()
            if categorized:
                results.append(categorized)

            if self._interrupted():
                return

            # ── Фаза 4: Обработка инсайтов ──
            insight_result = self._kp_process_insights()
            if insight_result:
                results.append(insight_result)

            # ── Итоговый отчёт ──
            report = "\n".join(results) if results else "Ничего не требует обработки."
            _safe_print(f"  \033[32m✅ {report}\033[0m")
            log.ok("reflections", f"knowledge_process: {report}")

            if feed_eid:
                self._update_feed(feed_eid,
                    type="knowledge_process_done",
                    title="🧠 Обработка знаний завершена",
                    body=report,
                    data={"status": "done"})

            self._push_activity("knowledge_process_done", report)

        except Exception as e:
            _safe_print(f"  \033[91m❌ Ошибка обработки знаний: {e}\033[0m")
            log.warn("reflections", f"knowledge_process error: {e}")
            if feed_eid:
                self._update_feed(feed_eid,
                    type="knowledge_process_done",
                    title="🧠 Обработка знаний: ошибка",
                    body=f"❌ {e}",
                    data={"status": "error", "error": str(e)[:200]})
        finally:
            _safe_print(f"  \033[90m{'─' * 50}\033[0m\n")
            self._active = False
            self._current_mode = None

    # ═══════════════════════════════════════════
    #  Фаза 1: Очистка мусорных знаний
    # ═══════════════════════════════════════════

    def _kp_cleanup_garbage(self) -> Optional[str]:
        """Удалить записи с мусорными маркерами и слишком короткие."""
        em = getattr(self, '_entity_manager', None)
        if not em or not em.has_type(LEARN_ENTITY_TYPE):
            return None

        try:
            # Загружаем порциями по 200, чтобы не держать всё в RAM
            all_entries = em.list_entries(LEARN_ENTITY_TYPE, fields=["*"],
                                          limit=200, sort_by="created_at", sort_order="asc")
            entries = all_entries.get("entries", all_entries.get("items", []))
        except Exception:
            return None

        if not entries:
            return None

        garbage_ids = []
        for entry in entries:
            eid = entry.get("id")
            data = entry.get("data", {})
            title = entry.get("title", "")
            summary = data.get("summary", "")
            content = data.get("content", "")
            quality = data.get("quality", "")

            # Проверка на мусорные маркеры
            check_text = f"{title} {summary} {content}".lower()
            is_garbage = False
            for marker in _USELESS_MARKERS:
                if marker in check_text:
                    is_garbage = True
                    break

            # Слишком короткий контент
            if not is_garbage and len(content) < 50 and len(summary) < 30:
                is_garbage = True

            # Низкое качество с пустым контентом
            if not is_garbage and quality == "low" and len(content) < 200:
                is_garbage = True

            if is_garbage:
                garbage_ids.append(eid)

        if not garbage_ids:
            return None

        removed = 0
        for gid in garbage_ids[:20]:  # Максимум 20 за раз
            try:
                em.remove_entry(LEARN_ENTITY_TYPE, gid)
                removed += 1
            except Exception:
                pass

        msg = f"🗑 Удалено {removed} мусорных знаний"
        _safe_print(f"  \033[93m{msg}\033[0m")
        log.ok("reflections", msg)
        return msg

    # ═══════════════════════════════════════════
    #  Фаза 2: Дедупликация знаний (семантическая)
    # ═══════════════════════════════════════════

    def _kp_deduplicate_knowledge(self) -> Optional[str]:
        """Найти семантически дублирующиеся знания через VectorStore.

        Инкрементальный подход: проверяем только последние 50 записей
        (новые с прошлого цикла), а не всю базу. O(batch) вместо O(N²).
        """
        em = getattr(self, '_entity_manager', None)
        vs = getattr(self._tools_manager, 'vector_store', None) if self._tools_manager else None
        if not em or not vs or not vs.ready or not em.has_type(LEARN_ENTITY_TYPE):
            return None

        try:
            # Берём только последние 50 записей — новые с прошлого цикла
            all_entries = em.list_entries(LEARN_ENTITY_TYPE, fields=["*"],
                                          sort_by="created_at", sort_order="desc",
                                          limit=50)
            entries = all_entries.get("entries", all_entries.get("items", []))
        except Exception:
            return None

        if len(entries) < 2:
            return None

        # Для каждой записи ищем очень похожие (score > 0.85)
        seen_ids = set()
        remove_ids = []

        for entry in entries:
            eid = entry.get("id")
            if eid in seen_ids or eid in remove_ids:
                continue
            seen_ids.add(eid)

            title = entry.get("title", "")
            summary = entry.get("data", {}).get("summary", "")
            query = f"{title} {summary}"[:200]
            if len(query) < 15:
                continue

            try:
                result = vs.recall(query, top_k=5, min_score=0.85,
                                   type_filter=LEARN_ENTITY_TYPE)
                if not result.get("success"):
                    continue

                for match in result.get("results", []):
                    match_id = match.get("entry_id")
                    if match_id and match_id != eid and match_id not in seen_ids:
                        # Убираем более новую (или более короткую) запись
                        match_entry = None
                        for e in entries:
                            if e.get("id") == match_id:
                                match_entry = e
                                break
                        if match_entry:
                            my_len = len(entry.get("data", {}).get("content", ""))
                            their_len = len(match_entry.get("data", {}).get("content", ""))
                            # Удаляем ту, что короче
                            if their_len < my_len:
                                remove_ids.append(match_id)
                            else:
                                remove_ids.append(eid)
                            seen_ids.add(match_id)
            except Exception:
                continue

            if self._interrupted():
                break

        if not remove_ids:
            return None

        removed = 0
        for rid in remove_ids[:10]:  # Максимум 10 за раз
            try:
                em.remove_entry(LEARN_ENTITY_TYPE, rid)
                removed += 1
            except Exception:
                pass

        msg = f"🔄 Удалено {removed} дубликатов знаний"
        _safe_print(f"  \033[93m{msg}\033[0m")
        log.ok("reflections", msg)
        return msg

    # ═══════════════════════════════════════════
    #  Фаза 3: Категоризация знаний без категории
    # ═══════════════════════════════════════════

    def _kp_categorize_knowledge(self) -> Optional[str]:
        """Категоризировать записи knowledge_base без категории через LLM."""
        em = getattr(self, '_entity_manager', None)
        if not em or not em.has_type(LEARN_ENTITY_TYPE):
            return None

        try:
            # FTS-поиск по категории "другое" + загрузка последних 100 записей для проверки
            all_entries = em.list_entries(LEARN_ENTITY_TYPE, fields=["*"],
                                          limit=100, sort_by="created_at", sort_order="desc")
            entries = all_entries.get("entries", all_entries.get("items", []))
        except Exception:
            return None

        # Найти записи без категории или с категорией "другое"/"?"
        uncategorized = []
        for entry in entries:
            cat = entry.get("data", {}).get("category", "")
            if not cat or cat in ("?", "другое", "unknown", "general"):
                uncategorized.append(entry)

        if not uncategorized:
            return None

        # Берём до 10 записей для категоризации
        batch = uncategorized[:10]

        entries_text = ""
        for entry in batch:
            eid = entry.get("id")
            title = entry.get("title", "")[:80]
            summary = entry.get("data", {}).get("summary", "")[:150]
            entries_text += f"  #{eid} | {title} | {summary}\n"

        categories_list = ", ".join(sorted(KNOWLEDGE_CATEGORIES))
        prompt = (
            f"Categorize knowledge base entries.\n\n"
            f"Allowed categories: {categories_list}\n\n"
            f"Entries:\n{entries_text}\n"
            f"For each entry specify:\n"
            f"#ID: category\n\n"
            f"Example:\n"
            f"#1: python\n"
            f"#2: architecture\n"
        )
        system = "You categorize knowledge base entries. Answer briefly: #ID: category"
        self._set_llm_context(system, prompt)

        try:
            ctx = ActionContext(
                system_prompt=system,
                user_prompt=prompt,
            )
            exec_result = execute_action(
                None, env=self, context=ctx,
                max_retries=0, log_prefix="knowledge")

            if exec_result.cancelled or not exec_result.response:
                return None

            response = exec_result.response

            # Парсим: #ID: категория
            updated = 0
            for line in response.split("\n"):
                m = re.match(r'#?(\d+)\s*:\s*(.+)', line.strip())
                if m:
                    eid = int(m.group(1))
                    cat = m.group(2).strip().lower().rstrip(".")
                    # Нормализация
                    cat = self._kp_normalize_category(cat, KNOWLEDGE_CATEGORIES)
                    if cat and cat != "другое":
                        try:
                            em.update_entry(LEARN_ENTITY_TYPE, eid, data={"category": cat})
                            updated += 1
                        except Exception:
                            pass

            if updated:
                msg = f"📂 Categorized {updated} knowledge entries"
                _safe_print(f"  \033[36m{msg}\033[0m")
                log.ok("reflections", msg)
                return msg
        except Exception as e:
            log.warn("reflections", f"knowledge categorize error: {e}")

        return None

    # ═══════════════════════════════════════════
    #  Фаза 4: Обработка инсайтов
    # ═══════════════════════════════════════════

    def _kp_process_insights(self) -> Optional[str]:
        """Обработать инсайты из журнала: дедупликация + очистка бесполезных."""
        intro = getattr(self, '_introspection', None)
        if not intro:
            return None

        entries = intro._journal.get("entries", [])
        insights = [e for e in entries if e.get("category") == "insight"]

        if len(insights) < 5:
            return None

        # ── Поиск дубликатов (по текстовому сходству) ──
        seen_texts = {}
        remove_indices = []
        for i, ins in enumerate(insights):
            text = ins.get("text", "").strip().lower()[:200]
            if not text or len(text) < 15:
                # Слишком короткий инсайт — удалить
                remove_indices.append(i)
                continue

            # Примитивная дедупликация: если текст начинается так же
            key = text[:80]
            if key in seen_texts:
                # Удаляем более старый (сохраняем новый)
                remove_indices.append(seen_texts[key])
                seen_texts[key] = i
            else:
                seen_texts[key] = i

        # ── Удаление мусорных инсайтов ──
        _garbage_patterns = [
            "новое знание", "📚 новое знание",
            "diagnostics:", "здоровье:",
            "test probe",
        ]
        for i, ins in enumerate(insights):
            if i in remove_indices:
                continue
            text = ins.get("text", "").strip().lower()
            for pat in _garbage_patterns:
                if text.startswith(pat):
                    remove_indices.append(i)
                    break

        if not remove_indices:
            # ── Категоризация инсайтов без категории ──
            uncategorized = []
            for ins in insights:
                extra = ins.get("extra", {})
                cat = extra.get("category", "general")
                if cat in ("general", ""):
                    uncategorized.append(ins)

            if uncategorized:
                categorized = self._kp_categorize_insights(uncategorized)
                if categorized:
                    return categorized
            return None

        # Удаляем из журнала (по индексам в обратном порядке)
        # Нужно пересчитать индексы в полном массиве entries
        insight_indices_in_journal = []
        ins_idx = 0
        for j, e in enumerate(entries):
            if e.get("category") == "insight":
                if ins_idx in remove_indices:
                    insight_indices_in_journal.append(j)
                ins_idx += 1

        removed = 0
        for idx in sorted(insight_indices_in_journal, reverse=True):
            try:
                entries.pop(idx)
                removed += 1
            except IndexError:
                pass

        if removed:
            intro._save_journal()
            msg = f"💡 Очищено {removed} дублей/мусорных инсайтов"
            _safe_print(f"  \033[93m{msg}\033[0m")
            log.ok("reflections", msg)
            return msg

        return None

    def _kp_categorize_insights(self, uncategorized: list) -> Optional[str]:
        """Категоризировать инсайты через LLM."""
        if not uncategorized:
            return None

        batch = uncategorized[:15]
        entries_text = ""
        for i, ins in enumerate(batch):
            text = ins.get("text", "")[:120]
            entries_text += f"  {i + 1}. {text}\n"

        categories_list = ", ".join(sorted(INSIGHT_CATEGORIES))
        prompt = (
            f"Categorize insights.\n\n"
            f"Allowed categories: {categories_list}\n\n"
            f"Insights:\n{entries_text}\n"
            f"For each one specify:\n"
            f"N: category\n"
        )
        system = "You categorize insights. Answer briefly: N: category"
        self._set_llm_context(system, prompt)

        try:
            ctx = ActionContext(
                system_prompt=system,
                user_prompt=prompt,
            )
            exec_result = execute_action(
                None, env=self, context=ctx,
                max_retries=0, log_prefix="knowledge")

            if exec_result.cancelled or not exec_result.response:
                return None

            response = exec_result.response

            updated = 0
            for line in response.split("\n"):
                m = re.match(r'(\d+)\s*[:.]\s*(.+)', line.strip())
                if m:
                    idx = int(m.group(1)) - 1
                    cat = m.group(2).strip().lower().rstrip(".")
                    cat = self._kp_normalize_category(cat, INSIGHT_CATEGORIES)
                    if 0 <= idx < len(batch) and cat and cat != "общее":
                        batch[idx].setdefault("extra", {})["category"] = cat
                        updated += 1

            if updated:
                intro = getattr(self, '_introspection', None)
                if intro:
                    intro._save_journal()
                msg = f"💡 Categorized {updated} insights"
                _safe_print(f"  \033[36m{msg}\033[0m")
                log.ok("reflections", msg)
                return msg
        except Exception as e:
            log.warn("reflections", f"insight categorize error: {e}")

        return None

    # ═══════════════════════════════════════════
    #  Утилиты
    # ═══════════════════════════════════════════

    @staticmethod
    def _kp_normalize_category(raw: str, valid_set: set) -> str:
        """Нормализовать категорию к ближайшей из допустимых."""
        raw = raw.strip().lower().rstrip(".")
        if raw in valid_set:
            return raw

        # Частичное совпадение
        for valid in valid_set:
            if valid in raw or raw in valid:
                return valid

        # Маппинг синонимов
        _SYNONYMS = {
            "web": "веб", "database": "базы_данных", "db": "базы_данных",
            "security": "безопасность", "automation": "автоматизация",
            "productivity": "продуктивность", "algorithm": "алгоритмы",
            "architecture": "архитектура", "pattern": "паттерны",
            "patterns": "паттерны", "testing": "тестирование",
            "tools": "инструменты", "frontend": "frontend",
            "backend": "backend", "machine learning": "ml",
            "deep learning": "ml", "neural": "ml",
            "self": "саморазвитие", "self-improvement": "саморазвитие",
            "errors": "ошибки", "bugs": "ошибки",
            "tasks": "задачи", "reflection": "рефлексии",
            "knowledge": "знания", "skill": "навыки", "skills": "навыки",
        }
        if raw in _SYNONYMS and _SYNONYMS[raw] in valid_set:
            return _SYNONYMS[raw]

        return list(valid_set)[-1]  # fallback to last (alphabetically)
