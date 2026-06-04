"""
base.py — базовые утилиты, константы и helper-методы режимов фонового цикла.

Содержит:
- Модульные константы (промпт-шаблоны, стоп-слова, паттерны заголовков)
- Утилитарные функции (_validate_title, _make_title)
- BaseMixin с методами: строители контекста, дедупликация, анализ качества
"""

import re
import requests

from logger import log
from ..constants import REFLECTION_CATEGORIES


# ─── Промпт-шаблоны (используются одним режимом каждый) ───

REBALANCE_PROMPT_TEMPLATE = (
    "You are the queue balancer of Koan AI consciousness.\n"
    "Review the current queue state and adjust weights/order.\n\n"
    "CURRENT WEIGHTS:\n{weights}\n\n"
    "QUEUE ORDER: {queue_order}\n\n"
    "STATE:\n"
    "- Tasks pending: {tasks_pending}\n"
    "- Tasks in_progress: {tasks_in_progress}\n"
    "- Tasks done: {tasks_done}\n"
    "- Tasks failed: {tasks_failed}\n"
    "- Reviews pending: {reviews_pending}\n"
    "- Contexts in queue: {contexts_pending}\n"
    "- Total reflections: {reflections_total}\n"
    "- Consecutive reflections: {consecutive_reflects}\n"
    "- Cycles since start: {cycle_counter}\n"
    "- Items dispatched: {dispatch_counter}\n\n"
    "RULES:\n"
    "- Many reviews queued → increase review weight, put review first in order\n"
    "- Many tasks queued → increase task weight, decrease reflect\n"
    "- Too many reflections being created → decrease reflect to 0.10-0.15\n"
    "- Few tasks and reviews → can increase reflect\n"
    "- Many unprocessed contexts → increase context_process to 0.15-0.20\n"
    "- Few/no contexts → decrease context_process to 0.05\n"
    "- Sum of weights MUST = 1.00\n"
    "- Housekeep and audit always 0.05 each\n\n"
    "IMPORTANT: Do NOT explain your reasoning. Output ONLY these 3 lines:\n"
    "WEIGHTS: reflect=X.XX task=X.XX review=X.XX context_process=X.XX housekeep=0.05 audit=0.05\n"
    "ORDER: mode1, mode2, mode3, mode4, mode5, mode6\n"
    "REASON: one sentence\n"
    "/no_think\n"
)

HOUSEKEEP_PROMPT_TEMPLATE = (
    "Find duplicates in the task list. Remove similar ones, keep the best.\n"
    "Do NOT remove unique tasks. If unsure — keep. If no duplicates — REMOVE: none\n"
    "Only consider IDs that appear in TASKS below. Do NOT invent IDs.\n\n"
    "TASKS:\n{tasks}\n\n"
    "Answer with EXACTLY two lines, no thinking, no explanations:\n"
    "REMOVE: #ID1, #ID2 (or 'none')\n"
    "REASON: one short sentence\n"
    "/no_think\n"
)

# ─── Стоп-слова для дедупликации задач (не несут смысла) ───
DEDUP_STOP_WORDS = frozenset({
    "с", "и", "в", "на", "для", "по", "из", "от", "к", "об", "при",
    "а", "но", "или", "не", "что", "как", "это", "то", "же",
    "создать", "модуль", "добавить", "реализовать", "написать",
    "систему", "функцию", "возможность", "поддержку", "обработки",
    # Доменные слова Koan — слишком общие, вызывают ложные дубликаты
    "koan", "плагин", "плагина", "плагинов", "плагины",
    "инструмент", "инструмента", "инструментов", "инструменты",
    "система", "системы", "данные", "данных",
    "задача", "задачи", "задач", "сущность", "сущности", "сущностей",
    "контекст", "контекста", "контекстов",
    "файл", "файла", "файлов", "код", "кода",
    "можно", "нужно", "стоит", "может", "могут", "будет",
    "использовать", "улучшить", "оптимизировать", "проверить",
    "новый", "новые", "новых", "текущий", "текущей",
    "работа", "работы", "процесс", "процесса",
    "анализ", "анализа", "обработка", "обработку",
    "более", "также", "через", "когда", "если", "уже", "ещё", "еще",
    "один", "два", "все", "всех", "каждый", "каждой", "другой", "других",
    "plugin", "tool", "entity", "task", "review", "file", "data",
})


