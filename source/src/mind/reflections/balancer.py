"""
balancer.py — StackManager: менеджер режимов фонового цикла.

StackManager — владеет коллекцией Schedulable (ModeState | QueueAdapter | Stack),
               выбирает следующий режим, персистит конфигурацию в _balance.json.

ModeState  — легковесный планировщик для non-queue режимов (reflect, audit, ...).
QueueAdapter — Stack-совместимая обёртка над EntityQueue (SQLite) для item-based режимов.
Stack      — полноценная очередь с JSON-персистенцией (используется для queue режимов).
"""

import json
import random
from pathlib import Path
from typing import Callable, Dict, List, Optional, Any, Union

from logger import log
from queue_adapter import ModeState, QueueAdapter

from .constants import (
    MODE_REFLECT, MODE_TASK, MODE_REVIEW, MODE_HOUSEKEEP, MODE_AUDIT,
    MODE_REBALANCE, MODE_CONTEXT_PROCESS, MODE_LEARN, MODE_DIGEST,
    MODE_KNOWLEDGE_PROCESS, MODE_SELF_REVIEW, MODE_RESEARCH,
    MODE_STRATEGY,
    MODE_CHANNEL_SYNC,
    MODE_DEVICE_LEARN, MODE_DEVICE_PATTERNS,
    BALANCE_LIGHT, BALANCE_HEAVY, BALANCE_OVERLOAD,
    REBALANCE_INTERVAL,
    DEFAULT_BALANCE_WEIGHTS, DEFAULT_QUEUE_ORDER,
)
from .stack import Stack  # noqa: F401  (queue modes use Stack)
from .model_pool_registry import ModelPoolRegistry

# Type alias for stack entries
Schedulable = Union[ModeState, QueueAdapter, Stack]

# ═══════════════════════════════════════════
#  StackManager — менеджер стеков
# ═══════════════════════════════════════════

