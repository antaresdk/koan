"""
Scheduled Actions — планировщик cron-подобных действий.

Сущность scheduled_action хранит:
- name, cron/interval, action, enabled, last_run, next_run

Engine hook проверяет next_run <= now каждые N циклов и выполняет действие.
"""

import json
import re
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Dict, List

from logger import log


def _parse_interval(spec: str) -> Optional[timedelta]:
    """Парсинг интервала: 'every 5m', 'every 1h', 'every 30s', 'every 2d'.

    Также поддерживает: '5m', '1h', '30s', '2d', '1h30m'.
    """
    spec = spec.strip().lower()
    if spec.startswith("every "):
        spec = spec[6:].strip()

    total_seconds = 0
    # Паттерн: число + единица (d/h/m/s)
    matches = re.findall(r'(\d+)\s*([dhms])', spec)
    if not matches:
        # Попробовать чистое число (секунды)
        try:
            return timedelta(seconds=int(spec))
        except ValueError:
            return None

    for value, unit in matches:
        value = int(value)
        if unit == 'd':
            total_seconds += value * 86400
        elif unit == 'h':
            total_seconds += value * 3600
        elif unit == 'm':
            total_seconds += value * 60
        elif unit == 's':
            total_seconds += value

    return timedelta(seconds=total_seconds) if total_seconds > 0 else None


class ScheduledActionManager:
    """Менеджер запланированных действий."""

    def __init__(self, data_root: str):
        self._path = Path(data_root) / "_scheduled" / "actions.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._actions: Dict[str, Dict] = {}
        self._next_id = 1
        self._load()

    def _load(self):
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text("utf-8"))
                self._actions = data.get("actions", {})
                self._next_id = data.get("next_id", 1)
            except Exception as e:
                log.warn("scheduler", f"Ошибка загрузки: {e}")

    def _save(self):
        try:
            data = {
                "next_id": self._next_id,
                "actions": self._actions,
            }
            self._path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), "utf-8"
            )
        except Exception as e:
            log.warn("scheduler", f"Ошибка сохранения: {e}")

    def create(self, name: str, interval: str, action: str,
               enabled: bool = True, description: str = "") -> Dict:
        """Создать запланированное действие.

        Args:
            name: Имя действия (уникальное)
            interval: Интервал ('every 5m', '1h', '30s', '6h', '1d')
            action: Что делать — tool call JSON или описание задачи
            enabled: Включено по умолчанию
            description: Описание
        """
        delta = _parse_interval(interval)
        if not delta:
            return {"success": False, "error": f"Неверный интервал: {interval}. Формат: 'every 5m', '1h', '30s'"}

        if delta.total_seconds() < 30:
            return {"success": False, "error": "Минимальный интервал: 30 секунд"}

        action_id = str(self._next_id)
        self._next_id += 1

        now = datetime.now()
        entry = {
            "id": action_id,
            "name": name,
            "interval": interval,
            "interval_seconds": int(delta.total_seconds()),
            "action": action,
            "description": description,
            "enabled": enabled,
            "last_run": None,
            "next_run": (now + delta).isoformat(),
            "run_count": 0,
            "last_error": None,
            "created_at": now.isoformat(),
        }
        self._actions[action_id] = entry
        self._save()
        log.ok("scheduler", f"Создано действие #{action_id}: {name} (каждые {interval})")
        return {"success": True, "id": action_id, "name": name, "next_run": entry["next_run"]}

    def list_actions(self) -> Dict:
        """Список всех запланированных действий."""
        actions = []
        for aid, a in sorted(self._actions.items(), key=lambda x: x[0]):
            actions.append({
                "id": a["id"],
                "name": a["name"],
                "interval": a["interval"],
                "enabled": a["enabled"],
                "next_run": a.get("next_run"),
                "last_run": a.get("last_run"),
                "run_count": a.get("run_count", 0),
            })
        return {"success": True, "actions": actions, "count": len(actions)}

    def toggle(self, action_id: str) -> Dict:
        """Включить/выключить действие."""
        if action_id not in self._actions:
            return {"success": False, "error": f"Действие #{action_id} не найдено"}
        entry = self._actions[action_id]
        entry["enabled"] = not entry["enabled"]
        if entry["enabled"]:
            # Пересчитать next_run от текущего момента
            delta = _parse_interval(entry["interval"])
            if delta:
                entry["next_run"] = (datetime.now() + delta).isoformat()
        self._save()
        state = "включено" if entry["enabled"] else "выключено"
        log.ok("scheduler", f"Действие #{action_id} ({entry['name']}): {state}")
        return {"success": True, "id": action_id, "enabled": entry["enabled"]}

    def delete(self, action_id: str) -> Dict:
        """Удалить действие."""
        if action_id not in self._actions:
            return {"success": False, "error": f"Действие #{action_id} не найдено"}
        name = self._actions[action_id]["name"]
        del self._actions[action_id]
        self._save()
        log.ok("scheduler", f"Удалено действие #{action_id}: {name}")
        return {"success": True, "deleted": action_id}

    def get_due_actions(self) -> List[Dict]:
        """Получить действия, которые пора выполнить (next_run <= now)."""
        now = datetime.now()
        due = []
        for aid, a in self._actions.items():
            if not a.get("enabled"):
                continue
            next_run = a.get("next_run")
            if not next_run:
                continue
            try:
                next_dt = datetime.fromisoformat(next_run)
                if next_dt <= now:
                    due.append(a)
            except (ValueError, TypeError):
                continue
        return due

    def mark_executed(self, action_id: str, error: Optional[str] = None):
        """Пометить действие как выполненное, пересчитать next_run."""
        if action_id not in self._actions:
            return
        entry = self._actions[action_id]
        now = datetime.now()
        entry["last_run"] = now.isoformat()
        entry["run_count"] = entry.get("run_count", 0) + 1
        entry["last_error"] = error

        delta = _parse_interval(entry["interval"])
        if delta:
            entry["next_run"] = (now + delta).isoformat()

        self._save()

    @property
    def count(self) -> int:
        return len(self._actions)

    @property
    def enabled_count(self) -> int:
        return sum(1 for a in self._actions.values() if a.get("enabled"))
