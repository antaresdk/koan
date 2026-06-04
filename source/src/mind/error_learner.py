"""
ErrorLearner — обучение на ошибках tool calling (п.2.5).

Компоненты:
  record_tool_error()      — записывает ошибку с контекстом в failure_lessons
  get_relevant_lessons()   — достаёт похожие ошибки из VectorStore
  get_few_shot_examples()  — форматирует уроки как few-shot примеры для промпта
  analyze_patterns()       — LLM-анализ накопленных паттернов ошибок

Интеграция:
  - dispatcher.py → record_tool_error() при каждой ошибке инструмента
  - reflections/agent.py → get_relevant_lessons() заменяет hardcoded hints
  - gui_server.py + reflections/agent.py → get_few_shot_examples() в system prompt
  - consciousness.py → wire() при инициализации
"""

import time
import threading
from typing import Dict, Any, Optional, List

from logger import log


# ─── Константы ───

MAX_LESSONS = 500           # Максимум записей failure_lessons (ротация)
MAX_ERROR_LEN = 500         # Обрезка текста ошибки
MAX_ARGS_LEN = 300          # Обрезка аргументов
MIN_ERROR_INTERVAL = 5.0    # Минимальный интервал между одинаковыми ошибками (сек)
FEW_SHOT_TOP_K = 3          # Кол-во few-shot примеров в промпте
FEW_SHOT_MIN_SCORE = 0.35   # Минимальная релевантность для few-shot
PATTERN_MIN_COUNT = 3       # Минимум повторений для паттерна