class CognitiveBalancer:
    """Менеджер режимов — планировщик фонового цикла.

    Каждый режим — ModeState (без очереди) или QueueAdapter (с очередью).
    Очереди задач/ревью/контекстов backing by EntityQueue (SQLite).

    Режимы с очередями (задачи в SQLite через EntityQueue):
      - "task", "review", "context_process", "research"
      → QueueAdapter инжектируется через set_queue()

    Режимы без очередей:
      - "reflect", "housekeep", "audit", "learn", etc.
      → ModeState с pending_fn callback

    Основные точки:
      - register()    — создать/обновить режим
      - set_queue()   — инжектировать QueueAdapter для item-based режима
      - get()         — получить режим по mode
      - list_stacks() — все режимы
      - choose()      — выбрать следующий для обработки
      - tick()        — обновить после обработки
      - save()        — персистенция _balance.json
    """

    _FILE = "_balance.json"
    MAX_CONSECUTIVE_REFLECTS = 3

    # Мощность idle (0.01..1.0). По умолчанию 10%.
    DEFAULT_IDLE_POWER = 0.1

    # Порог: если столько неотревьюшенных размышлений — буст ревью, подавление reflect
    UNREVIEWED_BOOST_THRESHOLD = 5

    # Режимы, получающие QueueAdapter вместо ModeState
    _QUEUE_MODES = {MODE_TASK, MODE_REVIEW, MODE_CONTEXT_PROCESS, MODE_RESEARCH}

    # Режимы, вышедшие из balancer: их записи в _balance.json пропускаются.
    # monitor живёт в MechanicalScheduler; resource_learn и resource_graph_task
    # сняты вместе со старым графом ресурсов (ГР-13).
    _RETIRED_MODES = frozenset({"monitor", "resource_learn", "resource_graph_task"})

    # Конфиг JSON-файлов для queue-режимов (Stack-based)
    _ITEMS_CONFIG: Dict[str, Dict[str, str]] = {
        MODE_TASK:            {"dir": "_tasks",     "file": "stack.json", "key": "tasks"},
        MODE_REVIEW:          {"dir": "_reviews",   "file": "queue.json", "key": "items"},
        MODE_CONTEXT_PROCESS: {"dir": "_ctx_queue", "file": "queue.json", "key": "items"},
        MODE_RESEARCH:        {"dir": "_research",  "file": "queue.json", "key": "items"},
    }

    def __init__(self, data_root: str):
        self._data_root = Path(data_root)
        self._path = self._data_root / self._FILE

        # Коллекция режимов: ModeState, Stack или QueueAdapter
        self._stacks: Dict[str, Schedulable] = {}
        self._queue_order: List[str] = list(DEFAULT_QUEUE_ORDER)
        self._reason: str = ""

        # Счётчики
        self.cycle_counter = 0
        self.dispatch_counter = 0
        self._last_rebalance = 0
        self.consecutive_reflects = 0

        # Принудительный режим
        self._forced_next_mode: str = ""

        # Мощность idle-режима (персистентная)
        self.idle_power = self.DEFAULT_IDLE_POWER

        # Флаг: последний выбранный режим был для user-задачи
        self._last_was_user_task = False
        # Флаг: последний выбранный режим назначен force_next_mode
        self._last_was_forced = False

        # Двухмодельная структура: mode → profile_key (персистентная)
        self.mode_models: Dict[str, str] = {}

        # Флаг: заблокировать mode_models от изменения (персистентный)
        self.mode_models_locked: bool = False

        # ── Group-level model defaults (Φ6) ─────────────────────────────
        # group → profile_key | "pool:<name>"
        # Группа — наборов режимов одного контура (consciousness / subconscious).
        # Маппинг режим → группа определяется в mode_registry.group_for_mode().
        # Резолв модели для режима: mode_models[mode] → group_models[group]
        # → global default (см. resolve_model()).
        self.group_models: Dict[str, str] = {}

        # Флаг: авто-ребаланс (персистентный)
        self.auto_rebalance: bool = True

        # Показывать ли resource_learn activity в общем task/feed UI.
        self.show_resource_learn_activity: bool = True

        # Показывать developer/debug-панели в GUI.
        self.show_developer_tools: bool = False
        self.graph_recognition_dev_model: str = "settings"

        # Стиль агента: "focused" | "balanced" | "research" (персистентный)
        self.agent_style: str = "balanced"

        # Copilot routing: mode → True/False (персистентный)
        # Если True — режим ставится в copilot-очередь, а не выполняется Koan
        self.copilot_modes: Dict[str, bool] = {}

        # Авто-пинг Copilot Bridge при появлении задания в очереди.
        # Если True — после copilot_queue_add Koan сам пингует VS Code
        # через плагин copilot_bridge (с cooldown).
        self.copilot_auto_bridge: bool = False
        # Мин интервал между пингами (секунд).
        self.copilot_auto_bridge_cooldown: int = 120

        # Пулы моделей: изолированный реестр (round-robin + rate-limit).
        # Внешние потребители обращаются через property model_pools
        # и делегаты resolve_pool_model / mark_pool_model_rate_limited /
        # is_pool_model_rate_limited — поведение не изменилось.
        self._pool_registry = ModelPoolRegistry()

        # Callback: подсчёт неотревьюшенных размышлений (устанавливается из engine)
        self.unreviewed_fn: Optional[Callable[[], int]] = None

        # Загружаем персистентную конфигурацию (планирование)
        self._load()

        # Инициализируем очереди элементов для queue-режимов
        self._init_item_stacks()

        log.ok("stacks", "Менеджер режимов создан")

    # ─── CRUD (register / get / list) ───

    def _init_item_stacks(self):
        """Создать/инициализировать Stack-объекты для queue-режимов.

        Вызывается из __init__ — стеки с очередями доступны сразу,
        до вызова register() из engine.wire().
        """
        for mode, cfg in self._ITEMS_CONFIG.items():
            existing = self._stacks.get(mode)
            if existing is None:
                weight = DEFAULT_BALANCE_WEIGHTS.get(mode, 0.05)
                stack = Stack(mode, weight=weight)
                self._stacks[mode] = stack
            elif isinstance(existing, Stack):
                stack = existing
            else:
                # _load() created a ModeState — replace with Stack,
                # transferring scheduling metadata
                stack = Stack(
                    mode,
                    weight=existing.weight,
                    interval=existing.interval,
                    min_seconds=existing.min_seconds,
                )
                stack.enabled = existing.enabled
                stack.last_run = existing.last_run
                stack._last_run_time = getattr(existing, '_last_run_time', 0.0)
                stack.run_count = existing.run_count
                self._stacks[mode] = stack
            if not stack.has_items:
                items_dir = self._data_root / cfg["dir"]
                stack.init_items(
                    items_dir,
                    cfg.get("file", "stack.json"),
                    items_key=cfg.get("key", "items"))

    def register(self, mode: str, *,
                 weight: float = None,
                 pending_fn: Callable[[], int] = None,
                 interval: int = 0,
                 min_seconds: float = 0) -> Schedulable:
        """Зарегистрировать режим (создать или обновить).

        Для queue-режимов (task, review, ctx, research) — Stack с очередью
        элементов (создаётся в _init_item_stacks). register() обновляет
        runtime-поля существующего Stack.

        Для non-queue режимов — создаёт/обновляет ModeState.

        Args:
            min_seconds: Мин. реальное время (сек) между запусками.

        Returns:
            Stack, ModeState или QueueAdapter.
        """
        # Для queue-режимов pending_fn не нужен (pending из EntityQueue)
        if mode in self._QUEUE_MODES:
            pending_fn = None

        # Вес: из файла (если загружен) → из аргумента → из дефолтов
        existing = self._stacks.get(mode)
        if existing is not None:
            effective_weight = existing.weight
        elif weight is not None:
            effective_weight = weight
        else:
            effective_weight = DEFAULT_BALANCE_WEIGHTS.get(mode, 0.05)

        if existing is not None:
            # Обновляем runtime-поля, сохраняя персистентные
            if hasattr(existing, 'pending_fn'):
                existing.pending_fn = pending_fn
            # interval и min_seconds: сохраняем пользовательские значения
            # (из _balance.json). Если в файле было 0 — ставим из кода.
            if existing.interval == 0 and interval > 0:
                existing.interval = interval
            if existing.min_seconds == 0 and min_seconds > 0:
                existing.min_seconds = min_seconds
            existing.type = "periodic" if existing.interval > 0 else "weighted"
            if existing.weight == 0.0 and effective_weight > 0:
                existing.weight = effective_weight
            entry = existing
        else:
            entry = ModeState(
                mode,
                weight=effective_weight,
                pending_fn=pending_fn,
                interval=interval,
                min_seconds=min_seconds,
            )
            self._stacks[mode] = entry

        log.data("stacks", "register",
            f"{entry.icon} {entry.mode} (type={entry.type}, "
            f"weight={entry.weight:.2f}, interval={interval}"
            f"{f', min_seconds={min_seconds}' if min_seconds else ''})")
        return entry

    def set_queue(self, mode: str, adapter: QueueAdapter):
        """Inject a QueueAdapter for a queue-based mode.

        Transfers scheduling metadata from any existing ModeState.
        Called from engine.py after creating EntityQueues.
        """
        existing = self._stacks.get(mode)
        if existing is not None:
            adapter.weight = existing.weight
            adapter.interval = existing.interval
            adapter.min_seconds = existing.min_seconds
            adapter.enabled = existing.enabled
            adapter.last_run = existing.last_run
            adapter.run_count = existing.run_count
            adapter._last_run_time = getattr(existing, '_last_run_time', 0.0)
            adapter.type = existing.type
        else:
            adapter.weight = DEFAULT_BALANCE_WEIGHTS.get(mode, 0.05)
        self._stacks[mode] = adapter
        log.ok("stacks", f"Queue injected: {adapter.icon} {mode} (SQLite-backed)")

    def get(self, mode: str) -> Optional[Schedulable]:
        """Получить режим по mode."""
        return self._stacks.get(mode)

    def unregister(self, mode: str) -> Optional[Schedulable]:
        """Удалить режим из планировщика, если он был загружен/зарегистрирован."""
        return self._stacks.pop(mode, None)

    def list_stacks(self, type_filter: str = None) -> List[Schedulable]:
        """Список всех стеков.

        Args:
            type_filter: 'weighted', 'periodic' или None (все).
        """
        stacks = list(self._stacks.values())
        if type_filter:
            stacks = [s for s in stacks if s.type == type_filter]
        return stacks

    # ─── Выбор следующего стека ───

    def force_next_mode(self, mode: str) -> bool:
        """Принудительно назначить режим для следующего choose().

        Вернёт True если режим зарегистрирован и enabled.
        choose() проверяет _forced_next_mode первым и сбрасывает его.
        """
        stack = self._stacks.get(mode)
        if not stack:
            log.warn("stacks", f"force_next_mode: '{mode}' не зарегистрирован")
            return False
        if not stack.enabled:
            log.warn("stacks", f"force_next_mode: '{mode}' отключён")
            return False
        self._forced_next_mode = mode
        log.action("stacks", f"Принудительный режим: {stack.icon} {mode}")
        return True

    def choose(self) -> str:
        """Выбрать следующий режим по приоритетам и весам.

        Приоритеты (жёсткие):
        -1. Принудительный (force_next_mode) — одноразовый.
        0. Ребаланс — каждые REBALANCE_INTERVAL обработанных пунктов.
        1. Периодические — аудит, housekeep (по интервалу + условия).
        2. Принудительный task — если слишком много reflect подряд.
        3. Если нет работы — reflect (или context_process если есть).

        Далее: взвешенный выбор по порядку _queue_order.
        """
        # ── Приоритет №-1: принудительный режим ──
        self._last_was_forced = False
        if self._forced_next_mode:
            forced = self._forced_next_mode
            self._forced_next_mode = ""
            stack = self._stacks.get(forced)
            if stack and stack.enabled:
                log.action("stacks",
                    f"Режим: {stack.icon} {forced} (ПРИНУДИТЕЛЬНЫЙ)")
                self._last_was_forced = True
                return forced

        # ── Приоритет №0: пользовательские задачи (абсолютный приоритет) ──
        task_st = self._stacks.get(MODE_TASK)
        if task_st and task_st.pending_by_source("user") > 0:  # type: ignore[union-attr]
            _user_count = task_st.pending_by_source("user")  # type: ignore[union-attr]
            log.action("stacks",
                f"Режим: {task_st.icon} задача (ПОЛЬЗОВАТЕЛЬ — "
                f"{_user_count} user-задач в очереди)")
            self._last_was_user_task = True
            return MODE_TASK

        # ── Приоритет №0.1: ревью пользовательских задач ──
        review_st = self._stacks.get(MODE_REVIEW)
        if review_st:
            for _ri in review_st.list_items("pending"):  # type: ignore[union-attr]
                if _ri.get("source") == "user" or _ri.get("data", {}).get("source") == "user":
                    log.action("stacks",
                        f"Режим: {review_st.icon} ревью (ПОЛЬЗОВАТЕЛЬ)")
                    self._last_was_user_task = True
                    return MODE_REVIEW

        self._last_was_user_task = False

        # ── Приоритет №0.5: ребаланс ──
        dispatched_since = self.dispatch_counter - self._last_rebalance
        if (self.auto_rebalance
                and dispatched_since >= REBALANCE_INTERVAL
                and self.dispatch_counter > 0):
            log.action("stacks",
                f"Режим: ребаланс (обработано {dispatched_since} пунктов)")
            return MODE_REBALANCE

        # ── Приоритет №1: периодические (аудит, housekeep) ──
        audit = self._stacks.get(MODE_AUDIT)
        if audit and audit.is_due(self.cycle_counter):
            log.action("stacks",
                f"Режим: {audit.icon} аудит (циклов с последнего: "
                f"{self.cycle_counter - audit.last_run})")
            return MODE_AUDIT

        housekeep = self._stacks.get(MODE_HOUSEKEEP)
        total_pending = task_st.pending if task_st else 0
        # Гейт total_pending снят: housekeep также запускает autonomy substeps
        # (episode_compressor, gap_detector и др.), которые должны идти периодически
        # независимо от наличия pending-задач. Дедупликация LLM при пустой очереди
        # дешёвая (быстрый no-op).
        if housekeep and housekeep.is_due(self.cycle_counter):
            log.action("stacks",
                f"Режим: {housekeep.icon} уборка ({total_pending} задач)")
            return MODE_HOUSEKEEP

        # ── Приоритет №1.5: прочие периодические (digest, knowledge_process…) ──
        for _pmode in (MODE_STRATEGY, MODE_DIGEST, MODE_KNOWLEDGE_PROCESS, MODE_SELF_REVIEW,
                       MODE_CHANNEL_SYNC,
                       MODE_DEVICE_LEARN, MODE_DEVICE_PATTERNS):
            _pstack = self._stacks.get(_pmode)
            if _pstack and _pstack.is_due(self.cycle_counter):
                log.action("stacks",
                    f"Режим: {_pstack.icon} {_pstack.title} "
                    f"(циклов с последнего: "
                    f"{self.cycle_counter - _pstack.last_run})")
                return _pmode

        # ── Приоритет №2: принудительный task ──
        if (total_pending > 0
                and self.consecutive_reflects
                >= self.MAX_CONSECUTIVE_REFLECTS):
            log.action("stacks",
                f"Режим: {MODE_TASK} (ПРИНУДИТЕЛЬНО — "
                f"{self.consecutive_reflects} размышлений подряд)")
            return MODE_TASK

        # ── Нет работы → reflect / learn / context_process ──
        review_st = self._stacks.get(MODE_REVIEW)
        reviews_pending = review_st.pending if review_st else 0
        if total_pending == 0 and reviews_pending == 0:
            ctx = self._stacks.get(MODE_CONTEXT_PROCESS)
            if ctx and ctx.pending > 0:
                log.action("stacks",
                    f"Режим: {ctx.icon} обработка контекстов ({ctx.pending})")
                return MODE_CONTEXT_PROCESS
            # Взвешенный выбор между reflect и learn
            learn_st = self._stacks.get(MODE_LEARN)
            reflect_st = self._stacks.get(MODE_REFLECT)
            r_w = reflect_st.weight if reflect_st and reflect_st.enabled else 0.22
            l_w = (learn_st.weight
                   if (learn_st and learn_st.enabled and learn_st.is_time_ready())
                   else 0)
            if l_w > 0:
                if random.random() < l_w / (r_w + l_w):
                    log.action("stacks",
                        f"Режим: {learn_st.icon} обучение "  # type: ignore[union-attr]
                        f"(вес={l_w:.0%}, без очереди)")
                    return MODE_LEARN
            return MODE_REFLECT

        # ── Взвешенный выбор ──
        available: Dict[str, float] = {}
        for mode_key in self._queue_order:
            stack = self._stacks.get(mode_key)
            if not stack or not stack.enabled:
                continue
            if stack.interval > 0:  # Периодические уже выше
                continue
            if not stack.is_time_ready():  # min_seconds throttle
                continue
            if stack.has_work:
                available[mode_key] = stack.weight

        # reflect и learn всегда доступны (если time-ready)
        if MODE_REFLECT not in available and MODE_REFLECT in self._stacks:
            available[MODE_REFLECT] = self._stacks[MODE_REFLECT].weight
        learn_st = self._stacks.get(MODE_LEARN)
        if (learn_st and learn_st.enabled
                and MODE_LEARN not in available
                and learn_st.is_time_ready()):
            available[MODE_LEARN] = learn_st.weight

        # ── Буст ревью при бэклоге неотревьюшенных размышлений ──
        unreviewed = 0
        if self.unreviewed_fn:
            try:
                unreviewed = self.unreviewed_fn()
            except Exception:
                pass
        if unreviewed >= self.UNREVIEWED_BOOST_THRESHOLD:
            # Бустим review: удваиваем вес за каждые 5 неотревьюшенных
            boost = 1.0 + (unreviewed / self.UNREVIEWED_BOOST_THRESHOLD)
            if MODE_REVIEW in available:
                available[MODE_REVIEW] *= boost
            elif MODE_REVIEW in self._stacks:
                # Ревью стек пуст, но мы знаем что _do_review создаст
                # догоняющие ревью — включаем его в выбор
                available[MODE_REVIEW] = self._stacks[MODE_REVIEW].weight * boost
            # Подавляем reflect пропорционально
            if MODE_REFLECT in available:
                available[MODE_REFLECT] *= max(0.1, 1.0 - unreviewed * 0.1)

        if not available:
            return MODE_REFLECT

        total_w = sum(available.values())
        if total_w <= 0:
            return MODE_REFLECT

        roll = random.random()
        cumulative = 0.0
        for mode_key in self._queue_order:
            if mode_key in available:
                cumulative += available[mode_key] / total_w
                if roll < cumulative:
                    self._log_choice(mode_key, roll, available)
                    return mode_key

        return list(available.keys())[-1]

    def _log_choice(self, mode: str, roll: float, available: dict):
        stack = self._stacks.get(mode)
        pend = stack.pending if stack else "?"
        w = available.get(mode, 0)
        log.action("stacks",
            f"Режим: {stack.icon if stack else ''} {mode} "
            f"(roll={roll:.2f}, pending={pend}, вес={w:.0%})")

    # ─── Обновление после обработки ───

    def tick(self, mode: str):
        """Отметить завершение цикла."""
        stack = self._stacks.get(mode)

        # Для periodic — отметить last_run и run_count
        if stack and stack.interval > 0:
            stack.mark_run(self.cycle_counter)

        # Для weighted — тоже считаем run_count
        if stack and stack.interval == 0:
            stack.run_count += 1

        # dispatch_counter — только для «рабочих» режимов
        if mode in (MODE_REFLECT, MODE_TASK, MODE_REVIEW,
                        MODE_CONTEXT_PROCESS, MODE_RESEARCH):
            self.dispatch_counter += 1

        # consecutive_reflects
        if mode == MODE_REFLECT:
            self.consecutive_reflects += 1
        else:
            self.consecutive_reflects = 0

    def mark_rebalance(self):
        """Отметить завершённый ребаланс."""
        self._last_rebalance = self.dispatch_counter

    # ─── Внешнее API (конфигурация) ───

    @property
    def weights(self) -> Dict[str, float]:
        return {m: s.weight for m, s in self._stacks.items()}

    @property
    def queue_order(self) -> List[str]:
        return list(self._queue_order)

    @property
    def reason(self) -> str:
        return self._reason

    @reason.setter
    def reason(self, value: str):
        self._reason = value

    def set_weights(self, new_weights: Dict[str, float]):
        """Установить новые веса (с нормализацией и валидацией).

        Валидация против реально зарегистрированных стеков, а не только DEFAULT_BALANCE_WEIGHTS —
        иначе новые/periodic режимы (channel_sync, device_patterns, recipe_builder)
        отвергаются при попытке сохранить веса через GUI.
        """
        valid_modes = set(self._stacks.keys()) | set(DEFAULT_BALANCE_WEIGHTS.keys())
        unknown = set(new_weights) - valid_modes
        if unknown:
            raise ValueError(
                f"Невалидные ключи: {unknown}")
        # Добиваем отсутствующие ключи из текущих весов (сохраняем режимы, которые не трогали)
        for mode in valid_modes:
            if mode not in new_weights:
                existing_stack = self._stacks.get(mode)
                if existing_stack is not None:
                    new_weights[mode] = existing_stack.weight
                else:
                    new_weights[mode] = DEFAULT_BALANCE_WEIGHTS.get(mode, 0.05)
        total = sum(new_weights.values())
        if total > 0 and abs(total - 1.0) > 0.05:
            new_weights = {k: v / total for k, v in new_weights.items()}
        new_weights = {
            k: max(0.0, min(0.80, v)) for k, v in new_weights.items()}
        for mode, w in new_weights.items():
            stack = self._stacks.get(mode)
            if stack:
                stack.weight = w

    def set_order(self, new_order: List[str]):
        """Установить новый порядок очередей."""
        valid_modes = set(self._stacks.keys()) | set(DEFAULT_BALANCE_WEIGHTS.keys())
        unknown = set(new_order) - valid_modes
        if unknown:
            raise ValueError(
                f"Невалидные режимы: {unknown}")
        missing = [m for m in DEFAULT_QUEUE_ORDER if m not in new_order]
        self._queue_order = list(new_order) + missing

    # ─── Статус (для GUI) ───

    def get_status(self) -> Dict[str, Any]:
        """Полный статус менеджера стеков для GUI."""
        total_pending = 0
        for s in self._stacks.values():
            if s.type == "weighted":
                total_pending += s.pending

        if total_pending >= BALANCE_OVERLOAD:
            level = "overload"
        elif total_pending >= BALANCE_HEAVY:
            level = "heavy"
        elif total_pending >= BALANCE_LIGHT:
            level = "medium"
        else:
            level = "light"

        return {
            "balance_level": level,
            "total_pending": total_pending,
            "weights": self.weights,
            "queue_order": self._queue_order,
            "reason": self._reason,
            "cycle_counter": self.cycle_counter,
            "dispatch_counter": self.dispatch_counter,
            "consecutive_reflects": self.consecutive_reflects,
            "idle_power": round(self.idle_power, 4),
            "stacks": {m: s.to_dict() for m, s in self._stacks.items()},
        }

    # ─── Пулы моделей (round-robin) ───
    #
    # Вся механика пулов живёт в ModelPoolRegistry (self._pool_registry).
    # Ниже — тонкие делегаты для обратной совместимости со старым API.

    @property
    def model_pools(self) -> Dict[str, dict]:
        return self._pool_registry.pools

    @model_pools.setter
    def model_pools(self, value: Dict[str, dict]):
        self._pool_registry.pools = value if isinstance(value, dict) else {}

    def mark_pool_model_rate_limited(self, profile_key: str,
                                     cooldown: float = 60.0):
        """Mark a pool model as rate-limited for `cooldown` seconds."""
        self._pool_registry.mark_rate_limited(profile_key, cooldown)

    def is_pool_model_rate_limited(self, profile_key: str) -> bool:
        """Check if a pool model is still in rate-limit cooldown."""
        return self._pool_registry.is_rate_limited(profile_key)

    def resolve_pool_model(self, pool_name: str,
                           skip_rate_limited: bool = False
                           ) -> Optional[tuple]:
        """Получить следующую модель из пула (round-robin)."""
        return self._pool_registry.resolve(pool_name, skip_rate_limited)

    # ─── Резолв модели для режима (Φ6: per-mode → group → global) ───

    def resolve_model(self, mode: str, global_default: str = "") -> str:
        """Резолв profile_key для данного режима.

        Приоритет (более специфичный побеждает):
          1. mode_models[mode]              — per-action override
          2. group_models[group_for(mode)] — group default (consciousness/subconscious)
          3. global_default                 — глобальный дефолт (или "")

        Возвращает строку — profile_key или "pool:<name>". Не резолвит пул
        в конкретную модель (это делает caller через resolve_pool_model()).
        Возврат "" означает "использовать дефолтный провайдер как есть".

        Args:
            mode: имя режима ("chat", "reflect", "task", ...)
            global_default: глобальный дефолт (обычно self._default_ollama_model
                            из движка). Может быть "" или сам "pool:..."
        """
        # 1. per-action override
        explicit = self.mode_models.get(mode, "")
        if explicit:
            return explicit

        # 2. group default
        try:
            from .mode_registry import group_for_mode
            group = group_for_mode(mode)
        except Exception:
            group = None

        if group:
            group_choice = self.group_models.get(group, "")
            if group_choice:
                return group_choice

        # 3. global default
        return global_default or ""

    # ─── Персистенция (конфигурация планирования) ───

    def _load(self):
        """Загрузить конфигурацию из файла."""
        try:
            if not self._path.exists():
                return
            data = json.loads(self._path.read_text(encoding="utf-8"))

            # Восстанавливаем режимы (без pending_fn)
            stacks_data = data.get("stacks", {})
            # ── Миграция: фильтруем режимы, вышедшие из balancer.
            for mode, sd in stacks_data.items():
                if mode in self._RETIRED_MODES:
                    continue
                if mode in self._QUEUE_MODES:
                    self._stacks[mode] = Stack.from_dict(sd)
                else:
                    self._stacks[mode] = ModeState.from_dict(sd)

            # Fallback: старый формат (только weights)
            if not stacks_data:
                weights = {k: v for k, v in data.get("weights", {}).items()
                           if k not in self._RETIRED_MODES}
                valid_modes = set(self._stacks.keys()) | set(DEFAULT_BALANCE_WEIGHTS.keys())
                if weights and all(k in valid_modes for k in weights):
                    for mode, w in weights.items():
                        if mode in self._QUEUE_MODES:
                            self._stacks[mode] = Stack(mode, weight=w)
                        else:
                            self._stacks[mode] = ModeState(mode, weight=w)

            order = [m for m in data.get("queue_order", []) if m not in self._RETIRED_MODES]
            valid_modes = set(self._stacks.keys()) | set(DEFAULT_BALANCE_WEIGHTS.keys())
            if order and all(m in valid_modes for m in order):
                missing = [m for m in DEFAULT_QUEUE_ORDER
                           if m not in order]
                self._queue_order = order + missing

            self._reason = data.get("reason", "")

            # Мощность idle
            saved_power = data.get("idle_power")
            if saved_power is not None:
                self.idle_power = max(0.01, min(1.0, float(saved_power)))

            # Двухмодельная структура: mode → profile
            saved_mm = data.get("mode_models")
            if isinstance(saved_mm, dict):
                self.mode_models = {k: v for k, v in saved_mm.items() if v}

            # Group-level model defaults (Φ6)
            saved_gm = data.get("group_models")
            if isinstance(saved_gm, dict):
                from .mode_registry import VALID_GROUPS
                self.group_models = {
                    k: str(v).strip()
                    for k, v in saved_gm.items()
                    if k in VALID_GROUPS and v
                }

            # Флаги управления
            if isinstance(data.get("mode_models_locked"), bool):
                self.mode_models_locked = data["mode_models_locked"]
            if isinstance(data.get("auto_rebalance"), bool):
                self.auto_rebalance = data["auto_rebalance"]
            if isinstance(data.get("show_resource_learn_activity"), bool):
                self.show_resource_learn_activity = data["show_resource_learn_activity"]
            if isinstance(data.get("show_developer_tools"), bool):
                self.show_developer_tools = data["show_developer_tools"]
            graph_choice = data.get("graph_recognition_dev_model")
            if isinstance(graph_choice, str) and (graph_choice in (
                    "settings", "ollama_qwen", "deepseek_1017", "local_vision_api")
                    or (graph_choice.startswith("profile:") and graph_choice[8:].strip())):
                # The policy resolves and validates a configured profile before use.
                self.graph_recognition_dev_model = graph_choice

            # Стиль агента
            saved_style = data.get("agent_style")
            if saved_style in ("focused", "balanced", "research"):
                self.agent_style = saved_style

            # Copilot routing
            saved_cp = data.get("copilot_modes")
            if isinstance(saved_cp, dict):
                self.copilot_modes = {k: bool(v) for k, v in saved_cp.items() if v}
            if isinstance(data.get("copilot_auto_bridge"), bool):
                self.copilot_auto_bridge = data["copilot_auto_bridge"]
            if isinstance(data.get("copilot_auto_bridge_cooldown"), int):
                self.copilot_auto_bridge_cooldown = max(
                    30, min(3600, data["copilot_auto_bridge_cooldown"]))

            # Пулы моделей (round-robin)
            saved_pools = data.get("model_pools")
            if isinstance(saved_pools, dict):
                pools = {}
                for name, pool in saved_pools.items():
                    if isinstance(pool, dict) and isinstance(pool.get("models"), list):
                        models = [str(m) for m in pool["models"] if m]
                        if models:
                            p = {
                                "models": models,
                                "index": int(pool.get("index", 0)) % len(models),
                                "timeout": int(pool.get("timeout", 45)),
                            }
                            # Per-model timeouts (если заданы)
                            mt = pool.get("model_timeouts")
                            if isinstance(mt, dict) and mt:
                                p["model_timeouts"] = {
                                    k: max(10, min(300, int(v)))
                                    for k, v in mt.items()
                                    if k in models
                                }
                            pools[name] = p
                self.model_pools = pools

            log.ok("stacks",
                   f"Конфигурация загружена из {self._path.name} "
                   f"({len(self._stacks)} стеков)")
        except Exception as e:
            log.warn("stacks", f"Не удалось загрузить конфиг: {e}")

    def save(self):
        """Сохранить конфигурацию на диск (атомарная запись)."""
        mm_to_save = self.mode_models
        data = {
            "stacks": {m: s.to_dict() for m, s in self._stacks.items()},
            "queue_order": self._queue_order,
            "reason": self._reason,
            "idle_power": self.idle_power,
            "mode_models": mm_to_save,
            "mode_models_locked": self.mode_models_locked,
            "group_models": self.group_models,
            "auto_rebalance": self.auto_rebalance,
            "show_resource_learn_activity": self.show_resource_learn_activity,
            "show_developer_tools": self.show_developer_tools,
            "graph_recognition_dev_model": self.graph_recognition_dev_model,
            "agent_style": self.agent_style,
            "copilot_modes": self.copilot_modes,
            "copilot_auto_bridge": self.copilot_auto_bridge,
            "copilot_auto_bridge_cooldown": self.copilot_auto_bridge_cooldown,
            "model_pools": self.model_pools,
            # Обратная совместимость: weights на верхнем уровне
            "weights": self.weights,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8")
            tmp.replace(self._path)
            log.ok("stacks",
                   f"Конфигурация сохранена в {self._path.name}")
        except Exception as e:
            log.warn("stacks", f"Не удалось сохранить: {e}")

