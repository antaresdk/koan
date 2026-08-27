"""
Koan Protocol Interfaces — Protocol-based абстракции всех ключевых компонентов.

Позволяют:
- Мокировать компоненты в тестах без unittest.mock.patch
- Заменять реализации (JSON → SQLite, Ollama → OpenAI) без правки потребителей
- Документировать контракты между модулями

Использование:
    from protocols import CredentialStoreProtocol, FeedManagerProtocol

    def some_function(creds: CredentialStoreProtocol) -> None:
        creds.get("my_service")

Этап 0 архитектурного рефакторинга (architecture_decoupling.md).
"""

from __future__ import annotations

from typing import (
    Any, Callable, Dict, List, Optional, Protocol, Set,
    runtime_checkable,
)


# ═══════════════════════════════════════════════════════════
#  Уровень 1 — Quick Wins (минимальные зависимости)
# ═══════════════════════════════════════════════════════════


@runtime_checkable
class CredentialStoreProtocol(Protocol):
    """Зашифрованное хранилище паролей/токенов/API-ключей."""

    def save(self, service: str, username: str = "", password: str = "",
             notes: str = "", extra: Optional[Dict] = None) -> Dict: ...

    def get(self, service: str) -> Dict: ...

    def list_services(self) -> Dict: ...

    def list_by_service(self, domain: str) -> Dict: ...

    def delete(self, service: str) -> Dict: ...

    def update(self, service: str, **kwargs: Any) -> Dict: ...

    def is_encrypted(self) -> bool: ...

    def vault_size(self) -> int: ...


@runtime_checkable
class TokenTrackerProtocol(Protocol):
    """Учёт токенов и стоимости LLM-вызовов."""

    def init(self, data_dir: str) -> None: ...

    def record(
        self,
        model: str,
        provider: str,
        context: str,
        prompt_text: str = "",
        completion_text: str = "",
        prompt_messages: Optional[list] = None,
        reported_usage: Optional[Dict] = None,
    ) -> None: ...

    def get_stats(self) -> Dict[str, Any]: ...

    def get_discrepancies(self) -> Dict[str, Any]: ...

    def get_summary(self) -> Dict[str, Any]: ...

    def flush(self) -> None: ...


@runtime_checkable
class SchedulerProtocol(Protocol):
    """Планировщик cron-подобных действий."""

    def create(self, name: str, interval: str, action: str,
               enabled: bool = True, description: str = "", **kwargs: Any) -> Dict: ...

    def list_actions(self) -> Dict: ...

    def toggle(self, action_id: str) -> Dict: ...

    def delete(self, action_id: str) -> Dict: ...

    def get_due_actions(self) -> List[Dict]: ...

    def mark_executed(self, action_id: str, error: Optional[str] = None) -> None: ...


@runtime_checkable
class FeedManagerProtocol(Protocol):
    """Единая хронологическая лента событий."""

    def push(self, event_type: str, title: str, body: str = "",
             data: Optional[dict] = None, source: str = "system",
             context_ref: str = "") -> Dict: ...

    def update_entry(self, entry_id: int, **fields: Any) -> Optional[Dict]: ...

    def get_page(self, before_id: Optional[int] = None, limit: int = 30) -> Dict: ...

    def get_entries_by_ids(self, ids: List[int]) -> List[Dict]: ...

    def get_last(self, n: int = 1) -> List[Dict]: ...

    def get_recent_tasks(self, limit: int = 10) -> List[Dict]: ...

    def count(self) -> int: ...

    def flush(self) -> None: ...

    def stop(self) -> None: ...


@runtime_checkable
class MemoryProtocol(Protocol):
    """Файловая память для сложных задач (планы, подзадачи)."""

    def create_task_memory(self, task: str, evaluation: Dict[str, Any],
                           subtasks: List[Dict[str, Any]]) -> str: ...

    def load(self, memory_id: str) -> Dict[str, Any]: ...

    def list_memories(self) -> List[Dict[str, Any]]: ...

    def update_progress(self, memory_id: str, subtask_id: int, status: str) -> Any: ...

    def add_note(self, memory_id: str, note: str) -> Any: ...

    def delete(self, memory_id: str) -> Dict[str, Any]: ...

    def find_relevant_plans(self, query: str, min_score: float = 0.3) -> List[Dict[str, Any]]: ...

    def get_memory_for_prompt(self, memory_id: str) -> str: ...


# ═══════════════════════════════════════════════════════════
#  Уровень 2 — Core Components (Protocol interfaces needed)
# ═══════════════════════════════════════════════════════════


