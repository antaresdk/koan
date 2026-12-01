"""
Unified Executor — единый исполнитель Koan.

Один рабочий поток обрабатывает все действия из PriorityQueue:
- Пользовательские сообщения (review → execute → verify)
- Фоновые задачи (reflect, task, review, learn, digest, ...)
- Системные (housekeep, audit, rebalance)

Все события эмитятся через SSEBus → GUI видит всё в реальном времени.

Preemption: если приходит более приоритетное действие — текущее
прерывается (для фоновых) или дожидается завершения шага (для user).

Архитектурный roadmap: docs/ROADMAP_v4_unified_loop.md
"""

from contextlib import nullcontext

import threading
import time

from body_continuation_host import _Suspended
from body_executor_lifecycle import _BodyWorkerCustody
from typing import Dict, Any, Optional, List, Tuple

from pathlib import Path

from logger import log
try:
    import requests.exceptions as _req_exc
except ImportError:
    _req_exc = None
from priority_queue import Priority, ActionItem, KoanPriorityQueue
from sse_bus import SSEBus

# TC-7c3: contour-aware execution primitives.
from contour_pool import ContourPool, SubmissionRejected
from contour_provider import resolve_model_for_contour
from koan_contour import (
    CONTOUR_CONSCIOUS,
    CONTOUR_SUBCONSCIOUS,
    load_contour_policy,
)
from model_gate import ModelGate, derive_lock_key

# Stage F: unified mode dispatch via registry (replaces if/elif chain)
try:
    from reflections.mode_registry import MODE_REGISTRY
except ImportError:
    MODE_REGISTRY = None


# ═══════════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════════

# Background mode → action_type mapping.
# Должен покрывать все mode == "background" режимы из mode_registry,
# иначе executor отбрасывает их с warn "Unknown action_type".
_BG_MODES = {
    "reflect", "task", "review", "context_process",
    "housekeep", "audit", "rebalance",
    "learn", "digest", "knowledge_process",
    "self_review", "research", "strategy",
    "monitor", "channel_sync", "device_patterns",
    "recipe_builder", "goals_planner", "device_learn",
}

MAX_REACT_STEPS = 25          # Макс шагов ReAct для user задач
MAX_BG_STEPS = 30             # Макс шагов для фоновых задач
MAX_CONTEXT_LEN = 28000       # Макс символов контекста
ANTI_LOOP_WINDOW = 6          # Окно для детекции зацикливания
MAX_CONSECUTIVE_ERRORS = 3    # Макс ошибок подряд до abort

_SCREENSHOT_HINT_WORDS = (
    "скрин", "экран", "screenshot", "screen", "look",
    "что на экране", "что видно", "что на телефоне", "что на планшете",
    "покажи экран",
)
_COMPUTER_TARGET_WORDS = (
    "праймари", "primary", "комп", "компа", "компьютер", "компьютера",
    "пк", "pc", "desktop", "ноут", "ноутбук", "laptop",
    "локальн", "local", "этот компьютер", "этого компьютера",
    "твой экран", "твоего экрана", "у тебя на экране", "на праймари",
)
_ORIGIN_DEVICE_WORDS = (
    "телефон", "смартфон", "android", "iphone", "планшет",
    "на телефоне", "с телефона", "моем телефоне", "моего телефона",
    "удаленн", "remote device", "origin device",
)


def _classify_satellite_screen_target(message: str) -> Optional[str]:
    """Classify screenshot target for messages coming from a satellite.

    Returns:
        "computer_device" — user explicitly asks about a computer/primary device screen
        "origin_device" — user asks about the remote device/phone screen
        None — message is not about a screenshot/screen
    """
    text = (message or "").strip().lower()
    if not text:
        return None
    if not any(word in text for word in _SCREENSHOT_HINT_WORDS):
        return None
    if any(word in text for word in _COMPUTER_TARGET_WORDS):
        return "computer_device"
    if any(word in text for word in _ORIGIN_DEVICE_WORDS):
        return "origin_device"
    return "origin_device"


def _build_satellite_origin_hint(message: str, origin_device: str,
                                 origin_device_name: str) -> str:
    """Build satellite-specific execution hint for the ReAct loop."""
    target = _classify_satellite_screen_target(message)
    lines = [
        "",
        "",
        "📱 ORIGIN DEVICE: Это сообщение пришло с УДАЛЁННОГО устройства "
        f'"{origin_device_name}" (id={origin_device}).',
        "Пользователь физически находится за ДРУГИМ устройством.",
    ]

    if target == "computer_device":
        lines.extend([
            "⚠️ Пользователь явно просит скрин с КОМПЬЮТЕРА / праймари, а не с телефона-источника.",
            "Сначала ориентируйся на список доступных relay-устройств с computer/primary-смыслом.",
            'Для такого запроса используй look(target="device", mode="read", device_hint="компьютер").',
            "Если online-компьютер ровно один, tool выберет его сам; если подходящих устройств несколько, "
            "покажи список и попроси уточнить.",
            f'НЕ используй look(target="device", target_device_id="{origin_device}") '
            "для этого сообщения — это экран телефона-источника, а не компьютера.",
            'НЕ подменяй этот запрос на look(target="desktop"): сначала разреши target как device.',
        ])
    elif target == "origin_device":
        lines.extend([
            "Если нужно посмотреть экран удалённого устройства пользователя, "
            f'используй look(target="device", mode="read", target_device_id="{origin_device}").',
            'НЕ используй look(target="desktop") для экрана пользователя — он снимает '
            "ЛОКАЛЬНЫЙ экран Koan.",
        ])
    else:
        lines.extend([
            "Если понадобится посмотреть экран удалённого устройства пользователя, "
            f'используй look(target="device", mode="read", target_device_id="{origin_device}").',
            'Если пользователь явно просит скрин с компьютера / праймари, '
            'используй look(target="device", mode="read", device_hint="компьютер").',
        ])

    return "\n".join(lines)


class PreemptionError(Exception):
    """Raised when current action is preempted by higher-priority work."""
    pass


# ═══════════════════════════════════════════════
#  Unified Executor
# ═══════════════════════════════════════════════

