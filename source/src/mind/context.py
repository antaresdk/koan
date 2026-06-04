"""
Koan Context — Система контекста сознания.

Позволяет фокусировать сознание на конкретном проекте/области.
Иерархия: [проект] > [модуль] > [задача]
Сохраняет историю диалога и заметки между сессиями.

Пример:
    focus проекты              → koan[проекты]>
    focus GUI интерфейс        → koan[проекты > GUI интерфейс]>
    unfocus                    → koan[проекты]>
    unfocus                    → koan>
"""

import json
import os
import threading
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
from logger import log


class ContextManager:
    """Управление фокусом и контекстом сознания."""

    MAX_HISTORY = 50  # макс. сообщений в истории контекста

    def __init__(self, context_dir: Optional[str] = None):
        if context_dir:
            self.context_dir = Path(context_dir)
        else:
            # Fallback: рядом с exe/скриптом (только для тестов)
            # В продакшне всегда передавать workspace/_context
            self.context_dir = Path(__file__).parent / "context_store"
            log.warn("context", "context_dir не задан, используется локальный fallback")

        self.context_dir.mkdir(parents=True, exist_ok=True)

        # Текущий стек фокуса: ["проекты", "GUI интерфейс"]
        self.focus_stack: List[str] = []

        # Активная сессия
        self.session_id: Optional[str] = None

        self._lock = threading.Lock()

    # --- Фокус ---

    def focus(self, topic: str) -> Dict[str, Any]:
        """Войти в контекст (углубиться)."""
        self.focus_stack.append(topic)
        log.action("context", "Фокус", " > ".join(self.focus_stack))
        context_id = self._context_id()

        # Загрузить или создать файл контекста
        data = self._load_or_create(context_id, topic)

        # Записать событие входа
        data["sessions"].append({
            "action": "focus",
            "time": datetime.now().isoformat(),
            "path": list(self.focus_stack)
        })
        self._save(context_id, data)

        return {
            "path": list(self.focus_stack),
            "prompt_label": self._prompt_label(),
            "has_history": len(data.get("history", [])) > 0,
            "notes_count": len(data.get("notes", [])),
            "last_active": data.get("last_active", "никогда")
        }

    def unfocus(self) -> Dict[str, Any]:
        """Выйти из текущего контекста (подняться)."""
        if not self.focus_stack:
            return {"path": [], "prompt_label": "koan", "message": "Уже в корне"}

        removed = self.focus_stack.pop()
        log.action("context", "Унфокус", f"вышел из: {removed}")

        return {
            "path": list(self.focus_stack),
            "prompt_label": self._prompt_label(),
            "removed": removed
        }

    def get_focus(self) -> Dict[str, Any]:
        """Текущий фокус."""
        if not self.focus_stack:
            return {"path": [], "prompt_label": "koan", "active": False}

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        return {
            "path": list(self.focus_stack),
            "prompt_label": self._prompt_label(),
            "active": True,
            "notes_count": len(data.get("notes", [])),
            "history_count": len(data.get("history", [])),
            "last_active": data.get("last_active", "?")
        }

    # --- История ---

    def add_to_history(self, role: str, message: str):
        """Добавить сообщение в историю текущего контекста."""
        if not self.focus_stack:
            return

        log.data("context", f"история +{role}", message[:40])

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        data["history"].append({
            "role": role,  # "user" или "koan"
            "message": message[:2000],  # обрезаем длинные
            "time": datetime.now().isoformat()
        })

        # Ограничиваем размер
        if len(data["history"]) > self.MAX_HISTORY:
            data["history"] = data["history"][-self.MAX_HISTORY:]

        data["last_active"] = datetime.now().isoformat()
        self._save(context_id, data)

    def get_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Получить историю текущего контекста."""
        if not self.focus_stack:
            return []

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        return data.get("history", [])[-limit:]

    # --- Заметки ---

    def add_note(self, note: str):
        """Добавить заметку в текущий контекст."""
        if not self.focus_stack:
            return {"error": "Сначала выберите контекст: focus <тема>"}

        log.action("context", "Заметка", note[:50])

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        data["notes"].append({
            "text": note,
            "time": datetime.now().isoformat()
        })
        self._save(context_id, data)

        return {"success": True, "notes_count": len(data["notes"])}

    def get_notes(self) -> List[Dict[str, Any]]:
        """Получить заметки текущего контекста."""
        if not self.focus_stack:
            return []

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])
        return data.get("notes", [])

    # --- Для AI промптов ---

    def get_context_for_prompt(self) -> str:
        """Сформировать контекстный блок для системного промпта AI."""
        if not self.focus_stack:
            return ""

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        lines = [
            f"## Текущий контекст: {' > '.join(self.focus_stack)}",
            ""
        ]

        # Заметки
        notes = data.get("notes", [])
        if notes:
            lines.append("### Заметки:")
            for n in notes[-10:]:  # последние 10
                lines.append(f"- {n['text']}")
            lines.append("")

        # Последние сообщения (краткая история)
        history = data.get("history", [])
        if history:
            lines.append("### Недавняя история:")
            for h in history[-6:]:  # последние 6
                role_label = "Пользователь" if h["role"] == "user" else "Koan"
                msg = h["message"][:200]
                lines.append(f"[{role_label}]: {msg}")
            lines.append("")

        return "\n".join(lines)

    # --- Список контекстов ---

    def list_contexts(self) -> List[Dict[str, Any]]:
        """Список всех сохранённых контекстов."""
        contexts = []

        for filepath in sorted(self.context_dir.glob("*.json")):
            try:
                data = json.loads(filepath.read_text(encoding='utf-8'))
                contexts.append({
                    "id": filepath.stem,
                    "topic": data.get("topic", "?"),
                    "path": data.get("path", []),
                    "notes": len(data.get("notes", [])),
                    "history": len(data.get("history", [])),
                    "last_active": data.get("last_active", "?")
                })
            except (json.JSONDecodeError, KeyError):
                continue

        return contexts

    def get_context(self, context_id: str) -> Optional[Dict[str, Any]]:
        """Получить полные данные контекста по ID."""
        filepath = self.context_dir / f"{context_id}.json"
        if not filepath.exists():
            return None
        try:
            return json.loads(filepath.read_text(encoding='utf-8'))
        except (json.JSONDecodeError, OSError):
            return None

    def delete_context(self, context_id: str) -> Dict[str, Any]:
        """Удалить контекст."""
        filepath = self.context_dir / f"{context_id}.json"
        if filepath.exists():
            filepath.unlink()
            return {"success": True, "deleted": context_id}
        return {"success": False, "error": f"Не найдено: {context_id}"}

    # --- Вспоминание (recap) ---

    def recap(self) -> str:
        """Собрать сводку по текущему контексту для 'вспоминания'."""
        if not self.focus_stack:
            return "Контекст не выбран. Используйте: focus <тема>"

        context_id = self._context_id()
        data = self._load_or_create(context_id, self.focus_stack[-1])

        lines = [
            f"  Контекст: {' > '.join(self.focus_stack)}",
            f"  Последняя активность: {data.get('last_active', 'нет данных')}",
            ""
        ]

        notes = data.get("notes", [])
        if notes:
            lines.append(f"  Заметки ({len(notes)}):")
            for n in notes:
                lines.append(f"    • {n['text']}")
            lines.append("")

        history = data.get("history", [])
        if history:
            lines.append(f"  История ({len(history)} сообщений, последние):")
            for h in history[-8:]:
                role = "👤" if h["role"] == "user" else "🤖"
                msg = h["message"][:120]
                lines.append(f"    {role} {msg}")
            lines.append("")
        else:
            lines.append("  История пуста — это новый контекст.\n")

        return "\n".join(lines)

    # --- Поиск и автофокус ---

    def find_similar(self, query: str) -> List[Dict[str, Any]]:
        """Поиск контекстов, связанных с запросом по ключевым словам."""
        query_words = set(query.lower().split())
        # Убираем стоп-слова
        stop = {"и", "в", "на", "с", "для", "из", "по", "к", "от", "до", "а", "но",
                "что", "как", "это", "не", "да", "же", "ли", "бы", "так", "уже", "или",
                "создай", "сделай", "напиши", "мне", "нужно", "надо", "хочу",
                "create", "make", "build", "write", "the", "a", "to", "for", "with"}
        query_words = {w for w in query_words if w not in stop and len(w) > 2}

        if not query_words:
            return []

        results = []
        for filepath in self.context_dir.glob("*.json"):
            try:
                data = json.loads(filepath.read_text(encoding='utf-8'))
                topic = data.get("topic", "").lower()

                # Собираем весь текст контекста
                history_text = " ".join(
                    h.get("message", "")[:200] for h in data.get("history", [])[-10:]
                )
                notes_text = " ".join(n.get("text", "") for n in data.get("notes", []))
                all_text = f"{topic} {history_text} {notes_text}".lower()

                # Считаем совпадения
                score = sum(1 for w in query_words if w in all_text)

                if score > 0:
                    results.append({
                        "id": filepath.stem,
                        "topic": data.get("topic", "?"),
                        "score": score,
                        "last_active": data.get("last_active", "?"),
                        "notes_count": len(data.get("notes", [])),
                        "history_count": len(data.get("history", []))
                    })
            except (json.JSONDecodeError, KeyError):
                continue

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:5]

    def auto_focus_for_task(self, task: str) -> Dict[str, Any]:
        """Автоматически определить тему задачи и войти в контекст."""
        skip = {"создай", "сделай", "напиши", "создать", "сделать", "написать",
                "мне", "пожалуйста", "нужно", "надо", "хочу", "давай",
                "create", "make", "build", "write", "please", "need", "want", "let",
                "и", "в", "на", "с", "для", "из", "по", "к", "а", "но", "что", "как"}

        words = task.split()
        topic_words = [w for w in words if w.lower() not in skip and len(w) > 1][:4]
        topic = " ".join(topic_words) if topic_words else task[:30]

        log.action("context", "Автофокус", topic)
        return self.focus(topic)

    # --- Внутренние ---

    def _context_id(self) -> str:
        """ID контекста из стека фокуса."""
        parts = []
        for topic in self.focus_stack:
            slug = "".join(c if c.isalnum() or c == " " else "" for c in topic)
            slug = "_".join(slug.split()).lower()
            parts.append(slug)
        return ":::".join(parts)

    def _prompt_label(self) -> str:
        """Лейбл для промпта CLI."""
        if not self.focus_stack:
            return "koan"
        return "koan[" + " > ".join(self.focus_stack) + "]"

    def _load_or_create(self, context_id: str, topic: str) -> Dict[str, Any]:
        """Загрузить контекст или создать новый."""
        filepath = self.context_dir / f"{context_id}.json"

        if filepath.exists():
            try:
                return json.loads(filepath.read_text(encoding='utf-8'))
            except (json.JSONDecodeError, OSError):
                log.warn("context", f"Повреждённый файл контекста: {context_id}, создаю новый")

        return {
            "id": context_id,
            "topic": topic,
            "path": list(self.focus_stack),
            "created": datetime.now().isoformat(),
            "last_active": datetime.now().isoformat(),
            "history": [],
            "notes": [],
            "sessions": []
        }

    def _save(self, context_id: str, data: Dict[str, Any]):
        """Сохранить контекст в файл (атомарная запись)."""
        with self._lock:
            filepath = self.context_dir / f"{context_id}.json"
            tmp_path = filepath.with_suffix('.tmp')
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(str(tmp_path), str(filepath))