@runtime_checkable
class EntityManagerProtocol(Protocol):
    """Универсальный CRUD для типизированных сущностей."""

    def add_entry(self, type_id: str, title: str, description: str = "",
                  data: Optional[dict] = None) -> Dict: ...

    def list_entries(self, type_id: str, *, limit: int = 0, offset: int = 0,
                     fields: Optional[list] = None, **kwargs: Any) -> Dict: ...

    def get_entry(self, type_id: str, entry_id: int) -> Dict: ...

    def update_entry(self, type_id: str, entry_id: int, **kwargs: Any) -> Dict: ...

    def remove_entry(self, type_id: str, entry_id: int) -> Dict: ...

    def create_type(self, type_id: str, title: str, description: str = "",
                    icon: str = "📦", schema: Optional[dict] = None) -> Dict: ...

    def has_type(self, type_id: str) -> bool: ...

    def get_dynamic_types(self) -> List[str]: ...


@runtime_checkable
class VectorStoreProtocol(Protocol):
    """Семантическая память (RAG): хранение и поиск по эмбеддингам."""

    ready: bool

    def wire(self, **kwargs: Any) -> None: ...

    def recall(self, query: str, *, top_k: int = 5,
               min_score: float = 0.25, type_filter: str = "") -> Dict: ...

    def reindex_all(self) -> Dict: ...

    def get_stats(self) -> Dict: ...


@runtime_checkable
class LLMProviderProtocol(Protocol):
    """Провайдер LLM (Ollama / OpenAI-compat / cloud)."""

    provider_type: str
    base_url: str

    def generate_sync(self, prompt: str, **kwargs: Any) -> Dict: ...

    def chat(self, messages: list, *, tools: Optional[list] = None,
             stream: bool = False, **kwargs: Any) -> Any: ...


@runtime_checkable
class ErrorLearnerProtocol(Protocol):
    """Обучение на ошибках tool calling."""

    def wire(self, **kwargs: Any) -> None: ...

    def record_error(self, tool_name: str, args: Dict, error: str,
                     context: str = "") -> None: ...

    def get_error_stats(self) -> Dict: ...

    def get_hints(self, tool_name: str) -> List[str]: ...


@runtime_checkable
class SkillManagerProtocol(Protocol):
    """Менеджер динамических паттернов задач."""

    def wire(self, **kwargs: Any) -> None: ...

    def list_skills(self) -> List[Dict]: ...

    def get_skill(self, skill_id: int) -> Optional[Dict]: ...

    def count(self) -> int: ...


@runtime_checkable
class ContextProcessorProtocol(Protocol):
    """LLM-суммаризация контекстов."""

    def wire(self, **kwargs: Any) -> None: ...

    def pending_count(self) -> int: ...


@runtime_checkable
class ResourceConnectorProtocol(Protocol):
    """Стандартизированный коннектор к ресурсам пользователя.

    Инкапсулирует check / connect / fetch_content для всех типов
    ресурсов (почта, соцсети, мессенджеры, RSS, code hosting).
    """

    def resolve_resource(self, resource_id: int) -> Optional[Dict]: ...

    def list_resources(self, *, enabled_only: bool = True) -> List[Dict]: ...

    def get_credentials(self, credential_service: str) -> List[Dict]: ...

    def check(self, url: str, *, label: str = "",
              headless: str = "true", timeout: str = "20") -> Any: ...

    def connect(self, url: str, credential_service: str, *,
                label: str = "", screenshots: Optional[list] = None) -> Any: ...

    def fetch_content(self, url: str, *, label: str = "",
                      timeout: str = "15") -> Any: ...

    def check_and_fetch(self, url: str, **kwargs: Any) -> Any: ...

    def check_all_resources(self, sources: List[Dict], **kwargs: Any) -> List: ...


# ═══════════════════════════════════════════════════════════
#  RG-3 — Resource Graph: Collector contract
# ═══════════════════════════════════════════════════════════


@runtime_checkable
class CollectorProtocol(Protocol):
    """Унифицированный коллектор наблюдений для Resource Graph.

    Реализация — обёртки (адаптеры) над существующими плагинами:
    `satellite_explore`, `web_browser`, `relay event handlers`,
    `computer_study`. Адаптер разворачивает результат underlying tool
    в `list[Observation]` для Reconciler.

    Контракт: cheap_check() должен быть быстрым (без сетевых вызовов
    дольше 1с), full_collect() — может быть медленным.
    """

    name: str

    def match(self, target: Any) -> bool:
        """Может ли этот коллектор обработать данный CollectTarget."""
        ...

    def cheap_check(self, target: Any) -> Any:
        """Дешёвая проверка → ProbeResult. Вызывается перед full_collect."""
        ...

    def full_collect(self, target: Any) -> List[Any]:
        """Полный сбор → list[Observation]. Может быть пустым."""
        ...

    def reconcile(self, target: Any, observations: List[Any]) -> Any:
        """Опциональный кастомный reconcile.

        Если коллектор не переопределяет — Reconciler использует общую логику
        (`resource_reconciler.reconcile_observations`).
        Должен вернуть `ReconcileReport` или None (тогда применяется default).
        """
        ...


    def get_resources_status(self) -> List[Dict]: ...

    def close(self) -> None: ...