class UnifiedExecutor:
    """Единый исполнитель — один рабочий поток для всех действий Koan.

    Все действия (пользовательские сообщения, фоновые режимы, copilot)
    проходят через единую PriorityQueue. Приоритет определяет порядок,
    preemption прерывает низкоприоритетные задачи при поступлении высоких.

    Архитектура:
        PriorityQueue.pop() → execute(ActionItem) → SSEBus.emit()
    """

    def __init__(self, mind, queue: KoanPriorityQueue,
                 bus: SSEBus, reflections=None):
        """
        Args:
            mind: KoanConsciousness — LLM, tools, context, config.
            queue: KoanPriorityQueue — очередь действий.
            bus: SSEBus — шина событий.
            reflections: KoanReflections — фоновый движок (для mode execution).
        """
        self._mind = mind
        self._queue = queue
        self._bus = bus
        self._reflections = reflections

        self._stop = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._body_start_failure = None
        self._body_worker_custody = None
        self._body_continuation_host = None
        self._thread: Optional[threading.Thread] = None
        self._current_action: Optional[ActionItem] = None

        # Stats
        self._actions_completed = 0
        self._actions_failed = 0

        # ── TC-7c3: contour pool + model gate ────────────────────────
        # Примитивы координации для LLM-вызовов по контурам.
        # ModelGate сериализует вызовы к одной и той же модели
        # (одноконтурный fallback), ContourPool разводит по лэйнам
        # и даёт chat_hold для subconscious. Пул/гейт живут рядом
        # с существующим worker-thread — они используются
        # ReAct-циклом для LLM каллов, не вытесняя преемпцию
        # очереди.
        self._gate: ModelGate = ModelGate(default_capacity=1, lock_root=self._data_root())
        self._policy = self._load_policy()
        self._pool: ContourPool = self._build_pool()
        from mind.assembly_activity import ChatHolds
        from instruments_path import data_root
        self._chat_holds = ChatHolds(data_root(), self._pool)
        # cache: (contour, model) -> LLMProvider
        self._provider_cache: Dict[Tuple[str, str], Any] = {}
        self._provider_cache_lock = threading.Lock()

    # ── Lifecycle ──

    def start(self):
        """Запустить рабочий поток."""
        host = self._body_continuation_host
        if host is None:
            return self._start_worker()
        # Stop seals Q before waiting for this lifecycle interval. Construction
        # custody also prevents direct host close from finishing during startup.
        with self._lifecycle_lock:
            if host._stopped or host._stop_requested or self._queue._body_publication_stopped:
                raise RuntimeError("body-host-stopped")
            custody = self._body_worker_custody
            if custody is not None:
                if custody.thread is self._thread and self._thread is not None and self._thread.is_alive():
                    return
                raise RuntimeError("body-worker-launch-already-consumed")
            if (self._thread is not None or self._body_start_failure is not None
                    or self._pool._start_claimed):
                raise RuntimeError("body-existing-worker-unowned")
            ticket = host._construction_ticket()
            pool, queue, controller = self._pool, self._queue, host._delivery_policy
            custody = self._body_worker_custody = _BodyWorkerCustody(host, ticket, pool, queue)
            try:
                result = self._start_worker(host, pool, custody)
            except BaseException:
                # Keep original custody until a later close proves actual exit.
                # Legacy failure records without this fresh custody stay UNKNOWN.
                self._body_start_failure = dict(host=host, ticket=ticket, pool=pool,
                    thread=self._thread, custody=custody, cleanup_error=None)
                queue._seal_body_publication()
                self._stop.set()
                host._stop_publication(controller, queue)
                try:
                    pool.stop(timeout=0.)
                except BaseException as error:
                    self._body_start_failure['cleanup_error'] = type(error).__name__
                raise
            else:
                return result

    def _start_worker(self, host=None, pool=None, custody=None):
        if self._thread and self._thread.is_alive():
            return
        # TC-7c3: pool started before worker so submit() works
        # из worker-thread без рейса.
        try:
            (self._pool if pool is None else pool).start()
        except Exception as e:
            if host is not None:
                raise
            log.warn("executor", f"contour pool start failed: {e}")
        if host is None:
            self._stop.clear()
        else:
            with host._cv:
                with host._admission_mutex:
                    with self._queue._lock:
                        if (self._body_continuation_host is not host or host._stopped
                                or host._stop_requested or self._queue._body_publication_stopped):
                            raise RuntimeError("body-host-stopped")
                        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker if custody is None else lambda: custody.run(self._worker),
            daemon=True, name="koan-executor")
        if custody is not None:
            custody.thread = self._thread
        self._thread.start()
        log.ok("executor", "Unified Executor запущен")

    def _drain_body_workers(self, host, timeout):
        deadline = time.monotonic()+timeout
        self._queue._seal_body_publication()
        self._stop.set()
        custody = self._body_worker_custody
        if custody is not None:
            try:
                custody.pool.stop(timeout=0.)
            except BaseException:
                return False
        if not self._lifecycle_lock.acquire(timeout=max(0., deadline-time.monotonic())):
            return False
        try:
            custody = self._body_worker_custody
            failure = self._body_start_failure
            if failure is not None and failure.get('custody') is not custody:
                return False
            if custody is None:
                def unused():
                    return (failure is None and self._thread is None
                            and self._pool._start_claimed is False
                            and all(not lane._workers for lane in self._pool._lanes.values()))
                if not unused():
                    return False
                # Seal an unused pool too. A concurrent direct pool start must
                # not be adopted just because stop happened to drain it.
                try:
                    return (self._pool.stop(timeout=max(0., deadline-time.monotonic())) is True
                            and unused())
                except BaseException:
                    return False
            if (custody.host is not host or custody.pool is not self._pool
                    or custody.queue is not self._queue):
                return False
            if custody.released:
                return True
            if custody.thread is not self._thread:
                return False
            try:
                drained = custody.drain(max(0., deadline-time.monotonic()))
            except BaseException:
                return False
            # An action still in flight means a worker has not exited, even one
            # running outside the pool: close must not revoke its claimed row.
            if drained is not True or getattr(self, '_current_action', None) is not None:
                return False
            if host._finish_worker_drain(custody, deadline) is not True:
                return False
            self._thread = None
            return True
        finally:
            self._lifecycle_lock.release()

    def stop(self, timeout=10.0):
        """Остановить рабочий поток; incomplete Body drain retains ownership."""
        host = self._body_continuation_host
        if host is not None:
            self._queue._seal_body_publication()
            self._stop.set()
            # Host/controller close invokes worker drain before backend cleanup.
            # Do not hold lifecycle here: the drain hook owns that interval.
            return host.close(timeout) is True
        self._queue.close_user_images()
        managed = getattr(self._mind, "body_image_runtime", None)
        if managed is not None:
            managed.close()
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None
        # TC-7c3: stop pool after worker exits.
        try:
            self._pool.stop(timeout=5.0)
        except Exception as e:
            log.warn("executor", f"contour pool stop failed: {e}")
        log.ok("executor", "Unified Executor остановлен")

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def current_action(self) -> Optional[ActionItem]:
        return self._current_action

    # ══════════════════════════════════════════
    #  TC-7c3 · Contour-aware execution helpers
    # ══════════════════════════════════════════

    def _data_root(self) -> Optional[Path]:
        try:
            tools = getattr(self._mind, "tools", None)
            if tools is not None:
                return Path(tools.data_root)
        except Exception:
            pass
        return None

    def _default_model(self) -> str:
        try:
            return str(getattr(self._mind, "model", "") or "")
        except Exception:
            return ""

    def _load_policy(self):
        """Подгрузить contour policy один раз при старте."""
        dr = self._data_root()
        try:
            return load_contour_policy(
                dr if dr is not None else Path("."),
                default_model=self._default_model(),
            )
        except Exception as e:
            log.warn("executor", f"contour policy load failed: {e}")
            return None

    def _build_pool(self) -> ContourPool:
        """Собрать ContourPool из загруженной policy.

        Если policy недоступна — fallback `{conscious:1, subconscious:1}`.
        """
        sizes: Dict[str, int] = {
            CONTOUR_CONSCIOUS: 1, CONTOUR_SUBCONSCIOUS: 1,
        }
        if self._policy:
            for name, cfg in self._policy.items():
                try:
                    mp = int(getattr(cfg, "max_parallel", 1) or 1)
                    sizes[name] = max(1, mp)
                except Exception:
                    pass
        return ContourPool(sizes, gate=self._gate)

    @property
    def pool(self) -> ContourPool:
        """Контурный пул (для тестов / диагностики)."""
        return self._pool

    @property
    def gate(self) -> ModelGate:
        """ModelGate — сериализатор по имени модели."""
        return self._gate

    def chat_hold(self) -> None:
        """Приостановить subconscious-лэйн (фон уступает GUI)."""
        try:
            self._chat_holds.hold()
        except Exception as e:
            log.warn("executor", f"chat_hold failed: {e}")

    def resume(self) -> None:
        """Возобновить приостановленные лэйны."""
        try:
            self._chat_holds.resume()
        except Exception as e:
            log.warn("executor", f"resume failed: {e}")

    def resolve_model(
        self,
        contour: str,
        *,
        task_model: str = "",
    ) -> str:
        """Какое имя модели будет использовано для (contour, task_model)."""
        return resolve_model_for_contour(
            contour,
            task_model=task_model,
            policy=self._policy,
            data_root=self._data_root(),
            default_model=self._default_model(),
        )

    def provider_for(self, contour: str, *, task_model: str = ""):
        """LLMProvider под (contour, model). Кешируется по (contour, model).

        Возвращает None если что-то пошло не так (caller должен
        фолбэкнуться на ``mind.llm_provider``).
        """
        try:
            from llm_provider import create_provider
        except Exception:
            return None
        model = self.resolve_model(contour, task_model=task_model)
        key = (contour, model)
        with self._provider_cache_lock:
            cached = self._provider_cache.get(key)
            if cached is not None:
                return cached
        try:
            base_cfg = dict(getattr(self._mind, "config", {}) or {})
            if model:
                base_cfg["model"] = model
            prov = create_provider(base_cfg)
        except Exception as e:
            log.warn("executor", f"provider_for {key} failed: {e}")
            return None
        with self._provider_cache_lock:
            # Возможно гонка — проверяем ещё раз.
            existing = self._provider_cache.get(key)
            if existing is not None:
                return existing
            self._provider_cache[key] = prov
        return prov

    def run_in_contour(
        self,
        contour: str,
        worker,
        *,
        task_model: str = "",
        priority: str = "normal",
        label: str = "",
        timeout: Optional[float] = None,
        _body_binding=None,
    ):
        """Запустить ``worker`` в нужном контуре, дождаться результата.

        Сериализация по модели обеспечивается ModelGate'ом
        (одинаковый ``lock_key`` → последовательное выполнение,
        даже из разных контуров).

        Args:
            contour:    "conscious" | "subconscious".
            worker:     callable() -> Any.
            task_model: pin модели (см. resolve_model).
            priority:   "high"|"normal"|"low".
            label:      человекочитаемая метка для логов.
            timeout:    сек; None = ждать вечно. Истёк → TimeoutError.
        """
        host, ticket, construction = self._body_continuation_host, None, None
        if _body_binding is not None and _body_binding.graph is not None:
            if host is None:
                raise RuntimeError('body-host-unavailable')
            lock_key = host.graph(_body_binding).model_gate_key
        else:
            model = self.resolve_model(contour, task_model=task_model)
            lock_key = derive_lock_key(model)
        pool = self._pool
        if _body_binding is not None:
            if host is None:
                raise RuntimeError("body-host-unavailable")
            construction = host._construction_ticket()
        try:
            if _body_binding is not None:
                worker, ticket = host.submission(_body_binding, worker)
            try:
                item = pool.submit(
                    contour, worker, priority=priority, label=label, lock_key=lock_key)
            except SubmissionRejected:
                if ticket is not None:
                    host._release(ticket)
                raise
            # Other exceptions may follow an insertion; retain the callback
            # ticket until its original finally, never infer non-dispatch.
            if ticket is not None:
                host._record_submission(ticket, pool, item, worker)
        finally:
            if construction is not None:
                host._release(construction)
        if not item.done_event.wait(timeout=timeout):
            if _body_binding is not None:
                _body_binding.abandoned = True
            raise TimeoutError(
                f"run_in_contour({contour}, label={label!r}) "
                f"timed out after {timeout}s")
        if item.error is not None:
            raise item.error
        return item.result

    # ── Worker Loop ──

    def _worker(self):
        """Основной рабочий цикл: pop → execute → repeat."""
        log.ok("executor", "Worker thread started")
        while not self._stop.is_set():
            action = self._queue.pop(timeout=2.0)
            if not action:
                continue

            self._current_action = action
            retained = getattr(action, '_body_bound_entry', None)
            bound_classified = retained is not None
            entry = None
            host = binding = None
            worker_ticket = None
            try:
                entry = self._chat_body_entry(action, _retained_entry=retained)
                bound_classified = bound_classified or entry is not None
                if entry is not None:
                    host, binding, client = self._check_chat_body_entry(entry)
                if binding is not None:
                    worker_ticket = host._ticket(binding, profile=False)
                def started():
                    if entry is not None:
                        self._check_chat_body_entry(entry, _links_only=True)
                    self._bus.emit_action_start(
                        action.id, action.action_type,
                        channel=action.channel, priority=action.priority.name)
                if binding is not None:
                    host.failure_publication(binding, started)
                else:
                    started()
                turn = self._chat_holds.turn() if action.action_type == "user_message" else nullcontext()
                with turn:
                    if entry is not None:
                        self._execute(action, _body_entry=entry)
                    else:
                        self._execute(action)
                if entry is not None:
                    self._check_chat_body_entry(entry, _links_only=True)
                if binding is not None and (binding.cancelled or binding.abandoned):
                    continue
                def completed():
                    if entry is not None:
                        self._check_chat_body_entry(entry, _links_only=True)
                    self._queue.complete(action.id, result=action.result)
                    self._bus.emit_action_complete(
                        action.id, action.action_type,
                        channel=action.channel,
                        result=action.result,
                    )
                    self._actions_completed += 1
                if binding is not None:
                    host.completed_publication(binding, completed)
                else:
                    completed()
            except _Suspended:
                continue
            except PreemptionError:
                log.action("executor",
                           f"Action #{action.id} ({action.action_type}) preempted")
                # Action already re-queued by _check_preemption
                continue
            except Exception as e:
                if bound_classified:
                    self._stop_chat_body_entry(entry if entry is not None else retained)
                    continue
                def failed(error=e):
                    log.warn("executor",
                             f"Action #{action.id} ({action.action_type}) failed: {error}")
                    self._queue.complete(action.id, error=str(error))
                    self._bus.emit_action_complete(
                        action.id, action.action_type,
                        channel=action.channel, error=str(error),
                    )
                    self._actions_failed += 1
                if binding is not None:
                    try:
                        host.failure_publication(binding, failed)
                    except Exception:
                        continue
                else:
                    failed()
            finally:
                try:
                    action.close_user_image()
                    self._current_action = None
                finally:
                    if worker_ticket is not None:
                        host._release(worker_ticket)

        log.ok("executor", "Worker thread stopped")

    # ── Execute Dispatch ──

    def _execute(self, action: ActionItem, *, _body_entry=None):
        """Диспетчеризация: определить тип и выполнить."""

        entry = (_body_entry if _body_entry is not None
                 else self._chat_body_entry(action, _invoke=True))
        host, binding, client = (self._check_chat_body_entry(entry, _invoke=True)
                                 if entry is not None else (None, None, None))
        if binding is not None:
            try:
                with host.worker_operation(binding):
                    host.validate(binding)
                    if binding.resuming:
                        return self._continue_body_chat(binding)
                    return self._execute_dispatch(action)
            except _Suspended:
                if binding.resuming:
                    host.abort(binding)
                raise
            except BaseException:
                self._stop_chat_body_entry(entry)
                host.abort(binding)
                raise
        return self._execute_dispatch(action)

    def _execute_dispatch(self, action):
        at = action.action_type

        if at == "user_message":
            self._handle_user_message(action)

        elif at == "execute":
            self._execute_react(action)

        elif at in _BG_MODES:
            self._execute_background(action)

        else:
            log.warn("executor", f"Unknown action_type: {at}")

    # ══════════════════════════════════════════
    #  User Message → Execute
    # ══════════════════════════════════════════

    def _handle_user_message(self, action: ActionItem):
        """Обработка сообщения пользователя: сразу в ReAct."""
        message = action.payload.get("message", "")
        images = action.payload.get("images")
        gui_prompt = action.payload.get("gui_prompt", "")

        # ── Copilot routing: если chat маршрутизирован через Copilot ──
        entry = self._chat_body_entry(action)
        host, binding, client = self._check_chat_body_entry(entry) if entry is not None else (None, None, None)
        try:
            copilot_routed = self._reflections and self._reflections.is_copilot_routed("chat")
        except Exception:
            if entry is None:
                raise
            self._stop_chat_body_entry(entry)
            raise _Suspended() from None
        if entry is not None:
            self._check_chat_body_entry(entry)
        if copilot_routed:
            if binding is not None:
                # Q-171 a: a route changed to Copilot is a refused right, not a pause.
                self._stop_chat_body_entry(entry)
                raise RuntimeError('body-copilot-route')
            if action._user_image_lease is not None:
                action.close_user_image()
                from user_image_ingress import UserImageError
                raise UserImageError(403, "image_copilot_route")
            self._execute_copilot_chat(action, message)
            return

        # ── Satellite origin context ──
        origin_device = action.payload.get("origin_device", "")
        origin_device_name = action.payload.get("origin_device_name", "")
        if origin_device:
            origin_hint = _build_satellite_origin_hint(
                message=message,
                origin_device=origin_device,
                origin_device_name=origin_device_name,
            )
            gui_prompt = (gui_prompt or "") + origin_hint

        # Все сообщения идут через ReAct (без ревьюера)
        self._execute_react_loop(
            action, message,
            max_steps=MAX_REACT_STEPS,
            images=images or [],
            gui_prompt=gui_prompt,
        )

    def _execute_copilot_chat(self, action: ActionItem, message: str):
        """Перенаправить чат-сообщение в очередь Copilot и ждать ответ.

        SSE-соединение остаётся открытым: GUI показывает статус ожидания,
        пользователь идёт в VS Code и говорит Copilot о сообщении.
        Когда copilot_queue_complete() вызван, ответ стримится назад в GUI.
        """
        aid = action.id
        channel = action.channel
        feed = self._bus._feed

        # Оригинальное сообщение пользователя (без context_prefix)
        user_msg = action.payload.get("user_message", "") or message

        # Build conversation context from recent feed
        conv_history = []
        if feed:
            try:
                from agent_base import build_conversation_history
                conv_history = build_conversation_history(feed)
            except Exception:
                pass

        # Get response language from config
        resp_lang = "Russian"
        try:
            resp_lang = self._mind.config.get("response_language", "Russian")
        except Exception:
            pass

        # Build GUI system prompt so Copilot can evaluate its quality
        system_prompt = ""
        try:
            system_prompt = self._mind._get_agent_system_prompt(
                task_hint=user_msg)
        except Exception:
            pass

        # Select relevant tool schemas for this task
        tool_schemas = []
        try:
            tool_schemas = self._mind.tools.tool_selector.get_schemas(
                user_msg, mode="chat")
        except Exception:
            pass

        # Enqueue to copilot queue
        # title — чистое сообщение пользователя (для видимости в очереди)
        # description — полное сообщение с контекстом (для обработки)
        item = self._reflections.copilot_queue_add(
            mode="chat",
            title=user_msg[:80],
            description=message,
            context={
                "mode": "chat",
                "user_message": user_msg,
                "message": message,
                "conversation_history": conv_history[-10:],
                "response_language": resp_lang,
                "system_prompt": system_prompt,
                "tool_schemas": tool_schemas,
            }
        )

        if not item:
            self._bus.emit_token(
                "⚠️ Очередь Copilot переполнена. Попробуйте позже.",
                action_id=aid, channel=channel)
            self._bus.emit_done(action_id=aid, channel=channel)
            return

        item_id = item["id"]

        # Register waiter BEFORE sending status to prevent race condition
        wait_event = self._reflections.copilot_chat_register_waiter(item_id)

        # Notify user — waiting state
        self._bus.emit_token(
            "⏳ Сообщение отправлено. Ожидание ответа от Copilot...\n\n",
            action_id=aid, channel=channel)

        log.ok("executor",
               f"Chat queued for Copilot [{item_id}]: {message[:50]}")

        # ── Block-wait for Copilot response ──
        # The GUI SSE handler (_h_feed_send) sends keepalives on its own
        # (sub.get(timeout=30) → _sse_keepalive), so the connection stays alive.
        # The executor worker thread blocks here — this is OK because
        # when Copilot is the main provider, there's nothing else to execute.
        _WAIT_TIMEOUT = 600       # 10 minutes max
        _HEARTBEAT_INTERVAL = 15  # Status update every 15s
        _waited = 0

        while _waited < _WAIT_TIMEOUT:
            if wait_event.wait(timeout=_HEARTBEAT_INTERVAL):
                break  # Result is ready!
            _waited += _HEARTBEAT_INTERVAL
            # Periodic status update to show the GUI we're still alive
            _mins = _waited // 60
            _secs = _waited % 60
            if _mins:
                _time_str = f"{_mins}м {_secs}с"
            else:
                _time_str = f"{_secs}с"
            self._bus.emit_token(
                f"\r⏳ Ожидание ответа от Copilot... ({_time_str})\n",
                action_id=aid, channel=channel)

        if wait_event.is_set():
            # ── Got response from Copilot! ──
            raw_result = self._reflections.copilot_chat_get_result(item_id)

            # Extract response text
            response = raw_result
            if raw_result:
                try:
                    import json as _json
                    parsed = _json.loads(raw_result)
                    if isinstance(parsed, dict):
                        response = (parsed.get("response", "")
                                    or parsed.get("text", "")
                                    or parsed.get("answer", "")
                                    or parsed.get("summary", "")
                                    or raw_result)
                except (ValueError, TypeError):
                    pass

            if not response or not response.strip():
                response = "⚠️ Нет ответа от Copilot."

            # Stream response to GUI
            self._bus.emit_token(response,
                                action_id=aid, channel=channel)
            self._bus.emit_done(action_id=aid, channel=channel)

            # Save to feed
            if feed:
                _title = response.replace("\n", " ").strip()
                if len(_title) > 120:
                    _title = _title[:120] + "…"
                feed.push("koan_response", _title, response, source="koan",
                          chain=action.payload.get("chain"),
                          contexts=action.payload.get("contexts"))

            # Update conversation history
            self._mind.context.add_to_history("koan", response)
            log.ok("executor",
                   f"Copilot chat response received [{item_id}]: "
                   f"{len(response)} chars")
        else:
            # ── Timeout — ответ не пришёл ──
            self._reflections.copilot_chat_get_result(item_id)  # cleanup
            self._bus.emit_token(
                "\n\n⚠️ Время ожидания истекло (10 мин). "
                "Ответ появится в ленте, когда Copilot ответит.",
                action_id=aid, channel=channel)
            self._bus.emit_done(action_id=aid, channel=channel)
            log.warn("executor",
                     f"Copilot chat timeout [{item_id}]: {message[:50]}")

    # ══════════════════════════════════════════
    #  ReAct Loop (LLM → tool → result → LLM)
    # ══════════════════════════════════════════

    def _execute_react(self, action: ActionItem):
        """ReAct из ActionItem (для sub-tasks из очереди)."""
        task = action.payload.get("task", "")
        max_steps = action.payload.get("max_steps", MAX_REACT_STEPS)
        images = action.payload.get("images")
        gui_prompt = action.payload.get("gui_prompt", "")

        self._execute_react_loop(action, task, max_steps=max_steps,
                                 images=images, gui_prompt=gui_prompt)  # type: ignore[arg-type]

    def _chat_body_entry(self, action, *, _retained_entry=None, _invoke=False):
        from body_continuation_host import _RetainedEntry
        entry = (_retained_entry if _retained_entry is not None
                 else getattr(action, '_body_bound_entry', None))
        if entry is None:
            host = self._body_continuation_host
            binding = host.binding(action) if host is not None else None
            if binding is None:
                return None
            entry = getattr(binding, '_retained_entry', None)
        if type(entry) is not _RetainedEntry or entry.action is not action:
            self._stop_chat_body_entry(entry)
            raise _Suspended()
        self._check_chat_body_entry(entry, _invoke=_invoke)
        return entry

    def _stop_chat_body_entry(self, entry):
        from body_continuation_host import _RetainedEntry
        from body_policy_owner import _Controller
        # Stop only the original bind-time owner, even after every live link
        # has changed. Mutable cross-links are validation, never stop custody.
        if (type(entry) is _RetainedEntry and entry.executor is self
                and type(entry.controller) is _Controller):
            entry.controller._local_stop()

    def _check_chat_body_entry(self, entry, *, _links_only=False, _invoke=False):
        from body_continuation_host import _Host, _Binding, _Client, _RetainedEntry
        from body_policy_owner import _Controller
        refused = False
        try:
            if type(entry) is not _RetainedEntry:
                raise RuntimeError('body-host-entry')
            host, binding, client = entry
            def current():
                return (type(host) is _Host and type(binding) is _Binding
                        and type(client) is _Client and type(entry.controller) is _Controller
                        and entry.executor is self and host.executor is entry.executor
                        and host._delivery_policy is entry.controller
                        and self._body_continuation_host is host
                        and binding.action is entry.action and binding.host is host
                        and binding.client is client and client.binding is binding
                        and client.host is host
                        and binding.graph is entry.graph and client.graph is entry.graph
                        and entry.controller._graph is entry.graph
                        and getattr(entry.action, '_body_bound_entry', None) is entry)
            if not current():
                raise RuntimeError('body-host-entry')
            if not _links_only:
                try:
                    client._projection()
                    with host.authority._lifetime.enter_unowned(host.db), host.authority._gate:
                        host._validate(binding, {'runnable', 'executing'} if binding.resuming else None)
                except Exception:
                    # Q-171 a: at invoke, an intact entry whose authority is refused
                    # (revoked, route or profile changed) ends with a visible refusal.
                    # A broken link or a binding gone from the registry still suspends.
                    refused = _invoke and current() and host.binding(entry.action) is binding
                    raise
            if not current():
                raise RuntimeError('body-host-entry')
        except Exception:
            self._stop_chat_body_entry(entry)
            if refused:
                raise RuntimeError('body-policy-refused') from None
            raise _Suspended() from None
        return host, binding, client

    def _execute_react_loop(self, action: ActionItem, task: str,
                            max_steps: int = MAX_REACT_STEPS,
                            images: list = None,
                            gui_prompt: str = ""):
        """Агентский цикл ReAct: LLM → один tool → результат → LLM → ...

        Главный рабочий метод. Заменил agent_loop() из agent_service.py,
        удалённого в b756829. Эмитирует все события через SSEBus.
        """
        mind = self._mind
        aid = action.id
        channel = action.channel
        feed = self._bus._feed
        entry = self._chat_body_entry(action)
        host, binding, client = entry if entry is not None else (None, None, None)
        if entry is not None:
            self._check_chat_body_entry(entry)

        if binding is not None and binding.graph is not None:
            # Fixed graph execution has no live prompt/provider/action-runner
            # construction side path. Telemetry below belongs to ordinary chat.
            try:
                self._execute_react_via_agent_executor(action, task, max_steps, images,
                    gui_prompt, mind, aid, channel, feed, _body_entry=entry)
            except Exception:
                self._stop_chat_body_entry(entry)
                raise _Suspended() from None
            return

        # Activate chat-specific LLM provider if configured
        _chat_switched = False
        if channel in ("user", "satellite") and hasattr(mind, 'activate_chat_provider'):
            _chat_switched = mind.activate_chat_provider()

        if action._user_image_lease is not None:
            try:
                action._user_image_lease.validate()
            except BaseException:
                action.close_user_image()
                if _chat_switched:
                    mind.restore_chat_provider()
                raise

        # Reset auto-subtask counter for this task
        mind.tools._auto_subtask_count = 0

        # ── llm_actions: каноническая запись для каждого ответа в чате ──
        # Согласно unified_llm_action_pipeline.md: ответ пользователю —
        # равноправный llm_action (mode="chat", source=gui|satellite).
        action_handle = None
        try:
            runner = getattr(getattr(mind, "tools", None),
                             "action_runner", None)
            if runner is not None:
                _src = "gui" if channel == "user" else (channel or "background")
                action_handle = runner.start(
                    mode="chat",
                    kind="text",
                    source=_src,
                    goal=(task or "")[:200],
                    title=(task or "chat")[:120],
                    prompt_context={"user_prompt": task,
                                     "gui_prompt": gui_prompt},
                )
                action_handle.mark_executing()
        except Exception:
            action_handle = None

        try:
            if entry is not None:
                self._check_chat_body_entry(entry)
            # All modern models support native tool_calls. The legacy
            # generate-API loop was removed 2026-04-19 (see
            # docs/CHAT_API_MIGRATION.md Stage 7).
            if binding is not None:
                binding.action_handle = action_handle
            self._execute_react_via_agent_executor(
                action, task, max_steps, images,
                gui_prompt, mind, aid, channel, feed, _body_entry=entry)
            if action_handle is not None and binding is None:
                try:
                    action_handle.complete()
                except Exception:
                    pass
        except Exception as _react_err:
            if entry is not None:
                self._check_chat_body_entry(entry)
                self._stop_chat_body_entry(entry)
                raise _Suspended() from None
            # Emit error + done so SSE clients don't hang
            log.warn("executor",
                      f"ReAct loop error: {_react_err}")
            def error_publication(error=_react_err):
                self._bus.emit_token(
                    "\n\n⚠️ Не удалось завершить ответ из-за ошибки обработки.\n",
                    action_id=aid, channel=channel)
                self._bus.emit_done(action_id=aid, channel=channel)
                if action_handle is not None:
                    try:
                        action_handle.fail(error=str(error))
                    except Exception:
                        pass
            if binding is not None:
                try:
                    host.publication(binding, error_publication)()
                except Exception:
                    raise _Suspended() from None
            else:
                error_publication()
            raise
        finally:
            action.close_user_image()
            if _chat_switched:
                mind.restore_chat_provider()


    # ══════════════════════════════════════════
    #  Chat-API ReAct path (via unified AgentExecutor)
    # ══════════════════════════════════════════

    def _execute_react_via_agent_executor(
        self, action, task, max_steps, images,
        gui_prompt, mind, aid, channel, feed, *, _body_entry=None,
    ):
        """ReAct loop via chat-API + unified AgentExecutor.

        Preferred path when ``model_compat.native_tool_calls == True``.
        Builds the same system prompt as ``__react_loop_inner`` but drives
        the loop through ``AgentExecutor`` with ``SSEBusAdapter`` callbacks.
        """
        # ── Tool selection (drives both schemas and prompt overview) ──
        # Single source of truth: ToolSelector picks the relevant subset
        # for THIS turn (CORE + keyword + RAG). The same set is used to:
        #   (1) build native tool schemas passed to the LLM,
        #   (2) filter the TOOLS overview in the system prompt
        #       (no 60+ entity types dumped for "open notepad").
        # NOTE: mode="" intentionally — Layer 3.5 in chat-mode would mass-
        # include every dynamic entity + plugin, defeating the point.
        entry = _body_entry if _body_entry is not None else self._chat_body_entry(action)
        host, binding, client = entry if entry is not None else (None, None, None)
        selected_tool_names: List[str] = []
        if entry is not None:
            self._check_chat_body_entry(entry)
        if binding is not None and binding.graph is not None:
            graph = host.graph(binding)
            messages = graph.initial_messages()
            tools = graph.schemas()
            system = messages[0]['content']
            agent, adapter, callbacks = self._build_chat_agent(
                action, max_steps, mind, aid, channel, feed, _body_entry=entry)
            self._run_chat_agent(action, agent, adapter, callbacks, messages,
                tools, system, max_steps, _body_entry=entry)
            return
        if entry is not None:
            selected_tool_names = ['body_request']
        else:
            try:
                ts = getattr(mind.tools, "tool_selector", None)
                if ts:
                    from tools.tool_selector import CHAT_ALWAYS
                    selected_tool_names = ts.select(task, mode="", max_tools=30, always=CHAT_ALWAYS)
            except Exception as _sel_err:
                log.warn("executor", f"tool selection failed: {_sel_err}")
        allowed_tools_set = set(selected_tool_names) if selected_tool_names else None

        # ── System prompt (same construction as legacy path) ──
        system = mind._get_agent_system_prompt(
            task_hint=task, allowed_tools=allowed_tools_set,
            **({'_continuation_client': client} if entry is not None else {}),
        )
        if gui_prompt:
            system = f"{system}\n\n{gui_prompt}"

        # RAG context
        vs = getattr(mind.tools, "vector_store", None) if entry is None else None
        if vs and vs.ready:
            try:
                import concurrent.futures as _cf_rag
                with _cf_rag.ThreadPoolExecutor(max_workers=1) as _rag_ex:
                    _rag_fut = _rag_ex.submit(
                        vs.get_context_for_query, task, 3)
                    rag_context = _rag_fut.result(timeout=5)
                if rag_context:
                    system = f"{system}\n\n{rag_context}"
            except Exception:
                pass

        # Few-shot error examples
        el = getattr(mind.tools, "error_learner", None) if entry is None else None
        if el:
            try:
                few_shot = el.get_few_shot_examples(task_desc=task, top_k=3)
                if few_shot:
                    system = f"{system}\n\n{few_shot}"
            except Exception:
                pass

        # Task intelligence
        try:
            r = mind.tools.reflections if entry is None else None
            if r and hasattr(r, "_build_task_intelligence_context"):
                task_intel = r._build_task_intelligence_context(task)
                if task_intel:
                    system = f"{system}\n\n{task_intel}"
        except Exception:
            pass

        system += (
            "\n\n⚠️ ВАЖНО: Можешь вызывать несколько инструментов за раз."
            "\nОни выполнятся последовательно. Если один упадёт — "
            "остальные НЕ выполнятся."
            "\nПоэтому ставь сначала проверки (read_file, list_dir), "
            "потом действия."
        )

        mind.context.add_to_history("user", task)
        mind.tools._task_context = task[:200]

        # Conversation history: the feed stream with the last exchange pinned, or the
        # conversation only, as the person set the chat's mode (chat_pipeline).
        _history_prefix = ""
        if entry is None and feed and channel != "satellite":
            try:
                from chat_pipeline import build_chat_history, chat_mode
                from eyes_context import read as eyes_now
                _history_prefix = build_chat_history(
                    feed, chat_mode(getattr(mind, "config", None)),
                    current=(action.payload or {}).get("user_message") or task,
                    eyes=eyes_now())
            except Exception:
                pass

        # Tool recommendations via RAG
        _tool_hint = ""
        try:
            ts = getattr(mind.tools, "tool_selector", None) if entry is None else None
            if ts:
                _tool_hint = ts.recommend(task, top_k=10)
        except Exception:
            pass

        # Build initial chat-format messages
        user_content = (
            _history_prefix
            + f"Сообщение пользователя: {task}\n\n"
            + (_tool_hint + "\n\n" if _tool_hint else "")
            + "Если это вопрос или беседа — ответь текстом, БЕЗ инструментов.\n"
            "Если нужно действие — вызови инструмент сразу, не рассуждай.\n"
            "Когда закончишь — дай финальный ответ."
        )
        messages: List[Dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]

        # Vision: attach images only to the user message on step 1
        # (AgentExecutor doesn't fan out images by step — inject once)
        if images and action._user_image_lease is None:
            compat = getattr(mind, "model_compat", {})
            if compat.get("supports_vision"):
                messages[-1]["images"] = images

        # Tools schema (native). Reuses the selection computed above so
        # the prompt overview and the tool schemas always match.
        tools: List[Dict] = []
        if entry is not None:
            self._check_chat_body_entry(entry)
            tools = mind.tools.get_ollama_tools(['body_request'], _continuation_client=client)
        elif selected_tool_names:
            try:
                tools = mind.tools.get_ollama_tools(selected_tool_names)
            except Exception as _tools_err:
                log.warn("executor", f"tool schema build failed: {_tools_err}")
                tools = []

        agent, adapter, callbacks = self._build_chat_agent(
            action, max_steps, mind, aid, channel, feed, _body_entry=entry)
        self._run_chat_agent(action, agent, adapter, callbacks, messages,
                             tools, system, max_steps, _body_entry=entry)

    def _build_chat_agent(self, action, max_steps, mind, aid, channel, feed,
                          *, adapter_state=None, _body_entry=None):
        from agent_executor_v2 import AgentExecutor, AgentConfig
        from sse_bus_adapter import SSEBusAdapter
        from llm_call_wrapper import make_gui_llm_fn, make_bound_llm_fn
        entry = _body_entry if _body_entry is not None else self._chat_body_entry(action)
        host, binding, client = entry if entry is not None else (None, None, None)
        if entry is not None:
            self._check_chat_body_entry(entry)
        graph = host.graph(binding) if binding is not None and binding.graph is not None else None
        # Adapter: SSE events + GUI heuristics
        adapter = SSEBusAdapter(
            bus=self._bus, mind=(None if graph is not None else mind), feed=feed, action=action,
            channel=channel, aid=aid, max_steps=max_steps,
            _bound_nudge=(graph.nudge() if graph is not None else None),
        )

        # LLM callable: chat(messages, tools) with pool rotation
        llm_fn = (make_bound_llm_fn(host, binding) if graph is not None else
            make_gui_llm_fn(mind, channel, aid, self._bus,
            user_image_lease=action._user_image_lease,
            _continuation_invoke=(lambda call: host.invoke_attempt(binding, call))
                if binding is not None else None))

        # Tool callable: inject action_id for ask_user/SSE routing
        def _tool_fn(name: str, args: Dict, *, body_image_scope=None) -> Any:
            if graph is not None:
                self._check_chat_body_entry(entry)
                return host.invoke_bound_tool(binding, name, args,
                    body_image_scope=body_image_scope)
            mind.tools._current_action_id = aid
            try:
                if entry is not None:
                    self._check_chat_body_entry(entry)
                return mind.tools.call_body_owned(name, args, body_image_scope,
                    _continuation_client=client)
            finally:
                mind.tools._current_action_id = None

        # Preemption via interrupt_fn
        def _interrupted() -> bool:
            return self._should_preempt(action)

        # Build AgentExecutor — wire to UnifiedExecutor so each LLM
        # step is dispatched through ``run_in_contour`` (cross-contour
        # scheduling + same-model serialization via ModelGate).
        cfg = AgentConfig(
            max_steps=max_steps,
            max_tool_calls_per_step=5,  # allow sequential tools from one LLM response
            max_consecutive_errors=4,   # matches MAX_CONSECUTIVE_ERRORS
        )
        action_contour = (
            getattr(action, "metadata", {}) or {}
        ).get("contour") or "conscious"
        agent = AgentExecutor(
            llm_fn=llm_fn, tool_fn=_tool_fn, config=cfg,
            body_screen_text_delivery=(None if binding is not None or action._user_image_lease is not None
                                       else getattr(mind, "body_screen_text_delivery", None)),
            body_image_delivery=(None if binding is not None or action._user_image_lease is not None
                                 else getattr(mind, "body_image_delivery", None)),
            unified_executor=(host.contour(binding) if binding else self),
            contour=action_contour,
        )

        if adapter_state is not None:
            adapter.restore_state(adapter_state)
        callbacks = {name: getattr(adapter, name) for name in (
            'on_step', 'on_tool_call', 'on_tool_result', 'on_content',
            'on_before_llm', 'on_no_tool_calls', 'on_token')}
        if binding is not None:
            callbacks = {name: host.publication(binding, cb) for name, cb in callbacks.items()}
        callbacks['interrupt_fn'] = _interrupted
        return agent, adapter, callbacks

    def _continue_body_chat(self, binding):
        entry = self._chat_body_entry(binding.action,
            _retained_entry=getattr(binding, '_retained_entry', None))
        if entry is None or entry[1] is not binding:
            raise RuntimeError('body-host-entry')
        host, binding, client = self._check_chat_body_entry(entry)
        root = entry.controller
        try:
            state, adapter_state, descriptor = host.resume(binding)
            self._check_chat_body_entry(entry)
            action, mind = binding.action, self._mind
            graph = host.graph(binding) if binding.graph is not None else None
            if graph is not None:
                tools = graph.schemas()
                if descriptor['system'] != graph.initial_messages()[0]['content']:
                    raise RuntimeError('body-graph-descriptor')
            else:
                tools = mind.tools.get_ollama_tools(['body_request'], _continuation_client=client)
            agent, adapter, callbacks = self._build_chat_agent(
                action, descriptor['max_steps'], mind, action.id, action.channel,
                self._bus._feed, adapter_state=adapter_state, _body_entry=entry)
            self._run_chat_agent(action, agent, adapter, callbacks, state.messages,
                tools, descriptor['system'], descriptor['max_steps'], state=state, _body_entry=entry)
        except Exception:
            # A retained continuation never escapes into ordinary error handling.
            from body_policy_owner import _Controller
            try:
                host.abort(binding)
            except Exception:
                # Failed retirement remains unresolved custody for canonical close.
                pass
            finally:
                if type(root) is _Controller:
                    root._local_stop()
            raise _Suspended() from None

    def _run_chat_agent(self, action, agent, adapter, callbacks, messages,
                        tools, system, max_steps, *, state=None, _body_entry=None):
        from agent_run_state import BodySuspended, Completed
        entry = _body_entry if _body_entry is not None else self._chat_body_entry(action)
        host, binding, client = entry if entry is not None else (None, None, None)
        if entry is not None:
            self._check_chat_body_entry(entry)
        if binding is None:
            try:
                result = agent.execute(messages=messages, tools=tools or None, **callbacks)
            except PreemptionError:
                action.state['messages'] = messages
                raise
        else:
            policy = host.policy(binding)
            if state is None:
                outcome = agent.execute_continuable(messages, tools=tools or None,
                    policy=policy, **callbacks)
            else:
                outcome = agent.continue_run(state, tools=tools or None,
                    policy=policy, **callbacks)
            self._check_chat_body_entry(entry)
            if not host.publishable(binding):
                raise _Suspended()
            if type(outcome) is BodySuspended:
                host.seal(binding, outcome, adapter, {
                    'system': system, 'max_steps': max_steps,
                    'source': action.payload.get('source', 'gui'),
                    'chain': action.payload.get('chain')})
            if type(outcome) is not Completed:
                raise RuntimeError('body-host-result')
            result = outcome.result
        if binding is not None:
            self._check_chat_body_entry(entry)
            def finalize():
                self._finalize_chat(action, adapter, result, system, _body_entry=entry)
                self._check_chat_body_entry(entry)
                if binding.action_handle is not None:
                    try:
                        binding.action_handle.complete()
                    except Exception:
                        pass
            host.finish(binding, finalize)
        else:
            self._finalize_chat(action, adapter, result, system)

    def _finalize_chat(self, action, adapter, result, system, *, _body_entry=None):
        entry = _body_entry if _body_entry is not None else self._chat_body_entry(action)
        if entry is not None:
            self._check_chat_body_entry(entry)
        mind, aid, channel, feed = self._mind, action.id, action.channel, self._bus._feed
        # Finalize
        final_text = adapter.last_content or result.response or ""

        if final_text:
            self._bus.emit("done", {
                "done": True, "full": final_text,
            }, channel=channel, action_id=aid)
            if entry is not None:
                self._check_chat_body_entry(entry)
            mind.context.add_to_history("koan", final_text)
            if entry is not None:
                self._check_chat_body_entry(entry)
            action.result = {"response": final_text}
        else:
            # No text produced — emit done without full to avoid
            # overwriting any already-rendered content in GUI.
            self._bus.emit_done(action_id=aid, channel=channel)
            if entry is not None:
                self._check_chat_body_entry(entry)
            action.result = {"response": ""}

        # Error/cancellation notices
        if result.loop_detected:
            err = "\n\n⚠️ Обнаружено зацикливание. Задача прервана."
            adapter.accumulated_log.append(err)
            if entry is not None:
                self._check_chat_body_entry(entry)
            self._bus.emit_token(err, action_id=aid, channel=channel)
        elif result.max_steps_hit:
            err = "\n\nДостигнут лимит шагов агента."
            adapter.accumulated_log.append(err)
            if entry is not None:
                self._check_chat_body_entry(entry)
            self._bus.emit_token(err, action_id=aid, channel=channel)
        elif not result.ok and result.error and not result.cancelled:
            err = f"\n\n⚠️ {result.error}"
            adapter.accumulated_log.append(err)
            if entry is not None:
                self._check_chat_body_entry(entry)
            self._bus.emit_token(err, action_id=aid, channel=channel)

        # ── Feed entry ──
        if feed:
            _body = final_text
            if adapter.accumulated_log:
                _log = "\n".join(adapter.accumulated_log)
                _body = f"{_body}\n\n---\n{_log}" if _body else _log
            if not _body or not _body.strip():
                _body = "⚠️ Не удалось получить ответ от модели."
            _title = _body.replace("\n", " ").strip()
            if len(_title) > 120:
                _dot = _title.find(". ", 10, 200)
                if _dot > 0:
                    _title = _title[:_dot + 1]
                else:
                    _sp = _title.rfind(" ", 0, 120)
                    _title = (_title[:_sp] + "…") if _sp > 30 else (
                        _title[:120] + "…")
            _data = {"source_client": action.payload.get("source", "gui")}
            if adapter.feed_steps:
                _data["steps"] = adapter.feed_steps
            if adapter.collected_screenshots:
                _data["screenshots"] = adapter.collected_screenshots
            if system:
                _data["llm_context"] = {
                    "system_prompt": len(system),
                    "total": len(system),
                    "full_prompt": system,
                }
            _contexts = list(action.payload.get("contexts") or [])
            if adapter.collected_screenshot_contexts:
                _contexts.extend(adapter.collected_screenshot_contexts)
            if entry is not None:
                self._check_chat_body_entry(entry)
            feed.push("koan_response", _title, _body, source="koan",
                      data=_data,
                      chain=action.payload.get("chain"),
                      contexts=_contexts or None)

        log.ok("executor",
               f"ReAct(chat-api) done ({result.steps} steps, "
               f"ok={result.ok})")

        # ── Reuse-signal: bump use_count on world_facts the agent actually used ──
        if result.used_world_fact_ids and entry is None:
            try:
                mind.tools.call(
                    "world_fact_record_use",
                    fact_ids=list(result.used_world_fact_ids),
                )
            except Exception as e:
                log.warn("executor", f"world_fact_record_use failed: {e}")

    # ══════════════════════════════════════════
    #  Background Mode Execution
    # ══════════════════════════════════════════

    def _execute_background(self, action: ActionItem):
        """Выполнить фоновый режим (reflect, task, review, learn, ...)."""
        if not self._reflections:
            log.warn("executor", "No reflections engine for background mode")
            return

        # Preemption check: если пришло что-то приоритетнее — не начинаем
        if self._should_preempt(action):
            raise PreemptionError()

        mode = action.action_type
        r = self._reflections

        # ── Re-check copilot routing: если routing включился после постановки
        #    в очередь — не выполняем локально, отправляем в copilot queue ──
        if r.is_copilot_routed(mode):
            log.data("executor", "copilot_redirect",
                     f"Mode {mode} routed to Copilot — skipping local execution")
            r._copilot_enqueue_mode(mode)
            action.result = {"mode": mode, "status": "copilot_redirected"}
            return

        # Emit to SSEBus: background action is running
        self._bus.emit("bg_mode_start", {
            "mode": mode,
        }, channel="background", action_id=action.id)

        # Switch LLM provider if needed
        switched = r._activate_mode_provider(mode)
        if not switched:
            r._active_mode_model = r._default_ollama_model

        _dispatch_exc = None
        _dispatch_done = threading.Event()

        def _run_dispatch():
            nonlocal _dispatch_exc
            try:
                if MODE_REGISTRY is not None and mode in MODE_REGISTRY:
                    MODE_REGISTRY.dispatch(mode, r)
                else:
                    log.warn("executor", f"Unknown background mode: {mode}")
            except Exception as exc:
                _dispatch_exc = exc
            finally:
                _dispatch_done.set()

        try:
            # Запускаем фоновый мониторинг preemption: если приходит
            # user-запрос — ставим interrupt на reflections чтобы mode
            # мог самостоятельно прерваться
            self._bg_watch_preemption(action, r)

            # Stage F: unified dispatch in a sub-thread so we can abandon
            # it if preemption requires immediate response
            _dispatch_thread = threading.Thread(
                target=_run_dispatch, daemon=True,
                name=f"bg-dispatch-{mode}")
            _dispatch_thread.start()

            # Wait for dispatch or preemption
            while not _dispatch_done.is_set():
                _dispatch_done.wait(timeout=1.0)
                if (_dispatch_done.is_set()
                        or not self._queue.preempt_event.is_set()):
                    continue
                # Preemption active — give mode 10s grace period to finish
                if not _dispatch_done.wait(timeout=10.0):
                    # Mode didn't finish in time — abandon it
                    log.warn("executor",
                             f"Bg mode {mode} didn't stop in 10s after "
                             f"interrupt — abandoning (thread continues)")
                    # Mark as preempted
                    raise PreemptionError()

            if _dispatch_exc:
                raise _dispatch_exc

            # ── Success: сброс error backoff на reflections ──
            if hasattr(r, '_consecutive_errors') and r._consecutive_errors > 0:
                r._consecutive_errors = 0
                r._error_backoff = 0.0
        except PreemptionError:
            raise
        except Exception:
            # ── Failure: увеличиваем error backoff ──
            if hasattr(r, '_consecutive_errors'):
                r._consecutive_errors += 1
                r._error_backoff = min(60.0, 10.0 * (2 ** min(r._consecutive_errors - 1, 3)))
            raise
        finally:
            self._bg_cancel_preemption_watch()
            # Clear interrupt state so next action starts clean
            r._interrupt_event.clear()
            if switched:
                r._restore_default_provider()

        self._bus.emit("bg_mode_complete", {
            "mode": mode,
        }, channel="background", action_id=action.id)

        # Update balancer
        r._balancer.tick(mode)
        action.result = {"mode": mode, "status": "done"}

    def _bg_watch_preemption(self, action: ActionItem, reflections):
        """Фоновый поток: следит за preempt_event и ставит interrupt на reflections."""
        self._bg_preempt_stop = threading.Event()

        def _watcher():
            while not self._bg_preempt_stop.is_set():
                if self._queue.preempt_event.wait(timeout=0.5):
                    # Пришло что-то приоритетнее — прерываем bg mode
                    if self._queue.has_higher_priority(than=action.priority):
                        log.action("executor",
                                   f"Preempting bg mode #{action.id} "
                                   f"({action.action_type}) via interrupt")
                        reflections._interrupt_event.set()
                    break

        self._bg_preempt_thread = threading.Thread(
            target=_watcher, daemon=True, name="bg-preempt-watch")
        self._bg_preempt_thread.start()

    def _bg_cancel_preemption_watch(self):
        """Остановить мониторинг preemption."""
        if hasattr(self, '_bg_preempt_stop'):
            self._bg_preempt_stop.set()
            if hasattr(self, '_bg_preempt_thread'):
                self._bg_preempt_thread.join(timeout=2)
            del self._bg_preempt_stop
            del self._bg_preempt_thread

    # ══════════════════════════════════════════
    #  Preemption
    # ══════════════════════════════════════════

    def _should_preempt(self, action: ActionItem) -> bool:
        """Проверить, нужно ли прервать текущее действие.

        Preemption происходит только если:
        1. В очереди есть что-то с более высоким приоритетом
        2. Текущее действие — не CRITICAL (P0 не прерывается)
        """
        if not self._queue.preempt_event.is_set():
            return False
        if action.priority == Priority.CRITICAL:
            return False
        if self._queue.has_higher_priority(than=action.priority):
            log.action("executor",
                       f"Preempting #{action.id} ({action.action_type}, "
                       f"P={action.priority.name})")
            self._queue.pause_current()
            return True
        self._queue.preempt_event.clear()
        return False

    # ══════════════════════════════════════════
    #  Status
    # ══════════════════════════════════════════

    def status(self) -> Dict[str, Any]:
        """Текущий статус executor."""
        current = self._current_action
        return {
            "running": self.is_running,
            "current_action": current.to_dict() if current else None,
            "completed": self._actions_completed,
            "failed": self._actions_failed,
            "queue": self._queue.status(),
        }