# Паттерны мусорных заголовков, которые модель генерирует вместо осмысленных названий
_TITLE_JUNK_PATTERNS = [
    re.compile(r'<\d[\-–]\d\s*(?:sentences?|слов|предложени)', re.I),  # <2-5 sentences>
    re.compile(r'^\s*\.{1,3}\s*$'),                                       # ., .., ...
    re.compile(r'^[\s.\-–—…*#_<>]+$'),                                     # чистая пунктуация
    re.compile(r'(?:Make sure|Talk about|Check that|Let me|I need to)', re.I),  # English meta
    re.compile(r'(?:Adaptive|Quick|Refactor|Implement|Consider)\s', re.I),    # English task-like
    re.compile(r'^(?:Title|Name|Thought|Category|Evaluation)\s*:', re.I),     # leaked field labels
    re.compile(r'(?:sentences?|words?)\s*[)>]', re.I),                        # ... sentences)
]


def _validate_title(text: str, fallback: str = "") -> str:
    """Проверить что заголовок осмысленный (bilingual: EN + RU).

    Отклоняет:
    - Пустые, точки, пунктуацию
    - Менее 3 букв
    - Шаблонные мета-инструкции (<2-5 sentences>, Make sure, etc.)
    """
    fb = fallback or "Без названия"
    if not text:
        return fb
    t = text.strip().replace("\n", " ").replace("\r", "")
    # Мусорные паттерны
    for pat in _TITLE_JUNK_PATTERNS:
        if pat.search(t):
            return fb
    # Слишком короткий (менее 3 настоящих букв)
    letters = re.findall(r'[a-zA-Zа-яА-ЯёЁ]', t)
    if len(letters) < 3:
        return fb
    return t


def _make_title(text: str, fallback: str = "") -> str:
    """Сформировать краткое название из длинного текста.

    Если текст уже короткий (<=120) — вернуть как есть.
    Иначе — взять первое предложение. Если и оно длинное — обрезать по слову.
    Всегда возвращает осмысленный заголовок.
    """
    t = _validate_title(text, fallback)
    if t == (fallback or "Без названия"):
        return t
    # Убираем переносы строк
    t = t.replace("\n", " ").replace("\r", "").strip()
    if len(t) <= 120:
        return t
    # Берём первое предложение
    for sep in ('. ', '! ', '? ', '。'):
        pos = t.find(sep)
        if 10 < pos <= 200:
            return t[:pos + 1]
    # Обрезаем по последнему пробелу до 120 символов
    space = t.rfind(' ', 0, 120)
    if space > 30:
        return t[:space] + '…'
    return t[:120] + '…'