@runtime_checkable
class ChannelAdapterProtocol(Protocol):
    """Универсальный адаптер канала доставки сообщений.

    Единый интерфейс для GUI, Telegram, Email и других каналов.
    Синхронный (threading-based) — соответствует модели Koan.
    """

    channel_type: str

    def send(self, message: Any) -> Any: ...

    def send_event(self, event: str, data: Dict[str, Any], *,
                   action_id: int = 0, channel_id: str = "") -> Any: ...

    def on_message(self, callback: Any) -> None: ...

    def remove_callback(self, callback: Any) -> bool: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    @property
    def is_running(self) -> bool: ...

    @property
    def stats(self) -> dict: ...


# ═══════════════════════════════════════════════════════════
#  Уровень 3 — Executors & Infrastructure
# ═══════════════════════════════════════════════════════════


@runtime_checkable
class EntityExecutorProtocol(Protocol):
    """Центральный роутер выполнения entity через подходящий executor.

    F4: execute(type_id, entity_id) → StreamingExecutor | AgentExecutor | default.
    """

    def execute(self, type_id: str, entity_id: int, *,
                env: Any = None,
                on_token: Optional[Callable] = None,
                on_step: Optional[Callable] = None,
                on_tool_call: Optional[Callable] = None,
                on_tool_result: Optional[Callable] = None,
                interrupt_fn: Optional[Callable] = None,
                heartbeat_fn: Optional[Callable] = None,
                **kwargs: Any) -> Any: ...

    def register_context_builder(self, name: str,
                                 builder: Callable) -> None: ...

    def wire(self, **kwargs: Any) -> None: ...


@runtime_checkable
class SSEBusProtocol(Protocol):
    """Внутренняя шина SSE-событий (publish/subscribe)."""

    def emit(self, event: str, data: Optional[Dict[str, Any]] = None,
             channel: str = "background",
             action_id: Optional[int] = None,
             persist: bool = False, **kwargs: Any) -> None: ...

    def subscribe(self, action_id: Optional[int] = None,
                  channels: Optional[Set[str]] = None) -> Any: ...

    def unsubscribe(self, subscriber: Any) -> None: ...

    def subscriber_count(self) -> int: ...

    def emit_token(self, token: str,
                   action_id: Optional[int] = None,
                   channel: str = "user") -> None: ...

    def emit_tool_call(self, tool_name: str, args: Dict,
                       action_id: Optional[int] = None,
                       channel: str = "user") -> None: ...

    def emit_tool_result(self, tool_name: str, result: str,
                         action_id: Optional[int] = None,
                         channel: str = "user") -> None: ...

    def emit_done(self, action_id: Optional[int] = None,
                  channel: str = "user") -> None: ...


# ═══════════════════════════════════════════════════════════
#  Уровень 4 — Three Layers над автономией (Phase 0 контракты)
#  См. docs/strategy/GLOBAL_ROADMAP_THREE_LAYERS_2026-04-27.md
# ═══════════════════════════════════════════════════════════


@runtime_checkable
class ComputerControlProtocol(Protocol):
    """Computer Control Layer — единый runtime observe→act→verify→recover.

    Phase 0 — пустой контракт. Реализация в Phase 1 поверх существующих
    actuator-ов (`device_click`, `clipboard`, `web_browser`, Satellite).
    """

    def is_enabled(self) -> bool: ...

    def perform(self, action: Any) -> Any: ...

    def observe(self, surface_hint: str = "") -> Any: ...


@runtime_checkable
class ActivityUnderstandingProtocol(Protocol):
    """Activity Understanding Layer — что происходит сейчас.

    Phase 0 — пустой контракт. Реализация в Phase 2: detector-ы
    `coding_session | meeting | idle`, dual-storage shadow/user_record,
    атрибуция участников и тем.
    """

    def is_enabled(self) -> bool: ...

    def activity_now(self) -> Any: ...

    def activity_recent(self, limit: int = 10) -> List[Any]: ...

    def activity_silence(self, area_or_kind: str = "") -> Dict: ...


@runtime_checkable
class GoalsProtocol(Protocol):
    """User Goals & Values Layer — карта зон жизни и health.

    Phase 0 — пустой контракт. Реализация в Phase 3, observe-only.
    """

    def is_enabled(self) -> bool: ...

    def area_list(self) -> List[Any]: ...

    def area_health(self, area_id: str) -> Any: ...

    def link_activity(self, activity_id: str, area_id: str) -> Dict: ...


@runtime_checkable
class KoanSelfProtocol(Protocol):
    """Koan Self Layer — собственные цели Koan.

    Phase 0 включает только сервисную половину: self_goal entities,
    self_health_signal в signal_window, метрику
    `self_health_red_minutes_per_day`. Авто-починка и peer-протокол
    выключены feature-flag'ами.
    """

    def is_enabled(self) -> bool: ...

    def record_health(self, sample: Any) -> None: ...

    def red_minutes_today(self) -> float: ...

    def list_self_goals(self) -> List[Any]: ...
