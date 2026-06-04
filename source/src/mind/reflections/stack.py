"""
stack.py — класс Stack: сущность стека с очередью элементов.

Stack — полноценная сущность с идентичностью, планированием,
очередью элементов и персистенцией. Используется StackManager
в balancer.py для управления всеми режимами фонового цикла.

Стеки с элементами (task, review, context_process):
  - pending считается из items (status="pending")
  - add/pop/complete/fail/update — CRUD по элементам
  - данные персистируются в JSON-файл

Стеки без элементов (reflect, housekeep, audit, learn):
  - pending из pending_fn callback или 1 (всегда доступен)
"""

import json
import os
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Any

from logger import log

from koan_contour import (
    ORIGIN_KOAN,
    ORIGIN_SYSTEM,
    ORIGIN_USER,
    classify_contour,
    is_valid_origin,
)

from .constants import (
    MODE_REFLECT, MODE_TASK, MODE_REVIEW, MODE_HOUSEKEEP, MODE_AUDIT,
    MODE_REBALANCE, MODE_CONTEXT_PROCESS, MODE_LEARN, MODE_DIGEST,
    MODE_RESEARCH, MODE_STRATEGY, MODE_RESOURCE_GRAPH_TASK,
)

# Legacy `source` → origin mapping (для старых записей).
_LEGACY_SOURCE_TO_ORIGIN: Dict[str, str] = {
    "user": ORIGIN_USER,
    "chat": ORIGIN_USER,
    "gui": ORIGIN_USER,
    "telegram": ORIGIN_USER,
    "voice": ORIGIN_USER,
    "agent": ORIGIN_KOAN,
    "koan": ORIGIN_KOAN,
    "strategy": ORIGIN_KOAN,
    "reflection": ORIGIN_SYSTEM,
    "reflections": ORIGIN_SYSTEM,
    "system": ORIGIN_SYSTEM,
    "plugin_test": ORIGIN_SYSTEM,
    "readiness": ORIGIN_SYSTEM,
    "self_action": ORIGIN_SYSTEM,
    "self_evaluator": ORIGIN_SYSTEM,
    "scheduler": ORIGIN_SYSTEM,
    "peer_protocol": ORIGIN_SYSTEM,
    "infrastructure": ORIGIN_SYSTEM,
}


def _resolve_origin(*, origin: str, source: str) -> str:
    """Выбрать origin: явный → legacy source map → system fallback."""
    if origin and is_valid_origin(origin):
        return origin
    if source:
        mapped = _LEGACY_SOURCE_TO_ORIGIN.get(source.strip().lower())
        if mapped:
            return mapped
    return ORIGIN_SYSTEM


def _ensure_origin_contour(item: Dict[str, Any], stack_mode: str) -> bool:
    """Дозаполнить origin/contour у итема из legacy-формата.

    Изменяет item in-place. Возвращает True если были изменения.
    """
    changed = False
    origin = item.get("origin", "")
    if not origin or not is_valid_origin(origin):
        item["origin"] = _resolve_origin(
            origin=origin, source=item.get("source", ""),
        )
        changed = True
    if not item.get("contour"):
        item["contour"] = classify_contour(
            origin=item["origin"],
            mode=stack_mode,
            kind=item.get("kind", ""),
            metadata=item.get("metadata"),
        )
        changed = True
    if "model" not in item:
        item["model"] = ""  # пусто → executor возьмёт дефолт контура
        changed = True
    return changed

# Иконки и названия стеков по умолчанию
_STACK_META: Dict[str, Dict[str, str]] = {
    MODE_REFLECT:         {"title": "Размышления",          "icon": "💭"},
    MODE_TASK:            {"title": "Задачи",               "icon": "⚡"},
    MODE_RESOURCE_GRAPH_TASK: {"title": "Задачи графа ресурсов", "icon": "🕸"},
    MODE_REVIEW:          {"title": "Ревью",                "icon": "🔍"},
    MODE_CONTEXT_PROCESS: {"title": "Обработка контекстов", "icon": "📄"},
    MODE_HOUSEKEEP:       {"title": "Уборка",               "icon": "🧹"},
    MODE_AUDIT:           {"title": "Аудит",                "icon": "📊"},
    MODE_REBALANCE:       {"title": "Ребаланс",             "icon": "⚖"},
    MODE_LEARN:           {"title": "Обучение",             "icon": "📚"},
    MODE_DIGEST:          {"title": "Дайджест",             "icon": "📋"},
    MODE_RESEARCH:        {"title": "Исследования",         "icon": "🧭"},
    MODE_STRATEGY:        {"title": "Стратегия",            "icon": "🧠"},
}