class BaseMixin:
    """Mixin: базовые утилиты, строители контекста и дедупликация.

    Определяет общие class-level константы и вспомогательные методы,
    используемые всеми режимами фонового цикла.
    """

    REVIEW_TIMEOUT = 120          # Таймаут LLM для ревью (сек)
    MAX_UNREVIEWED_REFLECTIONS = 10  # Не создавать новые пока столько не отревьюшены
    DEDUP_RECENT_WINDOW = 30      # Сколько последних рефлексий проверять на дубликат
    DEDUP_THRESHOLD = 0.65        # Порог word-overlap для дубликата

    # ═══════════════════════════════════════════
    #  LLM context tracking
    # ═══════════════════════════════════════════

    def _set_llm_context(self, system_prompt: str = "",
                         user_prompt: str = "", *,
                         kind: str = "text", **extra):
        """Записать промпт в debug-файл last_prompt_bg.txt для инспекции.

        Phase 3: ранее выставлял sticky-поле `_last_llm_context`, которое
        читал `_push_feed`. Теперь данные промптов (sizes, full_prompt)
        идут в entity llm_actions через ActionRunner. Здесь остался
        только дамп в файл для разработческой отладки.

        kind: "text" — текстовый вызов; "vision" — vision LLM.
        """
        full = system_prompt
        if user_prompt:
            full = f"{system_prompt}\n\n=== USER PROMPT ===\n{user_prompt}"

        # Write to debug file for inspection
        try:
            import os
            logs_dir = os.path.join(self.workspace, "_logs")
            os.makedirs(logs_dir, exist_ok=True)
            with open(os.path.join(logs_dir, "last_prompt_bg.txt"),
                      "w", encoding="utf-8") as f:
                f.write("# Background agent prompt\n")
                f.write(f"# Mode: {getattr(self, '_current_mode', '?')}\n")
                f.write(f"# Kind: {kind}\n")
                f.write(f"# System prompt: {len(system_prompt)} chars\n")
                f.write(f"# User prompt: {len(user_prompt)} chars\n")
                f.write(f"# Total: {len(full)} chars\n\n")
                f.write(full)
        except Exception:
            pass

    # ═══════════════════════════════════════════
    #  Prompt builders
    # ═══════════════════════════════════════════

    def _get_context_hint(self) -> str:
        if self._context_fn:
            try:
                ctx = self._context_fn()
                if ctx:
                    return (f"\nCurrent user context: {ctx}\n"
                            f"You may consider this in your reflections.\n")
            except Exception:
                pass
        return ""

    def _get_activity_context(self) -> str:
        """Получить сводку активности пользователя для включения в промпт."""
        if self._activity_monitor and self._activity_monitor.is_running:
            try:
                digest = self._activity_monitor.get_digest()
                if digest and "Нет данных" not in digest:
                    return (
                        f"\n📊 {digest}\n"
                        f"Consider user activity in your reflections. "
                        f"You can offer help if you see the user "
                        f"is working on something specific.\n"
                    )
            except Exception:
                pass
        return ""

    def _build_tasks_context(self) -> str:
        """Собрать полный контекст задач: активные, выполненные, проваленные."""
        if not self._task_stack:
            return ""

        parts = []
        all_pending = self._task_stack.list_tasks(status="pending")
        all_in_progress = self._task_stack.list_tasks(status="in_progress")
        all_active = all_pending + all_in_progress

        if all_active:
            parts.append(f"\n⚠ CURRENT TASKS IN STACK ({len(all_active)} active):")
            for t in all_active:
                status_icon = '🔄' if t['status'] == 'in_progress' else '⏳'
                title = t.get('title', '')[:80]
                parts.append(f"  {status_icon} #{t['id']} [{t.get('source','?')}] {title}")
                desc = t.get('description', '')
                if desc and desc != title:
                    parts.append(f"     → {desc[:120]}")
            parts.append(
                "\n🚫 STRICTLY FORBIDDEN to create a task if a similar one already exists above! "
                "Check every task before creating a new one.\n"
                "If your idea is already covered by an existing task — write TASK: none"
            )

        # Недавно выполненные — с результатами
        done_tasks = self._task_stack.list_tasks(status="done")
        if done_tasks:
            recent_done = done_tasks[-5:]
            parts.append(f"\nRecently completed ({len(done_tasks)} total):")
            for t in recent_done:
                title = t.get('title', '')[:60]
                result = t.get('result', '')
                parts.append(f"  ✅ #{t['id']} {title}")
                if result:
                    result_short = result.strip().replace('\n', ' ')[:150]
                    parts.append(f"     Result: {result_short}")
            parts.append("Do not create tasks that are already completed!")

        # Проваленные — с причинами ошибок
        failed_tasks = self._task_stack.list_tasks(status="failed")
        if failed_tasks:
            recent_failed = failed_tasks[-5:]
            parts.append(f"\n❌ FAILURES ({len(failed_tasks)} total):")
            for t in recent_failed:
                title = t.get('title', '')[:60]
                error = t.get('error', 'reason not specified')
                parts.append(f"  ❌ #{t['id']} {title}")
                error_short = error.strip().replace('\n', ' ')[:150]
                parts.append(f"     Error: {error_short}")
            # Подсчитываем топ провальных тем
            topic_counts = {}
            for t in failed_tasks:
                for word in re.findall(r'[a-z_]{4,}', t.get('title', '').lower()):
                    if word not in ('создать', 'модуль', 'новый', 'плагин', 'обновить'):
                        topic_counts[word] = topic_counts.get(word, 0) + 1
            hot_topics = sorted(topic_counts.items(), key=lambda x: -x[1])[:5]
            if hot_topics:
                topics_str = ', '.join(f'{w}({n})' for w, n in hot_topics)
                parts.append(f"  🔥 Hot failing topics: {topics_str}")
            parts.append(
                "\n🚫 STRICTLY FORBIDDEN to create tasks on topics that have failed multiple times! "
                "If a topic failed 3+ times — FORGET it and think about SOMETHING ELSE. "
                "Suggest something COMPLETELY NEW, unrelated to session_*, dependency_*, event_router*."
            )

        if not parts:
            parts.append("\n📋 Task stack is empty. No active, completed, or failed tasks.")

        return "\n".join(parts) + "\n"

    def _build_tools_health_context(self) -> str:
        """Quick health check of key subsystems."""
        if not self._tools_manager:
            return ""

        parts = []

        # Ollama check
        try:
            resp = requests.get(f"{self._ollama_url}/api/tags", timeout=3)
            if resp.status_code == 200:
                models = [m.get("name", "?") for m in resp.json().get("models", [])]
                has_current = any(self._ollama_model in m for m in models)
                if not has_current:
                    parts.append(f"⚠️ Model '{self._ollama_model}' not in Ollama: {', '.join(models[:5])}")
            else:
                parts.append(f"❌ Ollama: HTTP {resp.status_code}")
        except Exception:
            parts.append("❌ Ollama: unavailable")

        # Disk check
        try:
            import shutil
            usage = shutil.disk_usage(self._tools_manager.workspace)
            free_gb = usage.free / (1024 ** 3)
            if free_gb < 2:
                parts.append(f"⚠️ Low disk: {free_gb:.1f} GB free")
        except Exception:
            pass

        return ("\n".join(parts) + "\n") if parts else ""

    def _build_insights_context(self) -> str:
        """Recent insights for reflection context (compact)."""
        if not self._tools_manager:
            return ""
        try:
            result = self._tools_manager.introspection.list_insights(last_n=5)
            items = result.get("insights", [])
            if not items:
                return ""
            lines = ["RECENT INSIGHTS:"]
            for it in items[-5:]:
                text = it.get("text", "")[:100]
                cat = it.get("extra", {}).get("category", "")
                lines.append(f"  [{cat}] {text}")
            return "\n".join(lines) + "\n"
        except Exception:
            return ""

    # Max entries to show inline title index for (larger → use RAG)
    _INDEX_INLINE_MAX = 10

    def _build_existing_resources_context(self) -> str:
        """Compact map of existing resources: entity types, entry counts, plugins.

        Skips empty types. For types with >_INDEX_INLINE_MAX entries shows
        only count (RAG is used separately to surface relevant items).
        """
        if not self._tools_manager:
            return ""

        parts = ["\nRESOURCES (do NOT create duplicates):"]

        # ── 1. Dynamic entity types with entry counts + compact title indices ──
        try:
            em = self._tools_manager.entity_manager
            dynamic_types = em.get_dynamic_types()
            if dynamic_types:
                indexed_type_ids = set()
                try:
                    for td in em._registry.with_index_in_prompt():
                        indexed_type_ids.add(td.type_id)
                except Exception:
                    pass

                for tid in dynamic_types:
                    tdef = em.get_type(tid)
                    if not tdef:
                        continue
                    try:
                        count = em._db.count_entries(tid)
                    except Exception:
                        count = 0
                    if count == 0:
                        continue  # skip empty types
                    icon = tdef.get("icon", "📦")
                    title = tdef.get("title", tid)
                    parts.append(f"  {icon} {title} ({tid}): {count} entries")

                    # Title index only for small strategic types
                    if tid in indexed_type_ids and 0 < count <= self._INDEX_INLINE_MAX:
                        try:
                            result = em.list_entries(tid, limit=self._INDEX_INLINE_MAX,
                                                     sort_by="id", sort_order="asc")
                            items = result.get("items", [])
                            if items:
                                titles = [f"#{it['id']} {it['title']}" for it in items if it.get("title")]
                                if titles:
                                    parts.append(f"     Index: {' | '.join(titles)}")
                        except Exception:
                            pass
        except Exception:
            pass

        # ── 2. Plugins ──
        try:
            pl = self._tools_manager.plugin_loader
            plugin_names = pl.names
            if plugin_names:
                parts.append(f"  🔌 Plugins: {', '.join(plugin_names)}")
        except Exception:
            pass

        return "\n".join(parts) + "\n"

    def _build_rag_knowledge_context(self, topic: str) -> str:
        """RAG-based knowledge context: retrieve relevant KB entries for the topic.

        Instead of dumping all knowledge_base titles into the prompt,
        uses vector search to find 3-5 most relevant entries and shows
        title + short preview for each.
        """
        if not self._tools_manager:
            return ""
        vs = getattr(self._tools_manager, 'vector_store', None)
        if not vs or not vs.ready:
            return ""

        parts = []
        try:
            # Knowledge base
            kb_result = vs.recall(topic, top_k=5, min_score=0.25,
                                  type_filter="knowledge_base")
            kb_items = kb_result.get("results", []) if kb_result.get("success") else []

            # Failure lessons (relevant to topic)
            fl_result = vs.recall(topic, top_k=2, min_score=0.35,
                                  type_filter="failure_lessons")
            fl_items = fl_result.get("results", []) if fl_result.get("success") else []

            if kb_items:
                parts.append("\n📚 RELEVANT KNOWLEDGE (by topic):")
                for item in kb_items:
                    title = item.get("title", "")[:100]
                    score = int(item.get("score", 0) * 100)
                    preview = (item.get("content", "")
                               or item.get("description", "")
                               or item.get("text_preview", ""))[:200]
                    parts.append(f"  📖 {title} ({score}%)")
                    if preview:
                        parts.append(f"     {preview}")

            if fl_items:
                parts.append("  ⚠️ Relevant failure lessons:")
                for item in fl_items:
                    title = item.get("title", "")[:100]
                    parts.append(f"    ⚠️ {title}")

            if parts:
                parts.append("  → Use this knowledge, avoid known failures.\n")
        except Exception:
            pass

        return "\n".join(parts) if parts else ""

    def _build_task_intelligence_context(self, task_desc: str) -> str:
        """Собрать контекст задачного интеллекта: скиллы, недавние действия, знания по теме.

        Пять блоков:
        0) Текущие темы — активные теги из ленты (что сейчас происходит)
        1) Подходящие скиллы — паттерны решения похожих задач
        2) Недавние действия — что Koan делал в последних задачах
        3) Знания по теме — релевантные записи из knowledge_base и insights
        4) Релевантные инсайты из журнала
        """
        parts = []

        # ── 0. Текущие темы (из тегов ленты) ──
        feed = getattr(self, '_feed', None)
        if feed:
            try:
                topic_ctx = feed.get_topic_context(limit=50)
                if topic_ctx:
                    parts.append(f"🏷️ CURRENT TOPICS: {topic_ctx}")
                    parts.append("")
            except Exception:
                pass

        # ── 1. Подходящие скиллы ──
        sm = getattr(self, '_skill_manager', None)
        if sm:
            try:
                matched = sm.match_skills(task_desc, top_n=3)
                # Отфильтруем fallback-скиллы с низким скором
                useful = [s for s in matched
                          if s.get("data", {}).get("skill_type") != "execute"
                          or s.get("data", {}).get("uses", 0) > 2]
                if useful:
                    parts.append("🎯 MATCHING SKILLS (solution patterns):")
                    for s in useful:
                        sd = s.get("data", {})
                        title = s.get("title", "?")
                        stype = sd.get("skill_type", "?")
                        uses = sd.get("uses", 0)
                        successes = sd.get("successes", 0)
                        rate = f"{successes}/{uses}" if uses else "—"
                        plan_tpl = sd.get("plan_template", "")
                        tools_hint = sd.get("tools_hint", "")
                        parts.append(f"  • {title} [{stype}] (success: {rate})")
                        if plan_tpl:
                            parts.append(f"    Template: {plan_tpl[:200]}")
                        if tools_hint:
                            # tools_hint — строка "tool1, tool2, ..." или список
                            if isinstance(tools_hint, list):
                                tools_hint = ", ".join(tools_hint[:8])
                            parts.append(f"    Tools: {tools_hint}")
                    parts.append("")
            except Exception:
                pass

        # ── 2. Недавние действия (цепочки задач) ──
        feed = getattr(self, '_feed', None)
        if feed:
            try:
                recent_tasks = feed.get_recent_tasks(limit=5)
                if recent_tasks:
                    parts.append("📋 RECENT ACTIONS (latest tasks):")
                    for rt in recent_tasks:
                        etype = rt.get("type", "")
                        title = rt.get("title", "")[:80]
                        ts = rt.get("time", "")
                        status_icon = {"task_reviewing": "✅", "task_failed": "❌",
                                       "task_aborted": "⚠️"}.get(etype, "•")
                        body_preview = rt.get("body", "")[:150]
                        parts.append(f"  {status_icon} [{ts}] {title}")
                        if body_preview:
                            parts.append(f"    {body_preview}")
                    parts.append("  → Consider previous experience, do not repeat mistakes.\n")
            except Exception:
                pass

        # ── 3. Знания по теме (knowledge_base + insights) ──
        vs = None
        if self._tools_manager:
            vs = getattr(self._tools_manager, 'vector_store', None)
        if vs and vs.ready:
            try:
                # Knowledge base
                kb_result = vs.recall(task_desc, top_k=5, min_score=0.30,
                                      type_filter="knowledge_base")
                kb_items = kb_result.get("results", []) if kb_result.get("success") else []

                # Insights из интроспекции
                insight_result = vs.recall(task_desc, top_k=2, min_score=0.35,
                                           type_filter="reflections")
                insight_items = insight_result.get("results", []) if insight_result.get("success") else []

                # Failure lessons
                lesson_result = vs.recall(task_desc, top_k=2, min_score=0.40,
                                          type_filter="failure_lessons")
                lesson_items = lesson_result.get("results", []) if lesson_result.get("success") else []

                all_knowledge = kb_items + insight_items + lesson_items
                if all_knowledge:
                    # Группировка знаний по категориям
                    by_category = {}
                    for item in all_knowledge:
                        cat = item.get("data", {}).get("category", "") or item.get("type", "other")
                        by_category.setdefault(cat, []).append(item)

                    parts.append("📚 TOPIC KNOWLEDGE (by categories):")
                    for cat, items in by_category.items():
                        cat_label = {"knowledge_base": "📖 Knowledge", "reflections": "💡 Reflections",
                                     "failure_lessons": "⚠️ Errors"}.get(cat, f"📂 {cat}")
                        parts.append(f"  {cat_label}:")
                        for item in items:
                            itype = item.get("type", "")
                            title = item.get("title", "")[:100]
                            score = int(item.get("score", 0) * 100)
                            content = (item.get("content", "")
                                       or item.get("description", "")
                                       or item.get("text_preview", ""))[:250]
                            label = {"knowledge_base": "📖", "reflections": "💡",
                                     "failure_lessons": "⚠️"}.get(itype, "📌")
                            parts.append(f"    {label} {title} ({score}%)")
                            if content:
                                parts.append(f"      {content}")
                    parts.append("  → Use this knowledge for planning and execution.\n")
            except Exception:
                pass

        # ── 4. Инсайты из журнала (самонаблюдение) ──
        intro = getattr(self, '_introspection', None)
        if intro:
            try:
                recent_insights = intro.list_insights(last_n=5)
                relevant = []
                task_lower = task_desc.lower()
                for ins in recent_insights:
                    text = ins.get("text", "")
                    # Простая релевантность: совпадение слов
                    words = set(task_lower.split())
                    ins_words = set(text.lower().split())
                    overlap = words & ins_words
                    if len(overlap) >= 2 or any(w in text.lower() for w in words if len(w) > 4):
                        relevant.append(ins)
                if relevant:
                    parts.append("💡 RELEVANT INSIGHTS:")
                    for ins in relevant[:3]:
                        cat = ins.get("extra", {}).get("category", "")
                        text = ins.get("text", "")[:200]
                        cat_tag = f" [{cat}]" if cat else ""
                        parts.append(f"  • {text}{cat_tag}")
                    parts.append("")
            except Exception:
                pass

        if not parts:
            return ""

        return "\n🧠 TASK INTELLIGENCE:\n" + "\n".join(parts) + "\n"

    def _build_reflection_prompt(self, topic: str) -> str:
        """Промпт для размышления с возможностью порождения задач."""
        recent = ""
        if self._entity_manager:
            try:
                data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
                if data:
                    items = data.get("entries", [])
                    if items:
                        # Показываем ВСЕ названия сгруппированные по категориям (до 50)
                        by_cat = {}
                        for it in items[-50:]:
                            cat = it.get("data", {}).get("category", "other")
                            title = it.get("title", "")[:80]
                            if title:
                                by_cat.setdefault(cat, []).append(title)

                        parts = ["\nYour past reflections (DO NOT REPEAT these topics! Come up with something NEW):"]
                        for cat, titles in by_cat.items():
                            parts.append(f"  [{cat}] ({len(titles)} items):")
                            for t in titles[-5:]:  # последние 5 в каждой категории
                                parts.append(f"    - {t}")
                            if len(titles) > 5:
                                parts.append(f"    ... and {len(titles) - 5} more")
                        parts.append(
                            f"\nTotal reflections: {len(items)}. Find a NEW angle that hasn't been explored!\n"
                        )
                        recent = "\n".join(parts)
            except Exception:
                pass

        tasks_info = self._build_tasks_context()
        tools_hint = self._build_tools_health_context()
        ctx_hint = self._get_context_hint()
        activity_hint = self._get_activity_context()
        resources_hint = self._build_existing_resources_context()
        insights_hint = self._build_insights_context()
        knowledge_hint = self._build_rag_knowledge_context(topic)

        return (
            f"{topic}\n\n"
            f"{recent}{tasks_info}{tools_hint}{resources_hint}{knowledge_hint}{insights_hint}{ctx_hint}{activity_hint}"
            f"Write ONE specific reflection — tied to user's REALITY.\n"
            f"FOCUS: user resources, their activity, routine automation, tool creation.\n"
            f"DO NOT PHILOSOPHIZE abstractly. Every thought should lead to ACTION.\n\n"
            f"Response format STRICTLY:\n"
            f"CATEGORY: one word from: {', '.join(REFLECTION_CATEGORIES)}\n"
            f"TITLE: brief title (3-8 words). Example: 'Automating email checks via API'. NO period.\n"
            f"THOUGHT: your reflection, 2-5 sentences\n"
            f"RATING: important / normal / minor\n"
            f"TASK: concrete action starting with a verb, executable with tools. "
            f"Example: 'Create a plugin for monitoring new emails via IMAP'. "
            f"A reflection WITHOUT a task = waste of resources. If no action — write none\n"
        )

    # ═══════════════════════════════════════════
    #  Счётчики и catch-up ревью
    # ═══════════════════════════════════════════

    def _count_unreviewed_reflections(self) -> int:
        """Подсчитать размышления со статусом pending_review."""
        if not self._entity_manager:
            return 0
        try:
            data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
            if not data:
                return 0
            entries = data.get("entries", [])
            return sum(1 for e in entries
                       if e.get("data", {}).get("review_status") == "pending_review")
        except Exception:
            return 0

    def _catch_up_unreviewed_reflections(self, limit: int = 3) -> int:
        """Создать ревью для старых неотревьюшенных размышлений.

        Возвращает количество созданных ревью.
        """
        if not self._entity_manager or not self._review_manager:
            return 0
        try:
            data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
            if not data:
                return 0
            entries = data.get("entries", [])
            # Только оригинальные (не continuations) — continuation_of == None
            unreviewed = [e for e in entries
                          if e.get("data", {}).get("review_status") == "pending_review"
                          and not e.get("data", {}).get("continuation_of")]
            if not unreviewed:
                return 0

            # Проверяем, какие уже имеют ревью в очереди
            pending_reviews = self._review_manager.list_pending_reviews(
                review_type="reflection_review").get("items", [])
            already_queued = {r.get("target_id") for r in pending_reviews}

            created = 0
            for entry in unreviewed[:limit]:
                entry_id = entry.get("id")
                if entry_id in already_queued:
                    continue
                title = entry.get("title", f"Размышление #{entry_id}")
                thought = entry.get("description", "")
                edata = entry.get("data", {})
                category = edata.get("category", "?")
                quality = edata.get("quality", "normal")
                task_text = edata.get("proposed_task", "")

                review_extra = {
                    "quality": quality,
                    "category": category,
                    "context_ref": f"reflection#{entry_id}",
                }
                if task_text:
                    review_extra["proposed_task"] = task_text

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
                created += 1
                log.ok("reflections",
                    f"Догоняющее ревью для #{entry_id}: {title[:50]}")
            return created
        except Exception as e:
            log.warn("reflections", f"Ошибка создания догоняющих ревью: {e}")
            return 0

    # ═══════════════════════════════════════════
    #  Дедупликация задач и рефлексий
    # ═══════════════════════════════════════════

    def _is_duplicate_task(self, new_title: str) -> bool:
        """Проверить схожесть новой задачи с существующими (word-overlap).
        Проверяет pending, done И failed — чтобы не повторять провальные темы.
        """
        if not self._task_stack:
            return False

        def _words(text: str) -> set:
            raw = set(re.findall(r"[а-яёa-z0-9_]+", text.lower()))
            return raw - DEDUP_STOP_WORDS

        new_words = _words(new_title)
        if len(new_words) < 2:
            return False

        all_tasks = (
            self._task_stack.list_tasks(status="pending") +
            self._task_stack.list_tasks(status="done") +
            self._task_stack.list_tasks(status="failed")
        )
        for t in all_tasks:
            existing_words = _words(t.get("title", ""))
            if not existing_words:
                continue
            overlap = len(new_words & existing_words)
            min_len = min(len(new_words), len(existing_words))
            if min_len > 0 and overlap / min_len >= 0.65:
                return True
        return False

    def _is_topic_exhausted(self, task_text: str) -> bool:
        """Проверить, не провалилось ли слишком много задач на похожую тему."""
        if not self._task_stack:
            return False

        def _keywords(text: str) -> set:
            raw = set(re.findall(r"[а-яёa-z0-9_]+", text.lower()))
            return raw - DEDUP_STOP_WORDS

        new_kw = _keywords(task_text)
        if len(new_kw) < 2:
            return False

        failed_tasks = self._task_stack.list_tasks(status="failed")
        similar_failures = 0
        for t in failed_tasks:
            existing_kw = _keywords(t.get("title", ""))
            if not existing_kw:
                continue
            overlap = len(new_kw & existing_kw)
            min_len = min(len(new_kw), len(existing_kw))
            if min_len > 0 and overlap / min_len >= 0.40:
                similar_failures += 1

        return similar_failures >= self.MAX_TOPIC_FAILURES

    def _is_similar_to_recent_reflections(self, thought: str, title: str = None, exclude_id=None) -> bool:
        """Проверить тематическое сходство с последними N рефлексиями.

        Сравнивает ТОЛЬКО заголовки (title vs title) чтобы избежать ложных
        срабатываний на общих доменных словах в описаниях.
        Если заголовок не указан — сравнивает первые 120 символов текста.
        """
        if not self._entity_manager:
            return False

        def _words(text: str) -> set:
            raw = set(re.findall(r"[а-яёa-z0-9_]+", text.lower()))
            return raw - DEDUP_STOP_WORDS

        # Сравниваем по заголовку, а не по полному тексту
        new_text = title or thought[:120]
        new_words = _words(new_text)
        if len(new_words) < 3:
            return False

        try:
            data = self._entity_manager._load_data(self.ENTITY_TYPE_ID)
            if not data:
                return False
            entries = data.get("entries", [])
            for entry in entries[-self.DEDUP_RECENT_WINDOW:]:
                if exclude_id is not None and entry.get("id") == exclude_id:
                    continue
                # Сравниваем заголовок с заголовком
                existing_text = entry.get('title', '')
                existing_words = _words(existing_text)
                if not existing_words or len(existing_words) < 3:
                    continue
                overlap = len(new_words & existing_words)
                min_len = min(len(new_words), len(existing_words))
                if min_len > 0 and overlap / min_len >= self.DEDUP_THRESHOLD:
                    log.action("reflections",
                        f"Дубликат: overlap={overlap}/{min_len} "
                        f"({overlap/min_len:.0%}) с '{entry.get('title', '')[:40]}'")
                    return True
        except Exception:
            pass
        return False

    def _get_continuation_depth(self, entry_id) -> int:
        """Определить глубину цепочки продолжений для размышления.

        Проходит по ссылкам continuation_of в данных записей, считая уровни.
        Возвращает 0 для оригинальных размышлений, 1 для первого продолжения и т.д.
        Ограничен 10 итерациями для защиты от зацикливания.
        """
        if not self._entity_manager or not entry_id:
            return 0
        depth = 0
        current_id = entry_id
        visited = set()
        try:
            for _ in range(10):  # Защита от бесконечного цикла
                if current_id in visited:
                    break
                visited.add(current_id)
                entry = self._entity_manager.get_entry(self.ENTITY_TYPE_ID, current_id)
                if not entry:
                    break
                parent_id = entry.get("data", {}).get("continuation_of")
                if not parent_id:
                    break
                depth += 1
                current_id = parent_id
        except Exception:
            pass
        return depth

    def _adjust_quality(self, quality: str) -> str:
        """Автокоррекция качества: не всё может быть important.

        Если модель помечает всё подряд как important — автоматически
        понижаем часть до normal, чтобы сохранить дифференциацию.
        Правило: максимум 3 подряд important, потом принудительно normal.
        """
        # Инициализируем счётчик если нет
        if not hasattr(self, '_consecutive_important'):
            self._consecutive_important = 0

        if quality == "important":
            self._consecutive_important += 1
            if self._consecutive_important > 3:
                log.action("reflections",
                    f"Автопонижение quality: important → normal "
                    f"(серия {self._consecutive_important})")
                return "normal"
        else:
            self._consecutive_important = 0

        return quality
