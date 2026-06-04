"""
Koan Memory — Система памяти сознания.

Создаёт и управляет файлами памяти для сложных задач.
Когда задача слишком большая (>10 подзадач),
сознание записывает план и прогресс в файлы памяти.
"""

import json
import os
import threading
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
from logger import log


class Memory:
    """Файловая память сознания Koan."""

    MAX_MEMORIES = 200  # Максимум файлов памяти (ротация старых)

    def __init__(self, memory_dir: Optional[str] = None):
        if memory_dir:
            self.memory_dir = Path(memory_dir)
        else:
            # Fallback: рядом с exe/скриптом (только для тестов)
            # В продакшне всегда передавать workspace/_memory
            self.memory_dir = Path(__file__).parent / "memory_store"
            log.warn("memory", "memory_dir не задан, используется локальный fallback")

        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _generate_id(self, task: str) -> str:
        """Генерация ID файла памяти."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Берём первые 3 слова задачи
        words = "".join(c if c.isalnum() or c == " " else "" for c in task)
        slug = "_".join(words.split()[:3]).lower()
        return f"{timestamp}_{slug}"

    # --- Создание ---

    def create_task_memory(self, task: str, evaluation: Dict[str, Any],
                           subtasks: List[Dict[str, Any]]) -> str:
        """Создать файл памяти для сложной задачи."""
        log.action("memory", "Создание файла памяти", f"{len(subtasks)} подзадач")
        memory_id = self._generate_id(task)

        data = {
            "id": memory_id,
            "task": task,
            "created": datetime.now().isoformat(),
            "status": "planned",
            "evaluation": evaluation,
            "subtasks": subtasks,
            "progress": {st.get("id", i): "pending" for i, st in enumerate(subtasks, 1)},
            "notes": [],
            "context": {}
        }

        with self._lock:
            filepath = self.memory_dir / f"{memory_id}.json"
            tmp_path = filepath.with_suffix('.tmp')
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

        self._rotate_if_needed()
        log.ok("memory", f"Файл сохранён: {memory_id}")
        return memory_id

    # --- Чтение ---

    def load(self, memory_id: str) -> Dict[str, Any]:
        """Загрузить файл памяти."""
        log.action("memory", "Загрузка", memory_id)
        filepath = self.memory_dir / f"{memory_id}.json"

        if not filepath.exists():
            return {"error": f"Память не найдена: {memory_id}"}

        with self._lock:
            try:
                return json.loads(filepath.read_text(encoding='utf-8'))
            except (json.JSONDecodeError, OSError):
                log.warn("memory", f"Повреждённый файл памяти: {memory_id}")
                return {"error": f"Повреждённый файл памяти: {memory_id}"}

    def list_memories(self) -> List[Dict[str, Any]]:
        """Список всех файлов памяти."""
        memories = []

        for filepath in sorted(self.memory_dir.glob("*.json"), reverse=True):
            try:
                data = json.loads(filepath.read_text(encoding='utf-8'))
                progress = data.get("progress", {})
                total = len(progress)
                done = sum(1 for v in progress.values() if v == "done")

                memories.append({
                    "id": data.get("id", filepath.stem),
                    "task": data.get("task", "?"),
                    "status": data.get("status", "?"),
                    "created": data.get("created", "?"),
                    "progress": f"{done}/{total}",
                    "complexity": data.get("evaluation", {}).get("complexity", "?")
                })
            except (json.JSONDecodeError, KeyError):
                continue

        return memories

    # --- Обновление ---

    def update_progress(self, memory_id: str, subtask_id: int, status: str):
        """Обновить прогресс подзадачи."""
        log.action("memory", f"Прогресс [{subtask_id}]", status)
        data = self.load(memory_id)
        if "error" in data:
            return data

        data["progress"][str(subtask_id)] = status

        # Проверяем общий статус
        progress = data["progress"]
        if all(v == "done" for v in progress.values()):
            data["status"] = "completed"
        elif any(v == "done" for v in progress.values()):
            data["status"] = "in_progress"

        with self._lock:
            filepath = self.memory_dir / f"{memory_id}.json"
            tmp_path = filepath.with_suffix('.tmp')
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

    def add_note(self, memory_id: str, note: str):
        """Добавить заметку в память."""
        data = self.load(memory_id)
        if "error" in data:
            return data

        data["notes"].append({
            "time": datetime.now().isoformat(),
            "text": note
        })

        with self._lock:
            filepath = self.memory_dir / f"{memory_id}.json"
            tmp_path = filepath.with_suffix('.tmp')
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

    def save_context(self, memory_id: str, key: str, value: Any):
        """Сохранить произвольные данные в контекст памяти."""
        data = self.load(memory_id)
        if "error" in data:
            return data

        data["context"][key] = value

        with self._lock:
            filepath = self.memory_dir / f"{memory_id}.json"
            tmp_path = filepath.with_suffix('.tmp')
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(str(tmp_path), str(filepath))

    # --- Ротация ---

    def _rotate_if_needed(self):
        """Удалить старые файлы памяти если превышен MAX_MEMORIES."""
        files = sorted(self.memory_dir.glob("*.json"))
        if len(files) <= self.MAX_MEMORIES:
            return
        # Удаляем самые старые (сначала completed, потом остальные)
        to_remove = len(files) - self.MAX_MEMORIES
        removed = 0
        for fp in files:
            if removed >= to_remove:
                break
            try:
                data = json.loads(fp.read_text(encoding='utf-8'))
                if data.get("status") == "completed":
                    fp.unlink()
                    removed += 1
            except Exception:
                fp.unlink()
                removed += 1
        # Если completed не хватило — удаляем самые старые
        if removed < to_remove:
            remaining = sorted(self.memory_dir.glob("*.json"))
            for fp in remaining:
                if removed >= to_remove:
                    break
                try:
                    fp.unlink()
                    removed += 1
                except Exception:
                    pass
        if removed:
            log.ok("memory", f"Ротация: удалено {removed} старых файлов памяти")

    # --- Удаление ---

    def delete(self, memory_id: str) -> Dict[str, Any]:
        """Удалить файл памяти."""
        filepath = self.memory_dir / f"{memory_id}.json"

        if not filepath.exists():
            return {"success": False, "error": f"Не найдено: {memory_id}"}

        filepath.unlink()
        return {"success": True, "deleted": memory_id}

    def clear_completed(self) -> int:
        """Удалить все завершённые задачи из памяти."""
        count = 0
        for filepath in self.memory_dir.glob("*.json"):
            try:
                data = json.loads(filepath.read_text(encoding='utf-8'))
                if data.get("status") == "completed":
                    filepath.unlink()
                    count += 1
            except (json.JSONDecodeError, KeyError):
                continue
        return count

    # --- Поиск релевантных планов ---

    def find_relevant_plans(self, query: str, min_score: float = 0.3) -> List[Dict[str, Any]]:
        """Найти планы в памяти, релевантные запросу.

        Использует пересечение слов задачи и запроса для оценки релевантности.
        Возвращает список планов, отсортированный по релевантности.
        """
        log.action("memory", "Поиск релевантных планов", query[:50])

        # Нормализуем слова запроса
        stop_words = {"в", "на", "для", "что", "как", "нужно", "сделать", "создать",
                       "создай", "сделай", "нужна", "нужен", "и", "или", "с", "по",
                       "из", "от", "до", "к", "о", "у", "за", "не", "бы", "же",
                       "спланируй", "продумай", "опиши", "расскажи", "напиши", "план"}
        query_words = set(
            w.lower() for w in "".join(c if c.isalnum() or c == " " else " " for c in query).split()
            if len(w) > 2 and w.lower() not in stop_words
        )

        if not query_words:
            return []

        results = []
        for filepath in self.memory_dir.glob("*.json"):
            try:
                data = json.loads(filepath.read_text(encoding='utf-8'))
                task = data.get("task", "")
                subtasks = data.get("subtasks", [])
                status = data.get("status", "planned")

                # Слова задачи + названия подзадач
                task_text = task + " " + " ".join(st.get("title", "") for st in subtasks)
                task_words = set(
                    w.lower() for w in "".join(c if c.isalnum() or c == " " else " " for c in task_text).split()
                    if len(w) > 2 and w.lower() not in stop_words
                )

                if not task_words:
                    continue

                # Jaccard similarity
                intersection = query_words & task_words
                union = query_words | task_words
                score = len(intersection) / len(union) if union else 0

                if score >= min_score:
                    progress = data.get("progress", {})
                    total = len(progress)
                    done = sum(1 for v in progress.values() if v == "done")
                    results.append({
                        "id": data.get("id", filepath.stem),
                        "task": task,
                        "status": status,
                        "score": round(score, 2),
                        "subtasks_count": len(subtasks),
                        "progress": f"{done}/{total}",
                        "subtasks": subtasks,
                        "created": data.get("created", "")
                    })
            except (json.JSONDecodeError, KeyError):
                continue

        results.sort(key=lambda x: x["score"], reverse=True)
        log.ok("memory", f"Найдено {len(results)} релевантных планов")
        return results

    # --- Для промптов ---

    def get_memory_for_prompt(self, memory_id: str) -> str:
        """Получить содержимое памяти в виде текста для AI."""
        data = self.load(memory_id)
        if "error" in data:
            return f"Ошибка: {data['error']}"

        lines = [
            f"# Задача: {data['task']}",
            f"Статус: {data['status']}",
            f"Сложность: {data.get('evaluation', {}).get('complexity', '?')}",
            "",
            "## Подзадачи:"
        ]

        for st in data.get("subtasks", []):
            sid = st.get("id", "?")
            status = data.get("progress", {}).get(str(sid), "pending")
            icon = {"done": "✅", "in_progress": "🔄", "pending": "⬜"}.get(status, "⬜")
            lines.append(f"{icon} [{sid}] {st.get('title', '?')}")

        if data.get("notes"):
            lines.append("")
            lines.append("## Заметки:")
            for note in data["notes"]:
                lines.append(f"- {note['text']}")

        return "\n".join(lines)
