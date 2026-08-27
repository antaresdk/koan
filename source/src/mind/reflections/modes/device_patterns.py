"""
device_patterns.py — режим анализа паттернов поведения на устройстве.

M5.4: Периодически анализирует накопленные RecordedActions и предлагает
автоматизации на основе повторяющихся паттернов действий.

Алгоритм:
1. Загрузить последние N recorded_action из entity store
2. Группировать по app_package + session_id
3. LLM-анализ: найти повторяющиеся последовательности
4. Предложенные автоматизации → knowledge_base + feed
5. Если recorded_action < MIN_ACTIONS — пропустить (данных недостаточно)

Запускается через DEVICE_PATTERNS_INTERVAL циклов (раз в ~сутки).
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List

from logger import log
from ..constants import CHAIN_BALANCER


# ── Настройки ──────────────────────────────────────────────────────────────

MIN_ACTIONS = 10          # Минимум записей для анализа
MAX_ACTIONS_LOAD = 500    # Лимит загружаемых записей
MAX_ACTIONS_LLM = 80      # Лимит записей в одном LLM-промпте

_PROMPT_HEADER = """\
Ты анализируешь историю взаимодействий пользователя с Android-устройством.
Каждое действие — объект с полями: action_type, app_package, activity_name,
element_text, value, timestamp, session_id.

Найди повторяющиеся паттерны (последовательности ≥ 3 действий, встречающиеся
≥ 2 раз в разных сессиях). Для каждого паттерна предложи возможную автоматизацию.

Верни JSON-массив объектов:
[
  {
    "pattern_name": "Открытие настроек Wi-Fi",
    "app": "com.android.settings",
    "frequency": 3,
    "steps": ["tap Settings", "tap Wi-Fi"],
    "automation_idea": "Виджет быстрого доступа к Wi-Fi на рабочем столе",
    "feasibility": "high"
  }
]