class Stack:
    """Сущность стек — планирование + очередь элементов.

    Каждый стек — полноценная сущность с:
      - Идентичностью (mode, title, icon)
      - Планированием (weight, interval, type)
      - Очередью элементов (items — задачи, ревью и т.д.)
      - Статистикой (run_count, pending)

    Стеки с элементами (task, review):
      - pending считается из items (сколько status="pending")
      - add/pop/complete/fail/update — CRUD по элементам

    Стеки без элементов (reflect, housekeep, audit):
      - pending из pending_fn или 1 (всегда доступен)

    Class-level hook:
      ``Stack.description_generator`` — Callable[[mode, title, context], str]
      или None. Если задан — `add()` использует его, чтобы синтезировать
      description, когда вызывающий передал пустую строку. Один и тот же
      хук используется во ВСЕХ Stack-инстансах (task/review/reflect/...).
    """

    # Class-level callable, set by engine during wiring. None → guard off.
    description_generator: Optional[Callable[[str, str, dict], str]] = None

    MAX_COMPLETED = 100

    def __init__(self, mode: str, *,
                 title: str = "",
                 icon: str = "",
                 weight: float = 0.0,
                 pending_fn: Optional[Callable[[], int]] = None,
                 interval: int = 0,
                 min_seconds: float = 0):
        # ── Идентичность ──
        meta = _STACK_META.get(mode, {})
        self.mode = mode
        self.title = title or meta.get("title", mode.replace("_", " ").title())
        self.icon = icon or meta.get("icon", "📦")

        # ── Планирование ──
        self.weight = weight
        self.interval = interval
        self.min_seconds = min_seconds  # Мин. реальное время между запусками
        self.type = "periodic" if interval > 0 else "weighted"

        # ── Runtime (не сериализуется) ──
        self.pending_fn = pending_fn

        # ── Состояние ──
        self.enabled = True
        self.last_run = -interval if interval > 0 else 0
        self._last_run_time: float = 0.0  # monotonic timestamp последнего запуска

        # ── Статистика ──
        self.run_count = 0
        self.created_at = time.strftime("%Y-%m-%d %H:%M:%S")

        # ── Очередь элементов (неактивна до init_items) ──
        self._items: List[Dict[str, Any]] = []
        self._next_id: int = 1
        self._items_file: Optional[Path] = None
        self._items_key: str = "items"  # ключ в JSON-файле

        # ── Readiness modulators (TC-7c2) ──
        # Если задано — peek/pop используют numeric ordering с
        # учётом ReadinessReport (см. set_readiness_report()).
        self._readiness_report: Any = None

    # ═══════════════════════════════════════════
    #  Readiness modulators
    # ═══════════════════════════════════════════

    def set_readiness_report(self, report: Any) -> None:
        """Привязать актуальный ReadinessReport к очереди.

        Когда отчёт задан, ``peek``/``pop`` сортируют pending-items
        с учётом ``apply_priority_modulators``: в bootstrap-режиме
        infrastructure-задачи поднимаются над user-задачами, в ready —
        наоборот. ``None`` отключает модуляторы (legacy-сортировка).
        """
        self._readiness_report = report

    # Numeric base для readiness-aware сортировки.
    _PRIORITY_NUMERIC = {"high": 1.0, "normal": 0.5, "low": 0.25}

    def _pending_sort_key(self, item: Dict[str, Any]):
        """Ключ сортировки pending-элементов (меньше = выше приоритет).

        Без ReadinessReport — legacy-схема ``(priority_order, id)``.
        С ReadinessReport — ``(-effective_priority, id)``, где
        ``effective`` рассчитывается из numeric base + модулятор по kind/origin.
        """
        rep = self._readiness_report
        item_id = item.get("id", 0)
        priority = item.get("priority", "normal")

        if rep is None:
            # Legacy-схема, не ломаем существующее поведение.
            legacy = {"high": 0, "normal": 1, "low": 2}
            return (legacy.get(priority, 1), item_id)

        base = self._PRIORITY_NUMERIC.get(priority, 0.5)
        kind = str(item.get("kind") or "").lower()
        origin = str(item.get("origin") or "").lower()

        if kind == "infrastructure":
            effective = base + float(
                getattr(rep, "infra_task_priority_boost", 0.0))
        elif kind == "user" or origin == ORIGIN_USER:
            effective = base * float(
                getattr(rep, "user_task_priority_multiplier", 1.0))
        else:
            effective = base
        # Меньшее значение ключа = более ранний выбор → инвертируем.
        return (-effective, item_id)
    # ═══════════════════════════════════════════
    #  Инициализация очереди элементов
    # ═══════════════════════════════════════════

    def init_items(self, items_dir: Path, filename: str = "stack.json",
                   items_key: str = "items"):
        """Включить хранилище элементов для этого стека.

        После вызова стек управляет очередью: add/pop/complete и т.д.
        Данные загружаются из файла, зависшие in_progress → pending.

        Args:
            items_dir:  Директория для файла данных.
            filename:   Имя файла.
            items_key:  Ключ массива в JSON ("tasks" для обратной совместимости,
                        "items" для новых стеков).
        """
        items_dir.mkdir(parents=True, exist_ok=True)
        self._items_file = items_dir / filename
        self._items_key = items_key
        self._load_items()
        self._recover_stale()
        log.ok(f"stack:{self.mode}",
               f"Элементы: {self._items_file} ({self.pending_count()} pending)")

    @property
    def has_items(self) -> bool:
        """True если стек управляет очередью элементов."""
        return self._items_file is not None

    # ═══════════════════════════════════════════
    #  Планирование (scheduling)
    # ═══════════════════════════════════════════

    @property
    def pending(self) -> int:
        """Сколько элементов ждут обработки."""
        if self.has_items:
            return self.pending_count()
        if self.pending_fn is None:
            return 1  # Всегда доступен (reflect)
        try:
            return self.pending_fn()
        except Exception:
            return 0

    @property
    def has_work(self) -> bool:
        """Есть ли что обрабатывать."""
        return self.enabled and self.pending > 0

    def is_due(self, cycle: int) -> bool:
        """Для periodic: пора ли запускать.

        Проверяет и цикловый интервал, и минимальное реальное время.
        """
        if self.interval <= 0:
            return False
        # Защита от рестарта: cycle_counter сбрасывается в 0 при старте,
        # но last_run персистится. Если last_run > cycle — значит был
        # рестарт, нужно сбросить last_run и ждать один полный интервал.
        if self.last_run > cycle:
            self.last_run = max(0, cycle - self.interval)
        if (cycle - self.last_run) < self.interval:
            return False
        # Дополнительно: проверяем реальное время (если задан min_seconds)
        if not self.is_time_ready():
            return False
        return True

    def is_time_ready(self) -> bool:
        """Проверка min_seconds без учёта cycle/interval.

        Используется как для periodic, так и для weighted режимов.
        """
        if self.min_seconds > 0 and self._last_run_time > 0:
            elapsed = time.monotonic() - self._last_run_time
            if elapsed < self.min_seconds:
                return False
        return True

    def mark_run(self, cycle: int):
        """Отметить запуск (обновляет last_run, run_count, _last_run_time)."""
        self.last_run = cycle
        self.run_count += 1
        self._last_run_time = time.monotonic()

    # ═══════════════════════════════════════════
    #  Очередь элементов — CRUD
    # ═══════════════════════════════════════════

    def add(self, title: str = "", description: str = "",
            source: str = "user", priority: str = "normal",
            context_ref: str = "", recreated_from: int = 0,
            *, origin: str = "", contour: str = "", model: str = "",
            kind: str = "",
            **extra) -> Dict[str, Any]:
        """Добавить элемент в очередь стека.

        Args:
            title:          Краткое название (для списков)
            description:    Подробное описание (передаётся агенту)
            source:         Legacy: откуда (user, agent, reflection, system, plugin_test)
            priority:       high / normal / low
            context_ref:    Ссылка на контекст (type#id)
            recreated_from: ID элемента, из которого пересоздан (0 = оригинал)
            origin:         user|koan|system. Если пусто — выводится из source.
            contour:        conscious|subconscious. Если пусто — класси-
                            фицируется из origin + mode + kind.
            model:          Опциональный pin конкретной LLM-модели. Пусто
                            → executor берёт текущий дефолт контура
                            каждый раз. Если задано — pin'ится, больше
                            не меняется вместе с контуром.
            kind:           Доп. классификатор (infrastructure / self_action / …).
            **extra:        Дополнительные поля
        """
        # ── Empty-description guard: пустое описание никогда не должно
        # уходить в исполнители. Если задан общий description_generator
        # хук — синтезируем 1-2 фразы через LLM. Если хук не задан или
        # вернул пусто — оставляем пустую строку (поведение совместимо
        # с существующими тестами, но в проде хук всегда задан).
        if not (description or "").strip() and title.strip():
            gen = type(self).description_generator
            if gen is not None:
                try:
                    extra_ctx = {
                        "stack_mode": self.mode,
                        "priority": priority,
                        "kind": kind,
                        "source": source,
                        "context_ref": context_ref,
                    }
                    generated = gen(self.mode, title, extra_ctx)
                except Exception as e:
                    log.warn(f"stack:{self.mode}",
                             f"description_generator error: {e}")
                    generated = ""
                if generated:
                    description = generated.strip()
                    log.action(
                        f"stack:{self.mode}",
                        f"📝 Auto-description: {title[:40]} → "
                        f"{description[:60]}",
                    )
            if not (description or "").strip():
                extra["pending_description"] = True
                extra.setdefault("description_status", "pending")
                extra.setdefault("pause_reason", "pending_description")
                log.warn(
                    f"stack:{self.mode}",
                    f"add: empty description for '{title[:60]}' → paused pending_description",
                )

        item_id = self._next_id
        self._next_id += 1

        # Resolve origin → contour, с учётом metadata-оверрайда.
        resolved_origin = _resolve_origin(origin=origin, source=source)
        metadata = extra.get("metadata")
        resolved_contour = contour or classify_contour(
            origin=resolved_origin,
            mode=self.mode,
            kind=kind,
            metadata=metadata if isinstance(metadata, dict) else None,
        )

        item: Dict[str, Any] = {
            "id": item_id,
            "title": title,
            "description": description,
            "source": source,
            "priority": priority,
            "status": "paused" if extra.get("pending_description") else "pending",
            "context_ref": context_ref,
            "recreated_from": recreated_from,
            "retry_count": 0,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "started_at": None,
            "completed_at": None,
            "result": None,
            "error": None,
            "attached_context": "",
            # — origin / contour / model —
            "origin": resolved_origin,
            "contour": resolved_contour,
            "model": model,
            "kind": kind,
        }
        if extra:
            item.update(extra)

        self._items.append(item)
        self.save_items()
        log.ok(
            f"stack:{self.mode}",
            f"+ #{item_id} [{priority}/{resolved_contour}] {title[:60]}",
        )
        return item

    def list_items(self, status: Optional[str] = None) -> List[Dict]:
        """Список элементов (опционально фильтр по статусу)."""
        items = self._items
        if status:
            items = [i for i in items if i.get("status") == status]
        return items

    # Backward compat
    list_tasks = list_items

    def list_compact(self, status: Optional[str] = None) -> List[Dict]:
        """Компактный список (id, title, status, priority).

        Экономит контекст LLM — без подробных описаний.
        """
        items = self._items
        if status:
            items = [i for i in items if i.get("status") == status]
        return [
            {
                "id": i["id"],
                "title": i.get("title", i.get("description", ""))[:80],
                "status": i.get("status", ""),
                "priority": i.get("priority", ""),
            }
            for i in items
        ]

    # Backward compat
    list_titles = list_compact

    def get_item(self, item_id: int) -> Optional[Dict]:
        """Получить элемент по ID."""
        for i in self._items:
            if i["id"] == item_id:
                return i
        return None

    # Backward compat
    get_task = get_item

    def pending_count(self) -> int:
        """Количество ожидающих элементов (status='pending')."""
        return len([i for i in self._items if i.get("status") == "pending"])

    def peek(self, *, source: str = None,
             skip_titles: set = None) -> Optional[Dict]:
        """Посмотреть следующий pending элемент БЕЗ изменения статуса.

        Используется Copilot queue для передачи данных задачи/ревью
        без фактического взятия элемента из очереди.

        Args:
            source: фильтр по источнику.
            skip_titles: множество title, которые надо пропустить
                (например, заблокированные cooldown'ом).
        """
        pending = [i for i in self._items if i.get("status") == "pending"]
        if source:
            pending = [i for i in pending if i.get("source") == source]
        if skip_titles:
            pending = [i for i in pending
                       if i.get("title", "") not in skip_titles]
        if not pending:
            return None
        pending.sort(key=self._pending_sort_key)
        return pending[0]

    def pop(self, *, source: str = None,
            exclude_source: str = None) -> Optional[Dict]:
        """Взять следующий pending элемент (приоритет: high > normal > low).

        Args:
            source:         Только элементы от этого источника.
            exclude_source: Исключить элементы от этого источника.
        """
        pending = [i for i in self._items if i.get("status") == "pending"]
        if source:
            pending = [i for i in pending if i.get("source") == source]
        if exclude_source:
            pending = [i for i in pending if i.get("source") != exclude_source]
        if not pending:
            return None

        pending.sort(key=self._pending_sort_key)

        item = pending[0]
        item["status"] = "in_progress"
        item["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save_items()
        tag = source or exclude_source or ""
        extra = f" ({tag})" if tag else ""
        log.action(f"stack:{self.mode}",
                   f"▶ #{item['id']}{extra}",
                   item.get("title", item.get("description", ""))[:60])
        return item

    def pop_by_source(self, source: str) -> Optional[Dict]:
        """Взять следующий pending от конкретного источника."""
        return self.pop(source=source)

    def pop_user(self) -> Optional[Dict]:
        """Взять следующий пользовательский (source != 'reflection')."""
        return self.pop(exclude_source="reflection")

    def pending_by_source(self, source: str) -> int:
        """Кол-во ожидающих от конкретного источника."""
        return len([i for i in self._items
                    if i.get("status") == "pending" and i.get("source") == source])

    def pending_user(self) -> int:
        """Кол-во пользовательских ожидающих (source != 'reflection')."""
        return len([i for i in self._items
                    if i.get("status") == "pending"
                    and i.get("source") != "reflection"])

    def complete(self, item_id: int, result: str = "") -> bool:
        """Отметить элемент как выполненный."""
        for item in self._items:
            if item["id"] == item_id:
                item["status"] = "done"
                item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                item["result"] = result
                self.save_items()
                self._auto_prune()
                log.ok(f"stack:{self.mode}", f"✅ #{item_id} done")
                return True
        return False

    def fail(self, item_id: int, error: str = "") -> bool:
        """Отметить элемент как проваленный."""
        for item in self._items:
            if item["id"] == item_id:
                item["status"] = "failed"
                item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                item["error"] = error
                self.save_items()
                self._auto_prune()
                log.warn(f"stack:{self.mode}",
                         f"❌ #{item_id} failed: {error[:60]}")
                cb = getattr(self, "on_fail", None)
                if callable(cb):
                    try:
                        cb(item, error)
                    except Exception:
                        pass
                return True
        return False

    def update(self, item_id: int, title: str = None, description: str = None,
               priority: str = None, status: str = None) -> Optional[Dict]:
        """Обновить поля элемента. Возвращает обновлённый или None."""
        for item in self._items:
            if item["id"] == item_id:
                if title is not None:
                    item["title"] = title
                if description is not None:
                    item["description"] = description
                if priority is not None and priority in ("high", "normal", "low"):
                    item["priority"] = priority
                if status is not None and status in (
                        "pending", "done", "failed", "paused", "reviewing"):
                    item["status"] = status
                    if status in ("done", "failed"):
                        item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self.save_items()
                log.ok(f"stack:{self.mode}", f"✏ #{item_id} обновлён")
                return item
        return None

    def pause(self, item_id: int, reason: str = "") -> bool:
        """Поставить элемент на паузу."""
        for item in self._items:
            if item["id"] == item_id and item.get("status") in (
                    "pending", "in_progress"):
                item["status"] = "paused"
                if reason:
                    item["pause_reason"] = reason[:200]
                self.save_items()
                log.action(f"stack:{self.mode}",
                           f"⏸ #{item_id} paused: {reason[:60]}")
                return True
        return False

    def resume(self, item_id: int) -> bool:
        """Возобновить элемент после паузы."""
        for item in self._items:
            if item["id"] == item_id and item.get("status") == "paused":
                item["status"] = "pending"
                item.pop("pause_reason", None)
                self.save_items()
                log.action(f"stack:{self.mode}", f"▶ #{item_id} resumed")
                return True
        return False

    def resume_with_context(self, item_id: int, context: str) -> bool:
        """Возобновить элемент с контекстом от пользователя."""
        for item in self._items:
            if item["id"] == item_id and item.get("status") == "paused":
                existing = item.get("attached_context", "")
                if existing:
                    item["attached_context"] = (
                        existing + "\n\n" + context.strip())
                else:
                    item["attached_context"] = context.strip()
                item["status"] = "pending"
                item["started_at"] = None
                item.pop("pause_reason", None)
                self.save_items()
                log.action(f"stack:{self.mode}",
                           f"▶ #{item_id} resumed +context", context[:60])
                return True
        return False

    def set_reviewing(self, item_id: int, result: str = "") -> bool:
        """Перевести элемент в состояние ревью."""
        for item in self._items:
            if item["id"] == item_id and item.get("status") == "in_progress":
                item["status"] = "reviewing"
                item["result"] = result
                self.save_items()
                log.action(f"stack:{self.mode}",
                           f"🔍 #{item_id} → reviewing")
                return True
        return False

    def increment_retry(self, item_id: int) -> int:
        """Увеличить счётчик ретраев. Возвращает новое значение."""
        for item in self._items:
            if item["id"] == item_id:
                item["retry_count"] = item.get("retry_count", 0) + 1
                self.save_items()
                return item["retry_count"]
        return 0

    def remove(self, item_id: int) -> bool:
        """Удалить элемент по ID."""
        before = len(self._items)
        self._items = [i for i in self._items if i["id"] != item_id]
        if len(self._items) < before:
            self.save_items()
            log.ok(f"stack:{self.mode}", f"🗑 #{item_id} удалён")
            return True
        return False

    def remove_multiple(self, item_ids: List[int]) -> int:
        """Удалить несколько элементов. Возвращает кол-во удалённых."""
        ids_set = set(item_ids)
        before = len(self._items)
        self._items = [i for i in self._items if i["id"] not in ids_set]
        removed = before - len(self._items)
        if removed:
            self.save_items()
            log.ok(f"stack:{self.mode}",
                   f"🗑 Удалено {removed} элементов: {item_ids}")
        return removed

    def clear_done(self) -> int:
        """Удалить завершённые и проваленные элементы."""
        before = len(self._items)
        self._items = [
            i for i in self._items
            if i.get("status") not in ("done", "failed")
        ]
        after = len(self._items)
        if before != after:
            self.save_items()
        removed = before - after
        if removed:
            log.ok(f"stack:{self.mode}", f"Очищено {removed} завершённых")
        return removed

    def summary(self) -> Dict:
        """Сводка по элементам очереди."""
        items = self._items
        return {
            "total": len(items),
            "pending": len([i for i in items if i.get("status") == "pending"]),
            "in_progress": len([i for i in items if i.get("status") == "in_progress"]),
            "reviewing": len([i for i in items if i.get("status") == "reviewing"]),
            "paused": len([i for i in items if i.get("status") == "paused"]),
            "done": len([i for i in items if i.get("status") == "done"]),
            "failed": len([i for i in items if i.get("status") == "failed"]),
        }

    # ═══════════════════════════════════════════
    #  Персистенция элементов
    # ═══════════════════════════════════════════

    def save_items(self):
        """Сохранить элементы в файл (атомарная запись)."""
        if self._items_file is None:
            return
        data = {self._items_key: self._items, "next_id": self._next_id}
        tmp = self._items_file.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, ensure_ascii=False, indent=2, fp=f)
        os.replace(str(tmp), str(self._items_file))

    # Backward compat (modes.py вызывает _save() напрямую)
    _save = save_items

    def _load_items(self):
        """Загрузить элементы из файла."""
        if self._items_file is None or not self._items_file.exists():
            return
        try:
            with open(self._items_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Поддержка: по ключу стека → fallback "tasks" → fallback "items"
            self._items = (data.get(self._items_key)
                           or data.get("tasks")
                           or data.get("items", []))
            self._next_id = data.get("next_id", 1)
            # Дозаполнить origin/contour/model у legacy-записей.
            migrated = 0
            for item in self._items:
                if isinstance(item, dict) \
                        and _ensure_origin_contour(item, self.mode):
                    migrated += 1
            if migrated:
                log.ok(
                    f"stack:{self.mode}",
                    f"Мигрировано {migrated} записей → origin/contour",
                )
                self.save_items()
        except (json.JSONDecodeError, IOError):
            log.warn(f"stack:{self.mode}",
                     "Повреждённый файл элементов — создаю новый")
            self._items = []
            self._next_id = 1

    def _recover_stale(self):
        """При старте: зависшие in_progress → pending."""
        recovered = 0
        for item in self._items:
            if item.get("status") == "in_progress":
                item["status"] = "pending"
                item["started_at"] = None
                recovered += 1
        if recovered:
            self.save_items()
            log.action(f"stack:{self.mode}",
                       f"Восстановлено {recovered} зависших → pending")

    def _auto_prune(self):
        """Автоудаление старых завершённых при превышении лимита."""
        completed = [i for i in self._items
                     if i.get("status") in ("done", "failed")]
        if len(completed) <= self.MAX_COMPLETED:
            return
        completed.sort(
            key=lambda i: i.get("completed_at", ""), reverse=True)
        keep_ids = {i["id"] for i in completed[:self.MAX_COMPLETED]}
        before = len(self._items)
        self._items = [
            i for i in self._items
            if i.get("status") not in ("done", "failed")
            or i["id"] in keep_ids
        ]
        pruned = before - len(self._items)
        if pruned:
            self.save_items()
            log.ok(f"stack:{self.mode}", f"Очищено {pruned} старых элементов")

    # ═══════════════════════════════════════════
    #  Сериализация (планирование, не элементы)
    # ═══════════════════════════════════════════

    def to_dict(self) -> Dict[str, Any]:
        """Сериализация сущности в dict (для _balance.json, GUI)."""
        d: Dict[str, Any] = {
            "mode": self.mode,
            "title": self.title,
            "icon": self.icon,
            "type": self.type,
            "weight": round(self.weight, 4),
            "interval": self.interval,
            "min_seconds": self.min_seconds,
            "pending": self.pending,
            "enabled": self.enabled,
            "last_run": self.last_run,
            "run_count": self.run_count,
            "has_items": self.has_items,
        }
        if self.has_items:
            d["item_count"] = len(self._items)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any],
                  pending_fn: Optional[Callable[[], int]] = None) -> "Stack":
        """Десериализация: восстановить сущность из dict."""
        stack = cls(
            mode=data["mode"],
            title=data.get("title", ""),
            icon=data.get("icon", ""),
            weight=data.get("weight", 0.0),
            pending_fn=pending_fn,
            interval=data.get("interval", 0),
            min_seconds=data.get("min_seconds", 0),
        )
        stack.enabled = data.get("enabled", True)
        stack.last_run = data.get("last_run", stack.last_run)
        stack.run_count = data.get("run_count", 0)
        return stack

    def __repr__(self) -> str:
        extra = f", items={len(self._items)}" if self.has_items else ""
        return (f"Stack({self.mode!r}, type={self.type}, "
                f"weight={self.weight:.2f}, pending={self.pending}{extra})")