class ErrorLearner:
    """Обучение на ошибках: запись, анализ, few-shot инъекция."""

    def __init__(self, entity_manager=None):
        self._em = entity_manager
        self._vs = None          # VectorStore (опционально)
        self._lock = threading.Lock()
        self._recent: Dict[str, float] = {}  # дедупликация: "tool:error_hash" → timestamp

    def wire(self, *, entity_manager=None, vector_store=None):
        """Подключить зависимости."""
        if entity_manager:
            self._em = entity_manager
        if vector_store:
            self._vs = vector_store
        self._ensure_entity_type()

    def _ensure_entity_type(self):
        """Убедиться что тип failure_lessons существует с правильной схоанй."""
        if not self._em:
            return
        types = self._em.list_types(include_builtin=False)
        existing = {t["type"] for t in (types if isinstance(types, list) else types.get("types", []))}
        if "failure_lessons" not in existing:
            self._em.create_type(
                "failure_lessons",
                title="Failure Lessons",
                description="Уроки из ошибок tool calling: контекст, паттерны, решения",
                icon="❌",
                schema={
                    "tool": "имя инструмента",
                    "error": "текст ошибки",
                    "args_summary": "краткое описание аргументов",
                    "task_context": "контекст задачи при которой произошла ошибка",
                    "resolution": "что помогло исправить (заполняется позже)",
                    "frequency": "количество повторений",
                },
            )
            log.ok("error_learner", "Создан тип failure_lessons")

    # ─── Запись ошибок ───

    def record_tool_error(
        self,
        tool_name: str,
        args: Dict[str, Any],
        error: str,
        task_context: str = "",
    ) -> Optional[Dict]:
        """Записать ошибку tool calling с контекстом.

        Args:
            tool_name: имя инструмента
            args: аргументы вызова
            error: текст ошибки
            task_context: описание задачи, при которой произошла ошибка

        Returns:
            Запись или None если дубликат / нет entity_manager
        """
        if not self._em:
            return None

        # Дедупликация — не записываем идентичные ошибки чаще чем раз в MIN_ERROR_INTERVAL
        error_key = f"{tool_name}:{error[:100]}"
        now = time.time()
        with self._lock:
            last = self._recent.get(error_key, 0)
            if now - last < MIN_ERROR_INTERVAL:
                return None
            self._recent[error_key] = now

        # Обрезка
        error_text = error[:MAX_ERROR_LEN]
        args_summary = ", ".join(
            f"{k}={str(v)[:50]}" for k, v in args.items()
        )[:MAX_ARGS_LEN]

        # Проверяем есть ли уже похожая запись — инкрементируем frequency
        existing = self._find_similar_lesson(tool_name, error_text)
        if existing:
            entry_id = existing.get("id")
            freq = existing.get("data", {}).get("frequency", 1)
            try:
                # Если запись была битая (data пустой из-за old bug), восстанавливаем все поля
                existing_data = existing.get("data", {})
                merged = {
                    "tool": existing_data.get("tool") or tool_name,
                    "error": existing_data.get("error") or error_text,
                    "resolution": existing_data.get("resolution", ""),
                    "frequency": freq + 1,
                    "args_summary": args_summary,
                    "task_context": task_context[:200] if task_context else "",
                }
                # Если title тоже был битый (dict), восстанавливаем
                existing_title = existing.get("title", "")
                new_title = f"{tool_name}: {error_text[:80]}" if not isinstance(existing_title, str) else existing_title
                self._em.update_entry("failure_lessons", entry_id, title=new_title, data=merged)
                return existing
            except Exception:
                pass

        # Новая запись
        title = f"{tool_name}: {error_text[:80]}"
        try:
            result = self._em.add_entry(
                "failure_lessons",
                title,
                data={
                    "tool": tool_name,
                    "error": error_text,
                    "args_summary": args_summary,
                    "task_context": task_context[:200] if task_context else "",
                    "resolution": "",
                    "frequency": 1,
                },
            )
            self._rotate_if_needed()
            return result
        except Exception as e:
            log.warn("error_learner", f"Ошибка записи: {e}")
            return None

    def record_resolution(self, tool_name: str, error_prefix: str, resolution: str):
        """Записать решение для ошибки (вызывается когда LLM успешно справился после ошибки).

        Args:
            tool_name: имя инструмента
            error_prefix: начало текста ошибки (для поиска)
            resolution: описание что помогло
        """
        if not self._em:
            return
        lesson = self._find_similar_lesson(tool_name, error_prefix)
        if lesson and not lesson.get("data", {}).get("resolution"):
            try:
                self._em.update_entry("failure_lessons", lesson["id"], data={
                    **lesson.get("data", {}),
                    "resolution": resolution[:300],
                })
            except Exception:
                pass

    # ─── Получение уроков ───

    def get_relevant_lessons(
        self,
        tool_name: str = "",
        error_text: str = "",
        task_context: str = "",
        top_k: int = FEW_SHOT_TOP_K,
    ) -> List[Dict]:
        """Получить релевантные уроки из ошибок.

        Стратегия: VectorStore (семантический поиск) → fallback на текстовый поиск.
        """
        query = f"{tool_name} {error_text} {task_context}".strip()
        if not query:
            return []

        # Попытка через VectorStore (семантический поиск)
        if self._vs and self._vs.ready:
            try:
                result = self._vs.recall(
                    query,
                    top_k=top_k,
                    min_score=FEW_SHOT_MIN_SCORE,
                    type_filter="failure_lessons",
                )
                if result.get("success") and result.get("results"):
                    return result["results"]
            except Exception:
                pass

        # Fallback: текстовый поиск через EntityManager
        if self._em:
            try:
                search_q = tool_name or error_text[:50] or task_context[:50]
                result = self._em.search_entries("failure_lessons", search_q, limit=top_k)
                return result.get("results", [])
            except Exception:
                pass

        return []

    def get_recent_lessons(self, mode: str = "", limit: int = 5) -> List[Dict]:
        """Return the most recent failure lessons.

        Mode filtering is best-effort only. Older lessons do not store an
        explicit mode, so we prefer records whose task_context mentions the
        requested mode and otherwise fall back to the newest lessons globally.
        """
        if not self._em or limit <= 0:
            return []

        try:
            result = self._em.list_entries(
                "failure_lessons",
                limit=max(limit * 4, limit),
                sort_by="updated_at",
                sort_order="desc",
                fields=["*"],
            )
        except Exception:
            return []

        items = result.get("items", []) if isinstance(result, dict) else []
        if not items:
            return []

        mode_name = str(mode or "").strip().lower()
        if not mode_name:
            return items[:limit]

        matched = []
        fallback = []
        for item in items:
            if not isinstance(item, dict):
                continue
            data = item.get("data", {})
            if not isinstance(data, dict):
                fallback.append(item)
                continue
            task_context = str(data.get("task_context", "")).lower()
            if mode_name in task_context:
                matched.append(item)
            else:
                fallback.append(item)

        ordered = matched + fallback
        return ordered[:limit]

    def get_few_shot_examples(
        self,
        task_desc: str = "",
        tool_name: str = "",
        top_k: int = FEW_SHOT_TOP_K,
    ) -> str:
        """Сформировать few-shot блок для инъекции в system prompt.

        Returns:
            Markdown-текст с уроками или пустая строка.
        """
        lessons = self.get_relevant_lessons(
            tool_name=tool_name,
            task_context=task_desc,
            top_k=top_k,
        )
        if not lessons:
            return ""

        lines = ["== УРОКИ ИЗ ПРОШЛЫХ ОШИБОК =="]
        for i, lesson in enumerate(lessons, 1):
            data = lesson.get("data", {})
            if isinstance(data, str):
                continue
            tool = data.get("tool", "?")
            error = data.get("error", "?")[:120]
            resolution = data.get("resolution", "")
            freq = data.get("frequency", 1)

            lines.append(f"❌ [{tool}] ошибка ({freq}×): {error}")
            if resolution:
                lines.append(f"   ✅ Решение: {resolution}")

        if len(lines) <= 1:
            return ""

        lines.append("== КОНЕЦ УРОКОВ ==")
        return "\n".join(lines)

    def get_dynamic_hint(
        self,
        tool_name: str,
        args: Dict,
        error: str,
    ) -> str:
        """Динамическая подсказка при ошибке инструмента (заменяет/дополняет hardcoded hints).

        Returns:
            Текст подсказки или пустая строка.
        """
        lessons = self.get_relevant_lessons(
            tool_name=tool_name,
            error_text=error,
            top_k=2,
        )
        if not lessons:
            return ""

        hints = []
        for lesson in lessons:
            data = lesson.get("data", {})
            if isinstance(data, str):
                continue
            resolution = data.get("resolution", "")
            if resolution:
                hints.append(f"💡 Из прошлого опыта: {resolution}")
            else:
                freq = data.get("frequency", 1)
                if freq >= PATTERN_MIN_COUNT:
                    hints.append(
                        f"⚠ Эта ошибка повторялась {freq} раз. "
                        f"Попробуй другой подход."
                    )

        return "\n".join(hints)

    # ─── Анализ паттернов ───

    def get_error_stats(self) -> Dict[str, Any]:
        """Статистика ошибок для аудита."""
        if not self._em:
            return {"success": False, "error": "EntityManager не подключён"}

        try:
            result = self._em.list_entries(
                "failure_lessons",
                limit=MAX_LESSONS,
                sort_by="updated_at",
                sort_order="desc",
            )
            entries = result.get("items", [])
        except Exception:
            return {"success": True, "total": 0, "patterns": []}

        # Агрегация по инструментам
        tool_stats: Dict[str, Dict] = {}
        for entry in entries:
            data = entry.get("data", {})
            if isinstance(data, str):
                continue
            tool = data.get("tool", "unknown")
            freq = data.get("frequency", 1)
            has_resolution = bool(data.get("resolution"))

            if tool not in tool_stats:
                tool_stats[tool] = {"count": 0, "total_freq": 0, "resolved": 0}
            tool_stats[tool]["count"] += 1
            tool_stats[tool]["total_freq"] += freq
            if has_resolution:
                tool_stats[tool]["resolved"] += 1

        # Паттерны — инструменты с частыми ошибками
        patterns = sorted(
            [
                {"tool": t, **s}
                for t, s in tool_stats.items()
                if s["total_freq"] >= PATTERN_MIN_COUNT
            ],
            key=lambda x: x["total_freq"],
            reverse=True,
        )

        return {
            "success": True,
            "total": len(entries),
            "total_frequency": sum(
                e.get("data", {}).get("frequency", 1)
                for e in entries
                if isinstance(e.get("data"), dict)
            ),
            "tools_with_errors": len(tool_stats),
            "patterns": patterns[:10],
            "resolved_ratio": (
                sum(s["resolved"] for s in tool_stats.values()) /
                max(len(entries), 1)
            ),
        }

    # ─── Внутренние ───

    def _find_similar_lesson(self, tool_name: str, error_text: str) -> Optional[Dict]:
        """Найти существующую запись с похожей ошибкой для того же инструмента."""
        if not self._em:
            return None
        try:
            result = self._em.search_entries("failure_lessons", tool_name, limit=10)
            for entry in result.get("results", []):
                data = entry.get("data", {})
                if isinstance(data, str):
                    continue
                if data.get("tool") == tool_name:
                    existing_error = data.get("error", "")
                    # Считаем похожими если первые 80 символов совпадают
                    if existing_error[:80] == error_text[:80]:
                        return entry
        except Exception:
            pass
        return None

    def _rotate_if_needed(self):
        """Удалить старые записи если превышен лимит."""
        if not self._em:
            return
        try:
            result = self._em.list_entries(
                "failure_lessons",
                limit=1,
                sort_by="created_at",
                sort_order="asc",
            )
            total = result.get("total", 0)
            if total <= MAX_LESSONS:
                return

            # Удаляем самые старые с frequency=1 (одноразовые ошибки)
            old = self._em.list_entries(
                "failure_lessons",
                limit=total - MAX_LESSONS + 50,  # с запасом
                sort_by="created_at",
                sort_order="asc",
            )
            for entry in old.get("items", []):
                data = entry.get("data", {})
                if isinstance(data, dict) and data.get("frequency", 1) <= 1:
                    self._em.remove_entry("failure_lessons", entry["id"])
        except Exception:
            pass