Если паттернов не найдено — верни пустой массив [].
"""


class DevicePatternsMixin:
    """Mixin: анализ паттернов поведения на устройстве (M5.4)."""

    def _do_device_patterns(self) -> None:
        """Точка входа для режима device_patterns.

        1. Проверяет наличие recorded_action в entity store
        2. Загружает последние MAX_ACTIONS_LOAD записей
        3. Отправляет в LLM для анализа паттернов
        4. Сохраняет находки в knowledge_base
        5. Отправляет в feed (device_patterns_done)
        """
        em = getattr(self, "_entity_manager", None)
        if em is None:
            log.warn("device_patterns", "EntityManager недоступен")
            return

        if not em.has_type("recorded_action"):
            log.data("device_patterns", "entity",
                     "Тип recorded_action не создан, пропуск")
            return

        # ── 1. Загрузить записанные действия ──
        result = em.list_entries("recorded_action",
                                 limit=MAX_ACTIONS_LOAD,
                                 fields=["*"])
        items = result.get("items", [])
        if len(items) < MIN_ACTIONS:
            log.data("device_patterns", "count",
                     f"Недостаточно данных: {len(items)}/{MIN_ACTIONS}, пропуск")
            return

        log.action("device_patterns",
                   f"📊 Анализ паттернов: {len(items)} действий")

        # ── 2. Группировка по app_package ──
        by_app: Dict[str, List[Dict]] = defaultdict(list)
        for item in items:
            d = item.get("data") or {}
            pkg = d.get("app_package", "unknown")
            by_app[pkg].append({
                "action_type":  d.get("action_type", ""),
                "app_package":  pkg,
                "activity":     d.get("activity_name", ""),
                "element_text": d.get("element_text", ""),
                "value":        d.get("value", ""),
                "timestamp":    d.get("timestamp", ""),
                "session_id":   d.get("session_id", ""),
            })

        # ── 3. LLM-анализ (топ-3 приложения по количеству действий) ──
        top_apps = sorted(by_app.items(),
                          key=lambda kv: len(kv[1]),
                          reverse=True)[:3]

        all_patterns: List[Dict] = []
        for pkg, actions in top_apps:
            if self._interrupted():
                break
            patterns = self._analyze_app_patterns(pkg, actions)
            all_patterns.extend(patterns)

        if not all_patterns:
            log.data("device_patterns", "result",
                     "Паттерны не найдены")
            return

        # ── 4. Сохранить находки в knowledge_base ──
        saved = 0
        for pat in all_patterns:
            try:
                self._save_pattern(em, pat)
                saved += 1
            except Exception as exc:
                log.warn("device_patterns",
                         f"Ошибка сохранения паттерна: {exc}")

        # ── 5. Feed-запись ──
        self._push_patterns_to_feed(all_patterns, total_actions=len(items))

        log.action("device_patterns",
                   f"✅ Найдено {len(all_patterns)} паттернов, "
                   f"сохранено {saved} в knowledge_base")

    # ── Внутренние методы ──────────────────────────────────────────────

    def _analyze_app_patterns(
        self, pkg: str, actions: List[Dict]
    ) -> List[Dict[str, Any]]:
        """Отправляет LLM-запрос для анализа одного приложения."""
        # Берём не более MAX_ACTIONS_LLM последних записей
        sample = actions[-MAX_ACTIONS_LLM:]
        actions_text = json.dumps(sample, ensure_ascii=False, indent=None)

        prompt = (
            f"{_PROMPT_HEADER}\n\n"
            f"Приложение: {pkg}\n"
            f"Действия ({len(sample)} записей):\n"
            f"{actions_text}"
        )

        try:
            response = self._call_llm(prompt)
        except Exception as exc:
            log.warn("device_patterns",
                     f"LLM-ошибка для {pkg}: {exc}")
            return []

        return self._parse_patterns_response(response, pkg)

    def _call_llm(self, prompt: str) -> str:
        """Вызывает LLM через доступный провайдер."""
        # Используем стандартный Ollama-провайдер рефлексий
        ollama = getattr(self, "_ollama", None)
        if ollama and hasattr(ollama, "chat"):
            result = ollama.chat(
                messages=[{"role": "user", "content": prompt}],
                stream=False,
            )
            if isinstance(result, dict):
                return result.get("message", {}).get("content", "")
            return str(result)

        # Fallback: используем метод _ask если есть
        ask = getattr(self, "_ask", None)
        if ask:
            return ask(prompt)

        raise RuntimeError("LLM провайдер недоступен")

    def _parse_patterns_response(
        self, response: str, pkg: str
    ) -> List[Dict[str, Any]]:
        """Извлекает JSON-массив паттернов из ответа LLM."""
        if not response:
            return []
        # Найти JSON-блок
        text = response.strip()
        start = text.find("[")
        end = text.rfind("]")
        if start == -1 or end == -1:
            return []
        try:
            patterns = json.loads(text[start:end + 1])
        except (json.JSONDecodeError, ValueError):
            return []

        result = []
        for p in patterns:
            if not isinstance(p, dict):
                continue
            if not p.get("pattern_name"):
                continue
            p.setdefault("app", pkg)
            result.append(p)
        return result

    def _save_pattern(self, em, pattern: Dict[str, Any]) -> None:
        """Сохраняет паттерн в knowledge_base."""
        name = pattern.get("pattern_name", "Неизвестный паттерн")
        app = pattern.get("app", "")
        steps = pattern.get("steps", [])
        automation = pattern.get("automation_idea", "")
        feasibility = pattern.get("feasibility", "medium")
        frequency = pattern.get("frequency", 1)

        title = f"[Device pattern] {name}"
        description = (
            f"Паттерн действий: {name}\n"
            f"Приложение: {app}\n"
            f"Частота: {frequency}×\n"
            f"Шаги: {' → '.join(str(s) for s in steps)}\n"
            f"Идея автоматизации: {automation}\n"
            f"Реализуемость: {feasibility}"
        )

        em.add_entry(
            type_id="knowledge_base",
            title=title,
            description=description,
            data={
                "topic":      "device_patterns",
                "category":   "автоматизация",
                "source_url": "",
                "summary":    automation or name,
                "content":    description,
                "quality":    feasibility,
                "pattern":    pattern,
            },
        )

    def _push_patterns_to_feed(
        self, patterns: List[Dict], total_actions: int
    ) -> None:
        """Отправляет событие в ленту."""
        fm = getattr(self, "_feed_manager", None)
        if fm is None:
            return

        apps = list({p.get("app", "").split(".")[-1] for p in patterns})[:5]
        body = (
            f"Проанализировано {total_actions} действий, "
            f"найдено {len(patterns)} паттернов.\n"
            f"Приложения: {', '.join(apps)}"
        )

        try:
            fm.add_entry(
                source="device_patterns",
                event_type="device_patterns_done",
                body=body,
                chain=CHAIN_BALANCER,
                data={
                    "pattern_count": len(patterns),
                    "total_actions": total_actions,
                    "apps":          apps,
                    "date":          datetime.now().isoformat()[:10],
                },
            )
        except Exception as exc:
            log.warn("device_patterns",
                     f"Ошибка записи в feed: {exc}")
