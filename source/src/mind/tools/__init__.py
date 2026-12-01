"""
Koan Tools Manager

Единый интерфейс для всех инструментов сознания.
Все инструменты регистрируются здесь и доступны через единый вызов.
Поддержка динамических категорий и иерархического просмотра для экономии контекста LLM.

Структура пакета (Mixin-паттерн):
    constants.py      — BUILTIN_CATEGORIES
    plugin_tools.py   — PluginToolsMixin (создание/удаление/редактирование плагинов)
    entity_tools.py   — EntityToolsMixin (навигация + CRUD сущностей)
    dispatcher.py     — DispatcherMixin  (call, автокоррекция, логирование)
    descriptions.py   — DescriptionsMixin (описания, JSON Schema, промпт)
    __init__.py       — ToolsManager      (фасад: __init__, регистрация, мелкие инструменты)
"""

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Any, Optional

from logger import log
from subprocess_utf8 import patch_subprocess_text_encoding

from .file_tools import FileTools
from .code_tools import CodeTools
from .terminal_tools import TerminalTools
from .os_tools import OsTools
from .plugin_loader import PluginLoader
from .constants import BUILTIN_CATEGORIES
from .plugin_tools import PluginToolsMixin
from .entity_tools import EntityToolsMixin
from .dispatcher import DispatcherMixin
from .descriptions import DescriptionsMixin
from .reflection_tools import ReflectionToolsMixin
from .credential_tools import CredentialResourceToolsMixin
from .dev_tools import DevToolsMixin
from .intent_tools import IntentToolsMixin
from .world_tools_mixin import WorldToolsMixin
from .tool_selector import ToolSelector

from entity_store import EntityManager
from core_store_owner import acquire_for_data_root
from entity_manager_loader import ExternalManagerLoader
from introspection import KoanIntrospection
from reflections import KoanReflections
from activity_monitor import KoanActivityMonitor
from feed_manager import FeedManager
from feature_flags import FeatureFlags
from entity_queue import EntityQueue
from lifecycle_manager import LifecycleManager
from entity_lifecycle import EntityLifecycle
from entity_executor import EntityExecutor
from streaming_executor import StreamingExecutor
from agent_executor_v2 import AgentExecutor as AgentExecutorV2, AgentConfig
from enricher import Enricher
from chat_store import ChatStore
from channels import ChannelStore, ChannelRegistry, KoanSelfChannel
from channel_router import ChannelToolRouter, RegistryTransport, TelegramGatewayTransport
from channel_tools import ChannelHistoryBuffer
from channel_observations import ChannelObservationSink
from channel_inbound_followup import ChannelInboundFollowupProcessor
from graph_ingress import GraphIngress
from resource_operations import ResourceOperationLedger
from route_memory import RouteMemory
from graph_identity import GraphIdentityRegistry
from working_set import WorkingSet
from working_set_resolver import WorkingSetResolver
from protocols import (
    CredentialStoreProtocol,
    SchedulerProtocol,
    SkillManagerProtocol,
    ErrorLearnerProtocol,
    ContextProcessorProtocol,
    VectorStoreProtocol,
    LLMProviderProtocol,
)


patch_subprocess_text_encoding()


def _coerce_int_id(raw: Any) -> Optional[int]:
    """Best-effort id parser. Accepts int, '123', '#123', 'task:123'.

    Returns None if the value can't be coerced. Used by tools that the
    background LLM may call with a stringified id (e.g. '#6515' from a
    feed reference, or 'task:configure_channels' as a slug).
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    try:
        s = str(raw).strip()
    except Exception:
        return None
    if not s:
        return None
    if s.startswith("#"):
        s = s[1:].strip()
    if ":" in s:
        s = s.rsplit(":", 1)[-1].strip()
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


def _is_disabled_channel_key(channel_key: str) -> bool:
    return str(channel_key or "").strip().lower().startswith("max:")


class _AskLifecycle(dict):
    """Private live identity; diagnostics never render its display/answer content."""

    def __repr__(self):
        return "<ask lifecycle>"

    __str__ = __repr__


class ToolsManager(PluginToolsMixin, EntityToolsMixin, DispatcherMixin, DescriptionsMixin,
                   ReflectionToolsMixin, CredentialResourceToolsMixin, DevToolsMixin,
                   IntentToolsMixin, WorldToolsMixin):
    """Менеджер инструментов сознания Koan."""

    @staticmethod
    def _resolve_dev_source_root(workspace: Path) -> Path:
        """Return the source layout root that mirrors build/ in dev mode."""
        if workspace.name in {"mind", "projects"} and workspace.parent.name == "src":
            return workspace.parent
        if (workspace / "mind").is_dir() or (workspace / "projects").is_dir():
            return workspace
        if (workspace / "src" / "mind").is_dir() or (workspace / "src" / "projects").is_dir():
            return workspace / "src"
        return workspace / "source" / "src"

    _GRAPH_PROCESSING_MODE_VALUES = frozenset({
        "ingress_only",
        "bounded_sync",
        "full_world_loop",
    })
    _GRAPH_BOUNDED_SYNC_PREFIXES = (
        "git_",
        "process_",
        "project_",
        "schedule_",
    )
    _GRAPH_BOUNDED_SYNC_TOOLS = frozenset({
        "read_file",
        "write_file",
        "list_dir",
        "tree",
        "find",
        "file_info",
        "grep",
        "count_lines",
        "shell",
        "net_http",
        "memory_recall",
        "memory_reindex",
        "memory_stats",
        "memory_autoindex",
        "session_search",
        "semantic_tag_search",
        "build",
        "test_run",
        "site_inspect",
        "active_window_get",
        "installed_programs",
        "network_devices",
        "user_environment",
        "add_email_channel",
        "channel_send",
        "channel_read",
    })
    _GRAPH_FULL_WORLD_LOOP_TOOLS = frozenset({
        "resource_status",
        "resource_check",
        "resource_connect",
        "resource_fetch",
        "refresh_session_state",
        "intent_execute",
        "capability_execute",
        "navigator_apply",
        "surface_detect",
        "look",
        "check_and_fetch",
    })

    # Phase 2a: visibility / execution class metadata.
    # Все существующие builtin tools пока public/general; переклассификация в internal/raw_executor
    # выполняется в Phase 2b. Диспетчер эти флаги не использует — они экспонируются
    # в introspection / tool_selector.
    _TOOL_VISIBILITY_VALUES = frozenset({"public", "internal"})
    _TOOL_EXECUTION_CLASS_VALUES = frozenset({"general", "raw_executor", "gateway_facade"})
    # Phase 2b: raw world-facing executors маркируются как internal.
    # Прямой LLM/agent вызов блокируется dispatcher'ом под флагом
    # ``graph_internal_only_enforced``; channel adapters и runtime probe-пути
    # импортируют модули напрямую и enforcement не задевает их.
    _TOOL_VISIBILITY_OVERRIDES: Dict[str, str] = {
        "plugin:telegram_monitor": "internal",
        "plugin:max_monitor": "internal",
        "plugin:satellite_explore": "internal",
    }
    _TOOL_EXECUTION_CLASS_OVERRIDES: Dict[str, str] = {
        "plugin:telegram_monitor": "raw_executor",
        "plugin:max_monitor": "raw_executor",
        "plugin:satellite_explore": "raw_executor",
    }
    # Phase 6 slice 6g: pin world-facing screen executors to ``bounded_sync``
    # so that GraphGateway captures an ExecutionEnvelope (before/after
    # observation packet) and emits a graph evidence record around every
    # call. ``plugin:satellite_explore`` runs every screen action on the
    # satellite (tap, swipe, type, screenshot, navigate, unlock, ...) and
    # is the canonical screen surface for now. ``plugin:web_browser`` is
    # screen-like too but currently ingress-only — added once its surface
    # contract stabilises.
    _TOOL_PROCESSING_MODE_OVERRIDES: Dict[str, str] = {
        "plugin:satellite_explore": "bounded_sync",
    }

    # ask_user: pending questions awaiting user response
    _pending_asks: Dict[str, tuple] = {}  # {request_id: (Event, response_list)}
    _pending_ask_entities: Dict[str, int] = {}  # {request_id: user_requests.entry_id}
    _pending_ask_metadata: Dict[str, dict] = {}
    _ask_sequences: Dict[object, int] = {}
    _ask_revisions: Dict[object, int] = {}
    _pending_asks_lock = threading.Lock()

    def __init__(self, workspace: Optional[str] = None, *,
                 base_plugins_dir=None, base_managers_dir=None, own_model_usage=False):
        if workspace:
            self.workspace = workspace
        elif getattr(sys, 'frozen', False):
            # PyInstaller exe: build/mind/koan/koan.exe → корень репо (4 уровня вверх)
            self.workspace = str(Path(sys.executable).parent.parent.parent.parent)
        else:
            self.workspace = str(Path.cwd())

        workspace_path = Path(self.workspace)
        self._source_root = (
            None if getattr(sys, 'frozen', False)
            else self._resolve_dev_source_root(workspace_path)
        )

        # ── Корень билда: build/ — родитель mind/, data/, projects/ ──
        # exe = build/mind/koan/koan.exe → build/ = 3 уровня вверх
        if getattr(sys, 'frozen', False):
            self._build_root = Path(sys.executable).parent.parent.parent
        else:
            self._build_root = None

        # ── data_root: корень персистентных данных ──
        # Frozen (.exe): build/data/ — рядом с mind/, не внутри (ребилд mind/ не трогает)
        # Dev-режим: source/src/data/ — рядом с mind/ и projects/,
        # аналогично build/data рядом с build/mind и build/projects.
        data_root_override = os.environ.get("KOAN_DATA_ROOT")
        if data_root_override:
            self.data_root = data_root_override
        elif getattr(sys, 'frozen', False):
            self.data_root = str(self._build_root / "data")
        else:
            self.data_root = str(self._source_root / "data")
        self._core_store_owner = acquire_for_data_root(self.data_root)
        self._owned_data_root = self._core_store_owner.data_root
        self.data_root = self._core_store_owner.compat_data_root
        if own_model_usage:
            from token_tracker import token_tracker
            token_tracker.init(self.data_root)
            token_tracker.own_hourly_usage()
            self._model_usage_tracker = token_tracker
        from body_namespace_runtime import BodyNamespaceOwner
        self._body_namespace_owner = BodyNamespaceOwner.for_tools(self)

        # Папка проектов — в source/src/projects/ для dev. Собранный Koan держит свои проекты в
        # build/projects и не читает папки проекта Koan (ARCH-3437 С5).
        import instruments_path
        if getattr(sys, 'frozen', False):
            self.projects_dir = str(instruments_path.frozen_projects_dir())
        else:
            self.projects_dir = str(self._source_root / "projects")
        Path(self.projects_dir).mkdir(parents=True, exist_ok=True)

        # Папка сборок — билды проектов
        # Frozen: build/instruments/projects/ — отдельно от исходников в build/projects, чтобы
        # сборка не затёрла исходник; загрузчик плагинов её не читает, ребилд обнуляет её вместе
        # с build/instruments (ARCH-3437 С5, Q-166 а).
        # Dev: workspace/build/projects/
        if getattr(sys, 'frozen', False):
            self.build_dir = str(instruments_path.frozen_project_builds_dir())
        else:
            self.build_dir = str(Path(self.workspace) / "build" / "projects")
        Path(self.build_dir).mkdir(parents=True, exist_ok=True)

        self._project_dir: Optional[str] = None  # Текущая папка проекта

        # Папка плагинов, созданных самим Koan: build/instruments/created/ (ARCH-3437 С2,
        # Q-161 а). Базовые плагины PluginLoader берёт из папки инструментов; ребилд
        # обнуляет build/instruments вместе с созданным.
        from instruments_path import created_entities_dir, created_instruments_dir
        self.plugins_dir = str(created_instruments_dir(self.workspace))
        Path(self.plugins_dir).mkdir(parents=True, exist_ok=True)

        # Папка конфигов (категории и пр.) — персистентная, в data_root
        self._config_dir = Path(self._owned_data_root) / "_config"
        self._config_dir.mkdir(parents=True, exist_ok=True)

        # Feature flags — persistent boolean switches for gradual migrations
        self.feature_flags = FeatureFlags(self._owned_data_root)
        # Phase 1: minimal append-only Operation Ledger + GraphIngress hook.
        self.resource_operations = ResourceOperationLedger(self._owned_data_root)
        self.graph_ingress = GraphIngress(trace_writer=self.resource_operations.append_call)
        # Section 2 wiring: graph identity registry + working set + resolver.
        # Best-effort target resolution for bounded_sync tools (file/repo/process).
        # Constructed eagerly so dispatcher hot-path can call without checks.
        try:
            self._graph_identity_registry = GraphIdentityRegistry()
            self._working_set = WorkingSet(self._graph_identity_registry)
            self.working_set_resolver = WorkingSetResolver(
                self._graph_identity_registry,
                self._working_set,
            )
        except Exception:
            self._graph_identity_registry = None
            self._working_set = None
            self.working_set_resolver = None
        self._graph_processing_modes: Dict[str, str] = {}
        self._tool_visibility: Dict[str, str] = {}
        self._tool_execution_class: Dict[str, str] = {}

        # Очередь GUI-событий (None = GUI не активен)
        self._gui_events = None
        # Activity log (None = GUI не активен, назначается gui_server)
        self._activity_log = None
        # SSEBus for ask_user events (wired later)
        self._sse_bus = None
        # Current action_id (set by executor before tool call)
        self._current_action_id: Optional[int] = None
        # Current correlation_id for presence bus (set by agent loop)
        self._current_correlation_id: Optional[str] = None

        # Инициализация всех инструментов
        self.file = FileTools(self.workspace, projects_dir=self.projects_dir, build_dir=self.build_dir)
        self.code = CodeTools(self.workspace)
        self.terminal = TerminalTools(self.workspace)
        self.os = OsTools(self.workspace, data_root=self._owned_data_root)

        # Загрузчик плагинов
        self.plugin_loader = PluginLoader(self.plugins_dir, workspace=self.workspace,
                                          base_plugins_dir=base_plugins_dir)
        self.plugin_loader.scan()
        # Мост Koan — плагины смогут вызывать ограниченный набор инструментов
        self.plugin_loader.set_bridge(self.call, tools_manager=self)

        # Папка менеджеров сущностей, созданных самим Koan: build/entities/created/
        self.managers_dir = str(created_entities_dir(self.workspace))
        Path(self.managers_dir).mkdir(parents=True, exist_ok=True)

        # Универсальный менеджер сущностей — в data_root
        entities_dir = self._core_store_owner.entities_dir
        self.entity_manager = EntityManager(entities_dir)
        from event_bus import EventBus
        self._bind_ask_bus(EventBus.instance())
        # Обратная совместимость
        self.entity_store = self.entity_manager

        # ── Architecture components (Stages B–N) ──
        # EntityRegistry доступен через entity_manager._registry
        self._entity_registry = self.entity_manager._registry

        # LifecycleManager (Stage F1): stuck recovery + heartbeat
        self.lifecycle_manager = LifecycleManager(
            self.entity_manager, self._entity_registry
        )
        # Startup recovery — reset stuck 'executing' entries
        try:
            recovered = self.lifecycle_manager.startup_recovery()
            if recovered:
                log.ok("lifecycle", f"Startup recovery: {recovered} stuck entries → failed")
        except Exception as e:
            log.warn("lifecycle", f"Startup recovery error: {e}")

        # EntityLifecycle (Stage F4): unified state machine for all active types
        self.entity_lifecycle = EntityLifecycle(
            self.entity_manager, self._entity_registry, self.lifecycle_manager
        )

        # EntityExecutor (Stage F4): unified execution router
        self.entity_executor = EntityExecutor(
            self.entity_lifecycle, self.entity_manager, self._entity_registry
        )

        # StreamingExecutor (Stage F2): reusable streaming with callbacks
        self.streaming_executor = StreamingExecutor()

        # AgentExecutor (Stage F3): reusable ReAct loop
        # Uses lazy lambdas — llm_provider and tools are resolved at call time
        self._agent_executor_v2 = AgentExecutorV2(
            llm_fn=lambda msgs, tools, **kwargs: self._agent_llm_fn(msgs, tools, **kwargs),
            tool_fn=lambda name, args, **kwargs: self._agent_tool_fn(name, args, **kwargs),
            config=AgentConfig(max_steps=20, wall_timeout=600),
        )

        # Wire executors into EntityExecutor
        self.entity_executor.wire(
            streaming_executor=self.streaming_executor,
            agent_executor=self._agent_executor_v2,
        )
        log.ok("lifecycle", "EntityLifecycle + EntityExecutor + StreamingExecutor + AgentExecutor initialized")

        # EntityQueues (Stage D/E): SQLite-backed queues for tasks and reviews
        self.entity_task_queue = EntityQueue(
            self.entity_manager, "tasks", max_completed=200
        )
        self.entity_review_queue = EntityQueue(
            self.entity_manager, "reviews", max_completed=100
        )

        # ChatStore (Stage C2): persistent chat sessions
        self.chat_store = ChatStore(self.entity_manager)

        # M1: Messenger channels — store + runtime adapter registry
        self.channel_store = ChannelStore(self.entity_manager)
        self.channel_store.ensure_types()
        self.channel_registry = ChannelRegistry()
        # Bootstrap the Koan self channel (pinned, category=koan).
        self.koan_self_channel = KoanSelfChannel(self.chat_store)
        try:
            self.koan_self_channel.ensure_channel(self.channel_store)
            self.channel_registry.register(
                self.koan_self_channel.channel_key,
                self.koan_self_channel,
                channel_type=self.koan_self_channel.channel_type,
            )
        except Exception as e:
            log.warn("channels", f"Koan self channel bootstrap failed: {e}")

        # M2.1: Let plugin loader register any CHANNEL_ADAPTER plugins
        # into the freshly-constructed registry + store.
        try:
            self.plugin_loader.register_channel_adapters(
                self.channel_registry, self.channel_store
            )
        except Exception as e:
            log.warn("plugins", f"Channel-adapter plugins bootstrap failed: {e}")

        # Phase 6 slice 6c: per-channel transport router for the public
        # ``channel_send`` / ``channel_read`` tools. Transports are added in
        # ``wire()`` once the gateway and final adapter set are known. Until
        # then ``_channel_send`` falls back to ``channel_registry`` directly,
        # so behaviour is unchanged when the router is not yet populated.
        self.channel_router = ChannelToolRouter(history=ChannelHistoryBuffer())

        # Phase 6 slice 6f: keep track of which channel_registry keys have
        # already had their adapter's ``on_message`` wired into the router's
        # history buffer. Re-attaching the same callback would duplicate
        # every recorded message.
        self._router_history_attached: set = set()

        # Phase 6 slice 6d: side-effect sink for channel send/read calls.
        # Dependencies (entity_manager, feed) are attached after ``self.feed``
        # is constructed below; until then the sink is a no-op.
        self.channel_observations = ChannelObservationSink(
            entity_manager=self.entity_manager,
        )

        # Загрузчик внешних менеджеров сущностей
        self.manager_loader = ExternalManagerLoader(self.managers_dir, workspace=self.workspace,
                                                    base_managers_dir=base_managers_dir)
        self.manager_loader.scan()
        # Регистрация типов и хуков в EntityManager
        self.manager_loader.register_types(self.entity_manager)
        # Мост Koan для хуков (re-use мост плагинов)
        self.entity_manager.set_bridge(self.plugin_loader._koan_bridge)

        # Wire PluginLoader → EntityManager (plugin metadata sync)
        self.plugin_loader.set_entity_manager(self.entity_manager)

        # Интроспекция: самоанализ, самотестирование, самоулучшение — data_root
        self.introspection = KoanIntrospection(self._owned_data_root)

        # Размышления: фоновая генерация идей при бездействии
        self.reflections = KoanReflections(self._owned_data_root)

        # Queue references — populated after reflections.wire() via sync_queues()
        self.task_stack = None      # QueueAdapter
        self.review_stack = None    # ReviewQueue
        self.ctx_stack = None       # QueueAdapter
        self.review_manager = None  # alias → review_stack (ReviewQueue)

        # Wire интроспекции (task_stack будет None до reflections.wire(),
        # re-synced via sync_queues())
        self.introspection.wire(tools=self)

        # Лента событий — единый хронологический поток (SQLite primary)
        self.feed = FeedManager(self._owned_data_root, db=self.entity_manager.db)

        # Phase 6 slice 6d: now that feed exists, attach it to the
        # channel observation sink so channel_send/channel_read calls
        # can emit feed events alongside resource_observations entries.
        self.channel_observations.attach(feed=self.feed)

        # FeedProjection (Stage C): auto-project entity transitions to feed
        from feed_projection import FeedProjection
        self.feed_projection = FeedProjection(
            self.entity_manager, self.feed, self._entity_registry,
            channel_store=self.channel_store,
        )
        log.ok("feed", "FeedProjection подключён (entity transitions → feed)")

        self.channel_inbound_followup = ChannelInboundFollowupProcessor(
            entity_manager=self.entity_manager,
            channel_store=self.channel_store,
            route_memory=RouteMemory(Path(self._owned_data_root) / "_route_memory.json"),
            data_root=self._owned_data_root,
            person_resolver_getter=lambda: getattr(self, "person_resolver", None),
            device_hmac_key_getter=lambda: getattr(self, "device_hmac_key", ""),
        )
        self.channel_store.add_message_observer(self.channel_inbound_followup.process_channel_message)
        log.ok("channels", "Inbound follow-up processor подключён (P5)")

        # ActionRunner: единая точка входа для llm_actions (Phase 2 фундамент).
        # Подключение режимов идёт постепенно (см. unified_llm_action_pipeline.md).
        from action_runner import ActionRunner
        self.action_runner = ActionRunner(self.entity_manager)
        log.ok("feed", "ActionRunner готов")

        # ChannelProjection (Stage D2): dual-write feed events → koan:self channel
        from channel_projection import ChannelProjection
        self.channel_projection = ChannelProjection(self.channel_store, self.feature_flags)
        self.feed.set_channel_projection(self.channel_projection)
        log.ok("feed", "ChannelProjection подключён (feed events → koan:self dual-write)")

        # Монитор активности пользователя (клавиатура, мышь, окна)
        self.activity_monitor = KoanActivityMonitor(self._owned_data_root)

        from domain_services import DomainServices
        from autonomy.episode_compressor import make_action_writer
        from activity.perception import PerceptionAggregator
        from perception.connector_facts import ConnectorFacts
        from perception.device_outcomes import DeviceOutcomeLedger
        self.perception_aggregator = PerceptionAggregator(window_sec=60.0)
        self.domain_services = DomainServices(
            aggregator=self.perception_aggregator,
            connector_reader=ConnectorFacts(self.entity_manager.db).current_context,
            device_outcome_writer=DeviceOutcomeLedger(self.entity_manager.db).record,
            wake_handler_durable=True,
            action_writer=make_action_writer(self.entity_manager),
            wake_handler=self._accept_wake_request,
            body_wake_handler=self._accept_body_wake_request,
        )

        # Empty by default: schema, readers and workers require trusted opt-in.
        self._body_journals = {}
        self._body_journal_lock = threading.RLock()
        self._body_journals_stopped = False

        # ToolGuard — circuit breaker для защиты от зависших инструментов
        self._init_tool_guard()

        # Динамические категории: встроенные + пользовательские из JSON
        self._categories: Dict[str, Dict] = {}
        self._load_categories()

        # Провайдеры встроенных сущностей (регистрируются позже)
        self._entity_providers = {}

        # Реестр всех доступных действий
        self._registry: Dict[str, callable] = {  # type: ignore[valid-type]
            # Файловые
            "read_file":       self.file.read_file,
            "write_file":      self.file.write_file,
            "append_file":     self.file.append_file,
            "replace_in_file": self.file.replace_in_file,
            "multi_replace_in_file": self.file.multi_replace_in_file,
            "insert_at_line": self.file.insert_at_line,
            "list_dir":        self.file.list_dir,
            "tree":            self.file.tree,
            "delete":          self.file.delete,
            "mkdir":           self.file.mkdir,
            "move":            self.file.move,
            "copy":            self.file.copy,
            "find":            self.file.find,
            "file_info":       self.file.file_info,

            # Кодовые
            "run_command":       self.code.run_command,
            "run_python":        self.code.run_python,
            "run_script":        self.code.run_script,
            "grep":              self.code.grep,
            "count_lines":       self.code.count_lines,
            "extract_functions": self.code.extract_functions,
            "diff":              self.code.diff,

            # Терминал
            "shell":        self.terminal.shell,
            "pip_install":  self.terminal.pip_install,
            "system_info":  self.terminal.system_info,
            "which":        self.terminal.which,

            # Стек задач
            "task_add":     self._task_add,
            "task_list":    self._task_list,
            "task_detail":  self._task_detail,
            "tasks_get":    self._tasks_get,
            "task_done":    self._task_done,
            "task_fail":    self._task_fail,

            # Навигация / просмотр (экономия контекста)
            "tool_categories":     self._tool_categories,
            "tools_in_category":   self._tools_in_category,
            "entity_list":         self._entity_list,
            "entity_detail":       self._entity_detail,

            # Управление категориями (динамическое)
            "category_add":        self._category_add,
            "category_remove":     self._category_remove,

            # Управление сущностями (динамическое)
            "entity_type_list":    self._entity_type_list,
            "entity_type_create":  self._entity_type_create,
            "entity_type_update":  self._entity_type_update,
            "entity_type_remove":  self._entity_type_remove,
            "entity_add":          self._entity_add,
            "entity_update":       self._entity_update,
            "entity_remove":       self._entity_remove,

            # Внешние менеджеры сущностей
            "manager_list":        self._manager_list,
            "manager_create":      self._manager_create,
            "manager_remove":      self._manager_remove,
            "manager_source":      self._manager_source,
            "manager_reload":      self._manager_reload,
            "manager_reset":       self._manager_reset,
            "manager_layers":      self._manager_layers,

            # Теги и поиск по теме
            "topic_search":        self._topic_search,
            "person_search":       self._person_search,
            "person_get":          self._person_get,
            "person_context_for":  self._person_context_for,
            "person_episodes":     self._person_episodes,
            "person_explain":      self._person_explain,
            "tag_add":             self._tag_add,
            "tag_remove":          self._tag_remove,
            "tag_list":            self._tag_list,

            # Самоанализ и саморазвитие
            "self_test":         self._self_test,
            "self_reflect":      self._self_reflect,
            "self_assess":       self._self_assess,
            "self_decide":       self._self_decide,
            "self_goal_add":     self._self_goal_add,
            "self_goal_list":    self._self_goal_list,
            "self_goal_done":    self._self_goal_done,
            "self_insight_add":  self._self_insight_add,
            "self_insight_list": self._self_insight_list,
            "self_journal":      self._self_journal,

            # Размышления
            "reflection_list":    self._reflection_list,
            "reflection_get":     self._reflection_get,
            "reflections_get":    self._reflections_get,
            "reflection_edit":    self._reflection_edit,
            "reflection_delete":  self._reflection_delete,
            "reflection_search":  self._reflection_search,
            "reflection_stats":   self._reflection_stats,
            "reflection_status":  self._reflection_status,
            "reflection_toggle":  self._reflection_toggle,
            "digest_run":         self._digest_run,
            "reviews_get":        self._reviews_get,

            # Скиллы (динамические паттерны задач)
            "skill_list":     self._skill_list,
            "skill_get":      self._skill_get,
            "skill_stats":    self._skill_stats,

            # GUI-инструменты (работают когда активен GUI)
            "gui_toast":     self._gui_toast,
            "gui_suggest":   self._gui_suggest,
            "ask_user":      self._ask_user,

            # Channels (Phase 6) — public channel_send/read public tools
            "add_email_channel": self._add_email_channel,
            "channel_send":  self._channel_send,
            "channel_read":  self._channel_read,

            # ОС: Процессы
            "process_list":    self.os.process_list,
            "process_detail":  self.os.process_detail,
            "process_kill":    self.os.process_kill,
            "process_start":   self.os.process_start,
            # ОС: Сервисы
            "service_list":    self.os.service_list,
            "service_control": self.os.service_control,
            # ОС: Сеть
            "net_ports":       self.os.net_ports,
            "net_ping":        self.os.net_ping,
            "net_dns":         self.os.net_dns,
            "net_http":        self.os.net_http,
            # ОС: Окна
            "window_list":     self.os.window_list,
            "window_focus":    self.os.window_focus,
            "window_close":    self.os.window_close,
            # ОС: Пакеты
            "package_list":    self.os.package_list,
            "package_install": self.os.package_install,
            # ОС: Окружение
            "env_get":         self.os.env_get,
            "env_set":         self.os.env_set,
            "sys_resources":   self.os.sys_resources,
            "scheduled_tasks": self.os.scheduled_tasks,
            # Браузер пользователя
            "open_in_browser": self.os.open_in_browser,
            # Буфер обмена и мост
            "clipboard_read":  self.os.clipboard_read,
            "clipboard_write": self.os.clipboard_write,
            "bridge_write":    self.os.bridge_write,
            "bridge_read":     self.os.bridge_read,
            "bridge_list":     self.os.bridge_list,
            "bridge_clipboard": self.os.bridge_clipboard,
            # Среда пользователя: устройства, программы, активность
            "active_window_get":    self.os.active_window_get,
            "installed_programs":   self.os.installed_programs,
            "network_devices":      self.os.network_devices,
            "user_environment":     self.os.user_environment,

            # Мониторинг активности
            "activity_summary": self._activity_summary,
            "activity_status":  self._activity_status,
            "activity_toggle":  self._activity_toggle,

            # Управление плагинами (самонаращивание инструментария)
            "plugin_list":    self._plugin_list,
            "plugin_create":  self._plugin_create,
            "plugin_remove":  self._plugin_remove,
            "plugin_quarantine_list": self._plugin_quarantine_list,
            "plugin_quarantine_restore": self._plugin_quarantine_restore,
            "plugin_source":  self._plugin_source,
            "plugin_new":     self._plugin_new,
            "plugin_edit":    self._plugin_edit,
            "plugin_validate": self._plugin_validate,
            "plugin_reset":   self._plugin_reset,
            "plugin_layers":  self._plugin_layers,
            "channel_adapter_create": self._channel_adapter_create,

            # Credential Store (зашифрованное хранилище паролей/токенов)
            "credential_save":   self._credential_save,
            "credential_get":    self._credential_get,
            "credential_list":   self._credential_list,
            "credential_list_by_service": self._credential_list_by_service,
            "credential_delete": self._credential_delete,
            "credential_update": self._credential_update,

            # Resource Connector (проверка и подключение к ресурсам)
            "resource_status":   self._resource_status,
            "resource_check":    self._resource_check,
            "resource_connect":  self._resource_connect,
            "resource_fetch":    self._resource_fetch,
            "refresh_session_state": self._refresh_session_state,
            "intent_execute": self._intent_execute,
            "capability_list": self._capability_list,
            "capability_execute": self._capability_execute,
            "navigator_apply": self._navigator_apply,
            "recipe_list": self._recipe_list,
            "surface_detect": self._surface_detect,

            # User Profile
            "user_profile_set":  self._user_profile_set,

            # Scheduler (планировщик действий)
            "schedule_create":   self._schedule_create,
            "schedule_list":     self._schedule_list,
            "schedule_toggle":   self._schedule_toggle,
            "schedule_delete":   self._schedule_delete,

            # ToolGuard (защита от зависших инструментов)
            "tool_guard_status": self._tool_guard_status,
            "tool_guard_reset":  self._tool_guard_reset,

            # Лента событий (Feed)
            "feed_read":    self._feed_read,
            "feed_search":  self._feed_search,
            "feed_push":    self._feed_push,

            # Мета-статус Koan
            "koan_status":  self._koan_status,
            "token_stats":  self._token_stats,
            "balance_info": self._balance_info,

            # Git (расширенные)
            "git_diff":     self._git_diff,
            "git_log":      self._git_log,
            "git_branch":   self._git_branch,

            # Тестирование
            "test_run":     self._test_run,

            # Сборка
            "build":        self._build,

            # Проекты
            "project_list": self._project_list,
            "project_info": self._project_info,
            "project_build": self._project_build,
            "project_reset": self._project_reset,

            # Семантическая память (RAG)
            "memory_recall":     self._memory_recall,
            "memory_reindex":    self._memory_reindex,
            "memory_stats":      self._memory_stats,
            "memory_autoindex":  self._memory_autoindex,
            "session_search":  self._session_search,
            "semantic_tag_search": self._semantic_tag_search,

            # Vision / Изображения
            "site_inspect":    self._site_inspect,
            "look":            self._tool_look,
            "body_request":    self._body_request,
            "body_wait":       self._body_wait,

            # Обучение на ошибках
            "error_stats":     self._error_stats,

            # Модель мира (autonomy world tools)
            "world_context_for":      self._world_context_for,
            "world_facts_about":      self._world_facts_about,
            "episodes_for_subject":   self._episodes_for_subject,
            "inventory_lookup":       self._inventory_lookup,
            "world_fact_record_use":  self._world_fact_record_use,
            "curiosity_propose":      self._curiosity_propose,
        }

        # Регистрируем плагины как инструменты
        self._register_plugins()

        # Авторегистрация инструментов для всех динамических сущностей
        self._register_all_entity_tools()
        self._refresh_graph_processing_modes()

        # ── Late-bound компоненты (устанавливаются через wire()) ──
        self.credential_store: Optional[CredentialStoreProtocol] = None
        self.resource_connector = None  # ResourceConnector (wired later)
        self.scheduler: Optional[SchedulerProtocol] = None
        self.skill_manager: Optional[SkillManagerProtocol] = None
        self.error_learner: Optional[ErrorLearnerProtocol] = None
        self.context_processor: Optional[ContextProcessorProtocol] = None
        self.vector_store: Optional[VectorStoreProtocol] = None
        self.llm_provider: Optional[LLMProviderProtocol] = None
        self.model_compat: Optional[Dict] = None
        self.instruction_index = None  # InstructionIndex (RAG-driven prompt selection)

        try:
            self._bootstrap_persisted_channels()
        except Exception as e:
            log.warn("channels", f"Persisted channels bootstrap failed: {e}")

        # Phase 6 slice 6f: sweep every adapter that was registered before
        # ``_bootstrap_persisted_channels`` ran (koan_self, plugin-loaded
        # channel adapters) and wire ``on_message`` into router.history.
        # Idempotent — adapters already attached via the bootstrap loop are
        # skipped via ``_router_history_attached``.
        try:
            self._attach_all_adapters_to_router_history()
        except Exception as e:
            log.warn("channels", f"router.history attach sweep failed: {e}")

        # Tool selector for smart tool filtering
        self.tool_selector = ToolSelector()
        try:
            self._bootstrap_rg6_host_demo()
        except Exception as e:
            log.warn("intent_tools", f"RG-6 host demo bootstrap failed: {e}")

    def _plugin_graph_processing_mode(self, plugin_name: str) -> str:
        plugins = getattr(self.plugin_loader, "_plugins", None)
        if not isinstance(plugins, dict):
            return "ingress_only"
        plugin = plugins.get(plugin_name) or {}
        mode = plugin.get("graph_processing_mode")
        if isinstance(mode, str) and mode in self._GRAPH_PROCESSING_MODE_VALUES:
            return mode
        return "ingress_only"

    def _classify_graph_processing_mode(self, tool_name: str) -> str:
        name = str(tool_name or "").strip()
        if not name:
            return "ingress_only"
        # Phase 6 slice 6g: explicit override map wins over plugin metadata
        # and prefix/short-name classification. This is how screen executors
        # like ``plugin:satellite_explore`` get pinned to ``bounded_sync``
        # so GraphGateway captures an ExecutionEnvelope around every call.
        override = self._TOOL_PROCESSING_MODE_OVERRIDES.get(name)
        if override and override in self._GRAPH_PROCESSING_MODE_VALUES:
            return override
        if name.startswith("plugin:"):
            return self._plugin_graph_processing_mode(name.split(":", 1)[1])
        if name in self._GRAPH_FULL_WORLD_LOOP_TOOLS:
            return "full_world_loop"
        if name in self._GRAPH_BOUNDED_SYNC_TOOLS:
            return "bounded_sync"
        if name.startswith(self._GRAPH_BOUNDED_SYNC_PREFIXES):
            return "bounded_sync"
        return "ingress_only"

    def _refresh_graph_processing_modes(self) -> None:
        self._graph_processing_modes = {
            tool_name: self._classify_graph_processing_mode(tool_name)
            for tool_name in self._registry
        }
        self._refresh_tool_visibility()

    def _plugin_visibility(self, plugin_name: str) -> str:
        plugins = getattr(self.plugin_loader, "_plugins", None)
        if isinstance(plugins, dict):
            plugin = plugins.get(plugin_name) or {}
            value = plugin.get("visibility")
            if isinstance(value, str) and value in self._TOOL_VISIBILITY_VALUES:
                return value
        return "public"

    def _plugin_execution_class(self, plugin_name: str) -> str:
        plugins = getattr(self.plugin_loader, "_plugins", None)
        if isinstance(plugins, dict):
            plugin = plugins.get(plugin_name) or {}
            value = plugin.get("execution_class")
            if isinstance(value, str) and value in self._TOOL_EXECUTION_CLASS_VALUES:
                return value
        return "general"

    def _classify_tool_visibility(self, tool_name: str) -> str:
        name = str(tool_name or "").strip()
        if not name:
            return "public"
        override = self._TOOL_VISIBILITY_OVERRIDES.get(name)
        if override in self._TOOL_VISIBILITY_VALUES:
            return override
        if name.startswith("plugin:"):
            return self._plugin_visibility(name.split(":", 1)[1])
        return "public"

    def _classify_tool_execution_class(self, tool_name: str) -> str:
        name = str(tool_name or "").strip()
        if not name:
            return "general"
        override = self._TOOL_EXECUTION_CLASS_OVERRIDES.get(name)
        if override in self._TOOL_EXECUTION_CLASS_VALUES:
            return override
        if name.startswith("plugin:"):
            return self._plugin_execution_class(name.split(":", 1)[1])
        return "general"

    def _refresh_tool_visibility(self) -> None:
        self._tool_visibility = {
            tool_name: self._classify_tool_visibility(tool_name)
            for tool_name in self._registry
        }
        self._tool_execution_class = {
            tool_name: self._classify_tool_execution_class(tool_name)
            for tool_name in self._registry
        }

    def get_tool_visibility(self, tool_name: str) -> str:
        """Phase 2a: return ``public``/``internal`` metadata for ``tool_name``.

        Read-only; dispatcher behaviour does not depend on this until Phase 2b.
        """
        if tool_name in self._tool_visibility:
            return self._tool_visibility[tool_name]
        return self._classify_tool_visibility(tool_name)

    def get_tool_execution_class(self, tool_name: str) -> str:
        """Phase 2a: return ``general``/``raw_executor``/``gateway_facade`` metadata."""
        if tool_name in self._tool_execution_class:
            return self._tool_execution_class[tool_name]
        return self._classify_tool_execution_class(tool_name)

    def _ensure_generic_web_recipe_loaded(self, recipe_id: str, recipe_path: str = "") -> bool:
        recipe_id = str(recipe_id or "").strip()
        recipe_path = str(recipe_path or "").strip()
        if not recipe_id:
            return False
        try:
            status = self.call("channel_adapter_generic_web", action="status", recipe_id=recipe_id)
            if (status or {}).get("recipe_loaded"):
                return True
            if recipe_path:
                loaded = self.call("channel_adapter_generic_web", action="load_recipe", recipe_path=recipe_path)
                return bool((loaded or {}).get("success"))
        except Exception:
            return False
        return False

    def _restore_root_channel_adapter(self, channel_key: str, data: Dict[str, Any]):
        from channels import EmailAdapter, GenericWebRecipeAdapter, TelegramMonitorAdapter

        adapter_name = str(data.get("adapter") or "")
        metadata = dict(data.get("metadata") or {})
        if _is_disabled_channel_key(channel_key):
            return None
        if adapter_name == "email_adapter" and channel_key.startswith("email:"):
            account = str(metadata.get("account") or channel_key.split(":", 1)[1]).strip().lower()
            return EmailAdapter(account=account, credential_vault=self.credential_store)
        if adapter_name == "telegram_monitor_adapter" and channel_key.startswith("telegram:"):
            return TelegramMonitorAdapter(self, root_channel_key=channel_key)
        if adapter_name == "channel_adapter_generic_web":
            recipe_id = str(metadata.get("recipe_id") or "").strip()
            recipe_path = str(metadata.get("recipe_path") or "").strip()
            if recipe_id:
                self._ensure_generic_web_recipe_loaded(recipe_id, recipe_path)
                return GenericWebRecipeAdapter(self, recipe_id=recipe_id, root_channel_key=channel_key)
        return None

    def _restore_subchannel_adapter(self, channel_key: str, data: Dict[str, Any]):
        from channels import EmailAdapter, GenericWebRecipeAdapter, TelegramMonitorAdapter

        parent_key = str(data.get("parent_channel_key") or "")
        if not parent_key:
            return None
        if _is_disabled_channel_key(channel_key) or _is_disabled_channel_key(parent_key):
            return None
        parent = self.channel_store.get_channel(parent_key) or {}
        parent_data = dict(parent.get("data") or {})
        metadata = dict(data.get("metadata") or {})
        adapter_name = str(parent_data.get("adapter") or data.get("adapter") or "")

        if adapter_name == "email_adapter" and parent_key.startswith("email:"):
            folder = str(metadata.get("folder") or channel_key.split(":")[-1] or "INBOX")
            return EmailAdapter(
                account=parent_key.split(":", 1)[1],
                credential_vault=self.credential_store,
                default_folder=folder,
            )
        if adapter_name == "telegram_monitor_adapter" and parent_key.startswith("telegram:"):
            return TelegramMonitorAdapter(
                self,
                root_channel_key=parent_key,
                default_channel_key=channel_key,
                default_chat_ref=(metadata.get("chat_ref") or metadata.get("username") or metadata.get("chat_id")),
            )
        if adapter_name == "channel_adapter_generic_web":
            recipe_meta = dict(parent_data.get("metadata") or {})
            recipe_id = str(metadata.get("recipe_id") or recipe_meta.get("recipe_id") or "").strip()
            recipe_path = str(metadata.get("recipe_path") or recipe_meta.get("recipe_path") or "").strip()
            if recipe_id:
                self._ensure_generic_web_recipe_loaded(recipe_id, recipe_path)
                return GenericWebRecipeAdapter(
                    self,
                    recipe_id=recipe_id,
                    root_channel_key=channel_key,
                    default_vars=metadata,
                )
        return self.channel_registry.resolve(parent_key)

    def _bootstrap_persisted_channels(self) -> None:
        for item in self.channel_store.list_channels():
            data = dict(item.get("data") or {})
            channel_key = str(data.get("channel_key") or "").strip()
            if (
                not channel_key
                or channel_key == "koan:self"
                or _is_disabled_channel_key(channel_key)
                or self.channel_registry.has_exact(channel_key)
            ):
                continue
            adapter = self._restore_root_channel_adapter(channel_key, data)
            if adapter is None:
                continue
            self.channel_registry.register(
                channel_key,
                adapter,
                channel_type=str(getattr(adapter, "channel_type", data.get("adapter") or "")),
            )
            self._attach_adapter_to_router_history(channel_key, adapter)

        for item in self.channel_store.list_subchannels():
            data = dict(item.get("data") or {})
            channel_key = str(data.get("channel_key") or "").strip()
            parent_key = str(data.get("parent_channel_key") or "").strip()
            if (
                not channel_key
                or _is_disabled_channel_key(channel_key)
                or _is_disabled_channel_key(parent_key)
                or self.channel_registry.has_exact(channel_key)
            ):
                continue
            adapter = self._restore_subchannel_adapter(channel_key, data)
            if adapter is None:
                continue
            self.channel_registry.register(channel_key, adapter)
            self._attach_adapter_to_router_history(channel_key, adapter)

    def _attach_adapter_to_router_history(
        self, channel_key: str, adapter: Any
    ) -> bool:
        """Phase 6 slice 6f — wire ``adapter.on_message`` into router.history.

        Idempotent: a given ``channel_key`` is only attached once. Adapters
        that don't expose an ``on_message`` callback (e.g. pull-based
        ``ChannelAdapterMixin`` implementations) are silently skipped — they
        stay reachable through the registry but contribute nothing to the
        router-side history buffer for ``channel_read``.

        Returns ``True`` when a fresh attachment was performed.
        """
        if not channel_key or adapter is None:
            return False
        attached = getattr(self, "_router_history_attached", None)
        if attached is None:
            self._router_history_attached = set()
            attached = self._router_history_attached
        if channel_key in attached:
            return False
        on_message = getattr(adapter, "on_message", None)
        if not callable(on_message):
            return False
        router = getattr(self, "channel_router", None)
        if router is None:
            return False
        history = getattr(router, "history", None)
        if history is None or not hasattr(history, "record"):
            return False
        try:
            on_message(history.record)
        except Exception as exc:
            log.warn(
                "channels",
                f"router.history attach failed for {channel_key}: {exc}",
            )
            return False
        attached.add(channel_key)
        return True

    def _attach_all_adapters_to_router_history(self) -> int:
        """Walk every registered channel adapter and ensure router.history
        is wired up. Returns the number of *new* attachments performed.
        """
        registry = getattr(self, "channel_registry", None)
        if registry is None or not hasattr(registry, "items"):
            return 0
        new_count = 0
        for channel_key, adapter in registry.items():
            if self._attach_adapter_to_router_history(channel_key, adapter):
                new_count += 1
        return new_count

    def _ensure_channel_transport(self, channel: str) -> bool:
        """Ensure a known channel has a router transport when possible."""
        name = str(channel or "").strip()
        router = getattr(self, "channel_router", None)
        if router is None or not name:
            return False
        if router.has(name):
            return True
        if name != "telegram":
            return False
        try:
            gateway = getattr(self, "graph_gateway", None)
            if gateway is None:
                from graph_gateway import make_graph_gateway

                gateway = make_graph_gateway(self)
                self.graph_gateway = gateway
            router.register(TelegramGatewayTransport(gateway))
            return router.has(name)
        except Exception as exc:
            log.warn("channels", f"telegram transport lazy wiring failed: {exc}")
            return False

    def set_project_dir(self, project_dir: Optional[str]):
        """Установить текущую папку проекта для валидации путей."""
        self._project_dir = project_dir

    # ─── Dependency Injection ───

    def _dispatch_call(self, tool_name, model_kwargs, *, trusted_handler_bind=None,
                       _trusted_synchronous=False, _trusted_body_diagnostics=False):
        # Reject before DispatcherMixin initializes guard/receipts/telemetry.
        reserved = {'_body_scope', '_continuation_client', '_body_client', '_body_binding',
                    '_body_authority', '_body_capability', '_body_request_id', '_body_context_ref',
                    '_trusted_synchronous', 'trusted_handler_bind', '_trusted_body_diagnostics'}
        unwrapped = model_kwargs
        while type(unwrapped) is dict and set(unwrapped) == {'args'}:
            unwrapped = unwrapped['args']
        if reserved.intersection(model_kwargs) or (type(unwrapped) is dict and reserved.intersection(unwrapped)):
            return {'success': False, 'error': 'Reserved Body argument'}
        return DispatcherMixin._dispatch_call(
            self, tool_name, model_kwargs, trusted_handler_bind=trusted_handler_bind,
            _trusted_synchronous=_trusted_synchronous,
            _trusted_body_diagnostics=_trusted_body_diagnostics)

    def call_body_owned(self, name, args, scope, *, _continuation_client=None):
        reserved = {'_body_scope', '_continuation_client', '_body_client',
                    '_body_binding', '_body_authority', '_body_capability',
                    '_body_request_id', '_body_context_ref'}
        if _continuation_client is not None:
            from body_continuation_host import _Client
            if (type(_continuation_client) is not _Client
                    or _continuation_client.binding.host.tools is not self):
                return {"success": False, "error": "Reserved Body argument"}
            projection = _continuation_client._projection()
            if type(name) is not str or name != 'body_request':
                raise ValueError('body-bound-tools')
            if (type(args) is dict
                    and all(type(key) is str for key in args)
                    and reserved.intersection(args)):
                return {"success": False, "error": "Reserved Body argument"}
            if (type(args) is not dict
                    or any(type(key) is not str for key in args)
                    or set(args) != {'tool', 'op', 'args', 'reason'}
                    or type(args['args']) is not dict
                    or any(type(key) is not str for key in args['args'])):
                raise ValueError('body-bound-invalid-arguments')
            from body_bridge import _bound_arguments
            detached = _bound_arguments(args['tool'], args['op'], args['args'],
                                        args['reason'], projection=projection)
            args = {'tool': 'eyes', 'op': 'find', 'args': detached,
                    'reason': args['reason']}
        elif reserved.intersection(args):
            return {"success": False, "error": "Reserved Body argument"}
        if ((scope is None and _continuation_client is None)
                or name not in {"body_request", "body_wait"}):
            return self.call(name, **args)
        def bind(canonical_name, registered_handler):
            if canonical_name not in {"body_request", "body_wait"}:
                return registered_handler
            def invoke(**model_args):
                if reserved.intersection(model_args):
                    return {"success": False, "error": "Reserved Body argument"}
                trusted = {'_body_scope': scope}
                if canonical_name == 'body_request' and _continuation_client is not None:
                    trusted['_continuation_client'] = _continuation_client
                return registered_handler(**model_args, **trusted)
            return invoke
        return self._dispatch_call(name, args, trusted_handler_bind=bind,
                                   _trusted_synchronous=(_continuation_client is not None),
                                   _trusted_body_diagnostics=(_continuation_client is not None))

    def wire(self, *,
             credential_store: Optional[CredentialStoreProtocol] = None,
             resource_connector = None,
             vision_describer = None,
             smart_look = None,
             feature_flags = None,
             scheduler: Optional[SchedulerProtocol] = None,
             skill_manager: Optional[SkillManagerProtocol] = None,
             error_learner: Optional[ErrorLearnerProtocol] = None,
             context_processor: Optional[ContextProcessorProtocol] = None,
             vector_store: Optional[VectorStoreProtocol] = None,
             llm_provider: Optional[LLMProviderProtocol] = None,
             model_compat: Optional[Dict] = None,
             instruction_index = None,
             sse_bus = None,
             graph_gateway = None,
             body_image_delivery = None,
             body_image_config = None,
             body_screen_text_delivery = None,
             body_screen_text_config = None,
             ) -> None:
        """Подключить внешние компоненты через DI (вместо monkey-patching).

        Вызывается из consciousness.py после инициализации всех подсистем.
        Заменяет разрозненные ``self.tools.X = self.X`` присваивания.
        """
        if sse_bus is not None:
            self._sse_bus = sse_bus
        if body_screen_text_delivery is not None:
            from body_screen_text_delivery import ScreenTextDeliveryAuthority
            if type(body_screen_text_delivery) is not ScreenTextDeliveryAuthority:
                raise TypeError("screen text authority required")
            self._body_screen_text_config = body_screen_text_config
            self._agent_executor_v2._body_screen_text_delivery = body_screen_text_delivery
        if body_image_delivery is not None:
            from body_image_delivery import ImageDeliveryAuthority
            if type(body_image_delivery) is not ImageDeliveryAuthority:
                raise TypeError("explicit image delivery authority required")
            self._body_image_config = body_image_config
            self._agent_executor_v2._body_image_delivery = body_image_delivery
        if credential_store is not None:
            self.credential_store = credential_store
        if resource_connector is not None:
            self.resource_connector = resource_connector
        if vision_describer is not None:
            self._vision_describer = vision_describer
        if smart_look is not None:
            self._smart_look = smart_look
        if feature_flags is not None:
            self.feature_flags = feature_flags
        if scheduler is not None:
            self.scheduler = scheduler
        if skill_manager is not None:
            self.skill_manager = skill_manager
        if error_learner is not None:
            self.error_learner = error_learner
        if context_processor is not None:
            self.context_processor = context_processor
        if vector_store is not None:
            self.vector_store = vector_store
            # Индексируем плагины в RAG (в фоне)
            self._index_plugins_to_rag()
            # Wire tool selector with vector store
            self.tool_selector.wire(vector_store=vector_store)
            self.tool_selector.wire(tools_manager=self)
            # Проактивно индексируем инструменты для семантического поиска
            import threading
            threading.Thread(
                target=self.tool_selector.index_tools,
                daemon=True, name="tool-selector-index",
            ).start()
        if llm_provider is not None:
            self.llm_provider = llm_provider
            # Wire EntityExecutor with LLM provider + tools_manager + enricher
            if hasattr(self, 'entity_executor') and self.entity_executor is not None:
                # Create Enricher with lazy LLM callable
                try:
                    enricher = Enricher(
                        self.entity_manager,
                        llm_fn=lambda prompt: llm_provider.generate(prompt),
                        registry=self._entity_registry,
                    )
                    self.enricher = enricher
                except Exception as e:
                    enricher = None
                    log.warn("lifecycle", f"Enricher creation failed: {e}")

                self.entity_executor.wire(
                    llm_provider=llm_provider,
                    tools_manager=self,
                    enricher=enricher,
                )
                # Register context builder adapters
                try:
                    from action_context import register_entity_builders
                    n = register_entity_builders(self.entity_executor)
                    log.ok("lifecycle", f"Registered {n} context builders + enricher")
                except Exception as e:
                    log.warn("lifecycle", f"Context builder registration failed: {e}")
        if model_compat is not None:
            self.model_compat = model_compat
        if instruction_index is not None:
            self.instruction_index = instruction_index

        # Phase 6 slice 6c: when a GraphGateway is supplied, route the
        # ``telegram`` channel through it (gateway → plugin:telegram_monitor).
        if graph_gateway is not None:
            try:
                self.graph_gateway = graph_gateway
                router = getattr(self, "channel_router", None)
                if router is not None and not router.has("telegram"):
                    router.register(TelegramGatewayTransport(graph_gateway))
            except Exception as exc:  # never let wiring errors abort startup
                log.warn("channels", f"telegram gateway transport wiring failed: {exc}")

        # Always wire tool_selector with self (tools_manager)
        self.tool_selector.wire(tools_manager=self)

        wired = [k for k, v in [
            ("credentials", credential_store), ("resources", resource_connector),
            ("vision", vision_describer), ("flags", feature_flags),
            ("scheduler", scheduler),
            ("skills", skill_manager), ("errors", error_learner),
            ("ctx_proc", context_processor), ("vector", vector_store),
            ("llm", llm_provider), ("compat", model_compat),
        ] if v is not None]
        if wired:
            log.ok("tools", f"wire(): подключены {', '.join(wired)}")

        # Autostart plugins ПОСЛЕ подключения credential_store
        if credential_store is not None:
            self.plugin_loader.run_autostart_plugins()

    # ═══════════════════════════════════════════════════════════════
    #  Agent executor helpers (lazy resolution)
    # ═══════════════════════════════════════════════════════════════

    def _agent_llm_fn(self, messages, tools, *, body_image_session=None, body_screen_text_session=None):
        """LLM callable for AgentExecutor — resolved at call time."""
        provider = getattr(self, "llm_provider", None)
        if provider is None:
            raise RuntimeError("LLM provider not wired")
        image_attempt = (body_image_session.prepare(provider, getattr(self, "_body_image_config", None), messages)
                         if body_image_session is not None else None)
        text_attempt = (body_screen_text_session.prepare(provider, getattr(self, "_body_screen_text_config", None), messages)
                        if body_screen_text_session is not None else None)
        if image_attempt is not None and text_attempt is not None:
            body_image_session.close()
            body_screen_text_session.close()
            raise ValueError("private delivery conflict")
        attempt = text_attempt if text_attempt is not None else image_attempt
        if attempt is not None:
            response = attempt.send(tools=tools, stream=False)
            try:
                result = response.json()
                if type(result) is not dict:
                    raise ValueError("invalid private response")
                return result
            except Exception:
                raise ValueError("local private response unavailable") from None
            finally:
                try:
                    response.close()
                except Exception:
                    raise ValueError("local private response unavailable") from None
        return provider.chat_sync(messages, tools=tools)

    def _agent_tool_fn(self, name, args, *, body_image_scope=None):
        """Tool callable for AgentExecutor — resolved at call time."""
        if body_image_scope is not None and name in {"body_request", "body_wait"}:
            return self.call_body_owned(name, args, body_image_scope)
        return self.call(name, **(args or {}))

    def sync_queues(self):
        """Sync queue references from reflections after reflections.wire().

        Must be called AFTER reflections.wire() so that QueueAdapters exist.
        Updates task_stack, review_stack, ctx_stack, review_manager.
        Also re-syncs introspection._task_stack.
        """
        r = self.reflections
        self.task_stack = getattr(r, '_all_task_stack', None) or r._task_stack
        self.review_stack = r._review_stack
        self.ctx_stack = r._ctx_stack
        self.review_manager = r._review_manager  # alias → ReviewQueue
        # Re-sync introspection
        if self.introspection:
            self.introspection._task_stack = self.task_stack
        # CC-C: подключить bridge ControlRuntime в FileTools.
        # Lazy lookup через лямбду — singleton может появиться позже,
        # либо отсутствовать (kill-switch).
        try:
            self.file.set_control_runtime_provider(
                lambda: getattr(r, "get_control_runtime", lambda: None)()
            )
        except Exception:
            pass
        log.ok("tools", "sync_queues(): task/review/ctx queues synced from reflections")

    # ─── Auto-registration of entity tools ───

    def _register_all_entity_tools(self):
        """Зарегистрировать инструменты для всех динамических типов сущностей.

        Types with specialized tools (tasks, reviews) are skipped —
        they have dedicated task_add/task_list/task_done etc. in tool_schemas.py
        and are managed via QueueAdapter/ReviewQueue.
        """
        from .constants import SPECIALIZED_ENTITY_TYPES
        for type_id in self.entity_manager.get_dynamic_types():
            if type_id in SPECIALIZED_ENTITY_TYPES:
                continue
            self._register_entity_tools_for(type_id)
        # Кастомные инструменты из внешних менеджеров (поверх CRUD)
        self._register_manager_custom_tools()

    def _register_manager_custom_tools(self):
        """Зарегистрировать кастомные инструменты всех внешних менеджеров."""
        for type_id in self.manager_loader.get_managed_types():
            custom = self.manager_loader.get_custom_tools(type_id)
            for name, fn in custom.items():
                # Обёртка: инжектим koan-мост
                self._registry[name] = self._make_manager_tool_caller(name, fn)
            if custom:
                # Добавляем кастомные инструменты в категорию типа
                if type_id in self._categories:
                    existing_tools = self._categories[type_id].get("tools", [])
                    for tname in custom:
                        if tname not in existing_tools:
                            existing_tools.append(tname)
                    self._categories[type_id]["tools"] = existing_tools
                    self._categories[type_id]["managed"] = True
        self._refresh_graph_processing_modes()

    def _make_manager_tool_caller(self, tool_name: str, fn):
        """Обёртка для кастомного инструмента менеджера (инжекция koan-моста)."""
        def caller(**kwargs):
            if self.plugin_loader._koan_bridge is not None:
                kwargs["koan"] = self.plugin_loader._koan_bridge
            try:
                result = fn(**kwargs)
                if not isinstance(result, dict):
                    result = {"success": True, "result": result}
                return result
            except Exception as e:
                import traceback
                return {"success": False, "error": f"Ошибка менеджера ({tool_name}): {e}",
                        "traceback": traceback.format_exc()}
        return caller

    def _register_entity_tools_for(self, type_id: str):
        """Зарегистрировать авто-инструменты для одного динамического типа."""
        # Генерируем callables
        tools = self.entity_manager.generate_tools(type_id)
        for name, fn in tools.items():
            self._registry[name] = fn

        # Добавляем категорию
        cat = self.entity_manager.generate_category(type_id)
        if cat:
            self._categories[type_id] = cat

        self._refresh_graph_processing_modes()
        log.ok("entities", f"Авто-инструменты для '{type_id}': {', '.join(tools.keys())}")

    def _unregister_entity_tools_for(self, type_id: str):
        """Удалить авто-инструменты динамического типа."""
        for name in self.entity_manager.tool_names_for_type(type_id):
            self._registry.pop(name, None)
        self._categories.pop(type_id, None)
        self._refresh_graph_processing_modes()
        log.ok("entities", f"Удалены инструменты для '{type_id}'")

    def _register_plugins(self):
        """Зарегистрировать все загруженные плагины в _registry.

        После (пере)регистрации — триггерит RAG-индексацию:
          - VectorStore (если подключён через wire)
          - InstructionIndex (если подключён через wire)
        Это гарантирует, что plugin_create/plugin_edit/plugin_remove/plugin_reset
        моментально обновляют семантический поиск и RAG-driven prompt selection.
        """
        for name in self.plugin_loader.names:
            self._registry[f"plugin:{name}"] = self._make_plugin_caller(name)
        self._refresh_graph_processing_modes()
        # Триггерим RAG-индексацию (безопасно до wire — guard'ы внутри)
        self._index_plugins_to_rag()
        self._reindex_instruction_plugins()

    def _reindex_instruction_plugins(self):
        """Переиндексировать plugin-карточки в InstructionIndex (в фоне)."""
        ii = getattr(self, "instruction_index", None)
        if ii is None:
            return

        def _do():
            try:
                ii.reindex_plugins(self.plugin_loader)
            except Exception as e:
                log.warn("plugins", f"InstructionIndex re-index: {e}")

        t = threading.Thread(target=_do, daemon=True,
                             name="instruction-index-plugins")
        t.start()

    def _make_plugin_caller(self, plugin_name: str):
        """Создать callable для плагина."""
        def caller(**kwargs):
            return self.plugin_loader.call(plugin_name, **kwargs)
        return caller

    def _index_plugins_to_rag(self):
        """Индексировать плагины в RAG (в фоновом потоке).

        Передаёт и метаданные плагинов, и .md инструкции (LLM prompt text).
        """
        vs = getattr(self, "vector_store", None)
        if vs is None:
            return
        plugins = self.plugin_loader._plugins
        if not plugins:
            return
        instructions = self.plugin_loader._instructions

        def _do():
            try:
                vs.index_plugins(plugins, instructions=instructions)
            except Exception as e:
                log.warn("plugins", f"RAG-индексация плагинов: {e}")

        t = threading.Thread(target=_do, daemon=True)
        t.start()

    def reload_plugins(self) -> int:
        """Перезагрузить все плагины и обновить реестр."""
        old_keys = [k for k in self._registry if k.startswith("plugin:")]
        for k in old_keys:
            del self._registry[k]
        count = self.plugin_loader.reload()
        self._register_plugins()
        # Переиндексируем плагины в RAG
        self._index_plugins_to_rag()
        # Инвалидировать кэши tool_selector (новые плагины, новые теги)
        self.tool_selector.invalidate()
        # Переиндексировать tool_selector (в фоне)
        import threading
        threading.Thread(
            target=self.tool_selector.index_tools,
            daemon=True, name="tool-selector-reindex",
        ).start()
        log.ok("plugins", f"Перезагружено: {count} плагин(ов)")
        return count

    # ─── Dynamic Categories ───

    def _load_categories(self):
        """Загрузить категории: встроенные + пользовательские из JSON."""
        self._categories = {}
        for cat_id, cat in BUILTIN_CATEGORIES.items():
            self._categories[cat_id] = dict(cat)

        cat_file = self._config_dir / "tool_categories.json"
        if cat_file.exists():
            try:
                custom = json.loads(cat_file.read_text(encoding='utf-8'))
                for cat_id, cat in custom.items():
                    if cat_id in self._categories:
                        existing = self._categories[cat_id]
                        if "extra_tools" in cat:
                            existing["tools"] = list(existing["tools"]) + cat["extra_tools"]
                    else:
                        cat["builtin"] = False
                        self._categories[cat_id] = cat
                log.ok("categories", f"Загружено {len(custom)} пользовательских категорий")
            except (json.JSONDecodeError, OSError):
                log.warn("categories", "Повреждённый файл категорий")

    def _save_custom_categories(self):
        """Сохранить пользовательские категории в JSON."""
        custom = {}
        for cat_id, cat in self._categories.items():
            if not cat.get("builtin", False):
                custom[cat_id] = {k: v for k, v in cat.items() if k != "builtin"}

        cat_file = self._config_dir / "tool_categories.json"
        tmp = cat_file.with_suffix('.tmp')
        tmp.write_text(json.dumps(custom, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(str(tmp), str(cat_file))

    # ─── Entity Providers ───

    def _accept_wake_request(self, request):
        """Durably queue a prepared wake for background context consumption.

        This requests attention; it does not start microphone capture.
        Only identifiers and confidence enter the queue, never remote text.
        """
        from prepared_wake import enqueue_prepared_wake
        return enqueue_prepared_wake(self.entity_manager,request.meta.message_id,source='wake_request',
            payload=dict(device_id=request.meta.device_id,observed_at=request.meta.observed_at,confidence=request.confidence))

    def activate_body_journal(self, **binding):
        """Provision exactly one owner per trusted scope; does not start it."""
        # The ordinary host has a retained namespace and must use its exact
        # admission, never raw scope/transport/path arguments.
        if getattr(self, '_body_namespace_owner', None) is not None:
            raise ValueError('body journal activation unavailable')
        from prepared_wake import BodyJournalOwner
        scope = binding.get('scope')
        with self._body_journal_lock:
            if self._body_journals_stopped or scope in self._body_journals:
                raise ValueError('body journal activation unavailable')
            owner = BodyJournalOwner(self.entity_manager,self.domain_services,**binding)
            self._body_journals[scope] = owner
            return owner

    def _activate_owned_body_journal(self, *, required_revision=None, transition=False):
        """Explicit host opt-in from the retained ordinary namespace; inert."""
        from body_journal_binding import open_owned_body_journal
        with self._body_journal_lock:
            if self._body_journals_stopped:
                raise RuntimeError('body-journal-unavailable')
            owner = open_owned_body_journal(self, required_revision=required_revision, transition=transition)
            self._body_journals[owner.consumer.scope] = owner
            return owner

    def stop_body_journals(self, timeout=1.0):
        """False preserves every shared DB dependency for a later cleanup retry."""
        with self._body_journal_lock:
            self._body_journals_stopped = True
            completed = True
            for owner in self._body_journals.values():
                if not owner.stop(timeout):
                    completed = False
            return completed

    def _accept_body_wake_request(self, request):
        from prepared_wake import enqueue_prepared_wake
        return enqueue_prepared_wake(self.entity_manager,request.meta.message_id,source='body_event',
            context_ref=request.context_ref,max_pending=64,payload=dict(device_id=request.meta.device_id,
                observed_at=request.meta.observed_at,event_ref=request.event_ref,request_ref=request.request_ref,
                scope_ref=request.scope_ref,policy_revision=request.policy_revision))

    def register_entity_providers(self, memory=None, context=None, registry=None):
        """Зарегистрировать провайдеры встроенных сущностей."""
        if memory:
            self._entity_providers["memories"] = memory
        if context:
            self._entity_providers["contexts"] = context
        if registry:
            self._entity_providers["projects"] = registry
        log.ok("tools", f"Провайдеры сущностей: {', '.join(self._entity_providers.keys())}")

    # ─── Task Stack Tools ───

    # Task fields that are internal — should not be shown to the end user.
    _INTERNAL_TASK_FIELDS = frozenset({
        "source",          # internal origin (agent/system/user)
        "created_at",      # timestamp noise
        "started_at",      # internal lifecycle
        "completed_at",    # internal lifecycle
        "result",          # internal lifecycle
        "error",           # internal lifecycle
        "context_ref",     # internal FK
        "recreated_from",  # internal FK
        "retry_count",     # internal counter
        "attached_context",# internal blob
    })

    @staticmethod
    def _sanitize_task_for_llm(task: dict, *, strip_id: bool = False) -> dict:
        """Strip internal fields from task before returning to LLM."""
        if not isinstance(task, dict):
            return task
        cleaned = {k: v for k, v in task.items()
                   if k not in ToolsManager._INTERNAL_TASK_FIELDS}
        if strip_id:
            cleaned.pop("id", None)
        return cleaned

    def _task_add(self, **kwargs):
        """Добавить задачу в стек."""
        title = kwargs.get("title", "")
        description = kwargs.get("description", "")
        if not title and description:
            title = description[:100]
            description = ""
        if not title:
            return {"success": False, "error": "Нужен аргумент title"}
        source = kwargs.get("source", "agent")
        priority = kwargs.get("priority", "normal")
        task = self.task_stack.add(title, description, source, priority)
        return {"success": True, "task": self._sanitize_task_for_llm(task, strip_id=True)}

    def _task_list(self, **kwargs):
        """Компактный список задач (заголовки без описаний)."""
        status = kwargs.get("status", None)
        titles = self.task_stack.list_titles(status)
        summary = self.task_stack.summary()
        # Strip internal fields from each task in the list
        clean_titles = [self._sanitize_task_for_llm(t) for t in titles]
        return {"success": True, "tasks": clean_titles, "summary": summary,
                "_hint": "IDs are for internal tool calls only. Never show IDs (#N) to the user. Summarize naturally."}

    def _task_detail(self, **kwargs):
        """Полная информация о задаче по ID."""
        task_id = _coerce_int_id(kwargs.get("id"))
        if task_id is None:
            return {"success": False,
                    "error": "Argument id is required (integer)"}
        task = self.task_stack.get_task(task_id)
        if task is None:
            return {"success": False, "error": f"Задача #{task_id} не найдена"}
        return {"success": True, "task": self._sanitize_task_for_llm(task),
                "_hint": "Do not mention the task ID to the user. Describe the task naturally."}

    def _entity_get_alias(self, type_id: str, **kwargs):
        """Compatibility alias for plural {type}_get calls expected by the LLM."""
        entry_id = _coerce_int_id(kwargs.get("id"))
        if entry_id is None:
            return {"success": False, "error": "Argument id is required (integer)"}
        return self.entity_manager.get_entry(type_id, entry_id)

    def _tasks_get(self, **kwargs):
        return self._entity_get_alias("tasks", **kwargs)

    def _reviews_get(self, **kwargs):
        return self._entity_get_alias("reviews", **kwargs)

    def _reflections_get(self, **kwargs):
        return self._entity_get_alias("reflections", **kwargs)

    def _task_done(self, **kwargs):
        """Отметить задачу выполненной."""
        task_id = _coerce_int_id(kwargs.get("id"))
        if task_id is None:
            return {"success": False,
                    "error": "Argument id is required (integer)"}
        ok = self.task_stack.complete(task_id, kwargs.get("result", ""))
        return {"success": ok, "error": "" if ok else f"Задача #{task_id} не найдена"}

    def _task_fail(self, **kwargs):
        """Отметить задачу проваленной."""
        task_id = _coerce_int_id(kwargs.get("id"))
        if task_id is None:
            return {"success": False,
                    "error": "Argument id is required (integer)"}
        ok = self.task_stack.fail(task_id, kwargs.get("error", ""))
        return {"success": ok, "error": "" if ok else f"Задача #{task_id} не найдена"}

    # ─── Browse / Navigation Tools ───

    def _tool_categories(self, **kwargs):
        """Список категорий инструментов."""
        cats = []
        for cat_id, cat in self._categories.items():
            cats.append({
                "category": cat_id,
                "icon": cat.get("icon", "📦"),
                "title": cat.get("title", cat_id),
                "description": cat.get("description", ""),
                "tools_count": len(cat.get("tools", [])),
                "builtin": cat.get("builtin", False)
            })
        plugin_names = self.plugin_loader.names
        if plugin_names:
            cats.append({
                "category": "plugins",
                "icon": "🔌",
                "title": "Плагины",
                "description": f"Пользовательские плагины: {', '.join(plugin_names)}",
                "tools_count": len(plugin_names),
                "builtin": True
            })
        return {"success": True, "categories": cats}

    def _tools_in_category(self, **kwargs):
        """Инструменты в категории с полными описаниями."""
        category = kwargs.get("category", "")
        if not category:
            available = list(self._categories.keys()) + (["plugins"] if self.plugin_loader.names else [])
            return {"success": False, "error": "Нужен аргумент category", "available": available}

        all_descriptions = self._get_all_descriptions()

        if category == "plugins":
            tools = {}
            for name, desc in self.plugin_loader.list_plugins().items():
                plugin_info = self.plugin_loader.get_plugin_info(name)
                args_str = ""
                if plugin_info and plugin_info.get("args"):
                    args_str = " (" + ", ".join(f"{k}" for k in plugin_info["args"]) + ")"
                tools[f"plugin:{name}"] = f"{desc}{args_str}"
            return {"success": True, "category": "plugins", "tools": tools}

        if category not in self._categories:
            available = list(self._categories.keys()) + (["plugins"] if self.plugin_loader.names else [])
            return {"success": False, "error": f"Категория '{category}' не найдена", "available": available}

        cat = self._categories[category]
        tools = {}
        if cat.get("entity_type"):
            tools.update(self.entity_manager.generate_tool_descriptions(category))
        else:
            for tool_name in cat.get("tools", []):
                tools[tool_name] = all_descriptions.get(tool_name, "нет описания")

        return {"success": True, "category": category, "title": cat.get("title", category), "tools": tools}

    # ─── Category Management ───

    def _category_add(self, **kwargs):
        """Добавить или обновить пользовательскую категорию."""
        cat_id = kwargs.get("id", "")
        if not cat_id:
            return {"success": False, "error": "Нужен аргумент id"}

        safe_id = "".join(c if c.isalnum() or c == "_" else "_" for c in cat_id).lower().strip("_")
        if not safe_id:
            return {"success": False, "error": "Невалидный id категории"}

        if safe_id in self._categories and self._categories[safe_id].get("builtin", False):
            return {"success": False, "error": f"Категория '{safe_id}' встроенная — нельзя перезаписать"}

        title = kwargs.get("title", safe_id)
        description = kwargs.get("description", "")
        icon = kwargs.get("icon", "📦")
        tools = kwargs.get("tools", [])
        if isinstance(tools, str):
            tools = [t.strip() for t in tools.split(",") if t.strip()]

        self._categories[safe_id] = {
            "icon": icon,
            "title": title,
            "description": description,
            "tools": tools,
            "builtin": False
        }
        self._save_custom_categories()
        log.ok("categories", f"Категория добавлена: {safe_id} ({title})")
        return {"success": True, "category": safe_id, "title": title, "tools_count": len(tools)}

    def _category_remove(self, **kwargs):
        """Удалить пользовательскую категорию."""
        cat_id = kwargs.get("id", "")
        if not cat_id:
            return {"success": False, "error": "Нужен аргумент id"}

        if cat_id not in self._categories:
            return {"success": False, "error": f"Категория '{cat_id}' не найдена"}

        if self._categories[cat_id].get("builtin", False):
            return {"success": False, "error": f"Категория '{cat_id}' встроенная — нельзя удалить"}

        del self._categories[cat_id]
        self._save_custom_categories()
        log.ok("categories", f"Категория удалена: {cat_id}")
        return {"success": True, "deleted": cat_id}

    # ── Reflection/Introspection/Skill tools: see reflection_tools.py ──

    # ─── Channel tools (Phase 6) ───

    def _add_email_channel(self, **kwargs):
        from email_connection_flow import connect_readonly_email_channel, safe_email_connection_result

        account = str(kwargs.get("account") or kwargs.get("email") or kwargs.get("target_ref") or "").strip().lower()
        channel_key = str(kwargs.get("channel_key") or "").strip().lower()
        if not account and channel_key.startswith("email:"):
            account = channel_key.split(":", 1)[1].strip().lower()
        result = connect_readonly_email_channel(
            tools=self,
            entity_manager=getattr(self, "entity_manager", None),
            account=account,
            channel_key=channel_key,
            title=str(kwargs.get("title") or "Email"),
            app_password=str(kwargs.get("app_password") or kwargs.get("password") or ""),
            secrets_ref=str(kwargs.get("secrets_ref") or kwargs.get("secret_ref") or ""),
        )
        return safe_email_connection_result(result)

    def _channel_send(self, **kwargs):
        """Public ``channel_send`` tool — dispatches via ``ChannelToolRouter``.

        Channels must have a transport registered with the router (gui via
        :class:`RegistryTransport`, telegram via :class:`TelegramGatewayTransport`,
        and so on). When no transport is wired for the requested channel,
        the call returns a structured error rather than silently bypassing
        the gateway path.
        """
        channel = str(kwargs.get("channel") or "").strip()
        text = kwargs.get("text") or ""
        channel_id = str(kwargs.get("channel_id") or "")
        reply_to = str(kwargs.get("reply_to") or "")
        action_id = kwargs.get("action_id") or 0
        attachments = kwargs.get("attachments")
        metadata = kwargs.get("metadata")
        router = getattr(self, "channel_router", None)
        if router is None:
            return {"success": False, "error": "channel_router is not initialised"}
        if not channel:
            return {"success": False, "error": "channel is required"}
        self._ensure_channel_transport(channel)
        if not router.has(channel):
            return {
                "success": False,
                "error": f"channel '{channel}' has no registered transport",
            }
        result = router.send(
            channel=channel,
            text=text,
            channel_id=channel_id,
            reply_to=reply_to,
            action_id=action_id,
            attachments=attachments,
            metadata=metadata,
        )
        sink = getattr(self, "channel_observations", None)
        if sink is not None:
            try:
                sink.record_send(
                    channel=channel,
                    channel_id=channel_id,
                    text=text,
                    result=result,
                    reply_to=reply_to,
                )
            except Exception as e:
                log.warn("channel_obs", f"send sink failed: {e}")
        return result

    def _channel_read(self, **kwargs):
        """Public ``channel_read`` tool — reads from router-owned history buffer."""
        from channel_tools import channel_read as _cr, ChannelHistoryBuffer as _Buf
        channel = str(kwargs.get("channel") or "").strip()
        channel_id = str(kwargs.get("channel_id") or "")
        limit = kwargs.get("limit", 20)
        router = getattr(self, "channel_router", None)
        if router is not None:
            result = router.read(channel=channel, channel_id=channel_id, limit=limit)
        else:
            result = _cr(_Buf(), channel=channel, channel_id=channel_id, limit=limit)
        sink = getattr(self, "channel_observations", None)
        if sink is not None:
            try:
                sink.record_read(
                    channel=channel,
                    channel_id=channel_id,
                    result=result,
                    limit=limit,
                )
            except Exception as e:
                log.warn("channel_obs", f"read sink failed: {e}")
        return result

    # ─── GUI-инструменты ───

    def _gui_toast(self, **kwargs):
        """Отправить уведомление в GUI-интерфейс."""
        message = kwargs.get("message", "")
        level = kwargs.get("level", "info")
        if self._gui_events is not None:
            self._gui_events.put({"event": "toast", "data": {"message": message, "level": level}})
            return {"ok": True, "sent": True}
        return {"ok": False, "message": "GUI не активен"}

    def _gui_suggest(self, **kwargs):
        """Предложить пользователю кнопки действий в GUI."""
        actions = kwargs.get("actions", [])
        if isinstance(actions, str):
            try:
                actions = json.loads(actions)
            except (json.JSONDecodeError, TypeError):
                actions = [{"label": actions, "command": actions}]
        if self._gui_events is not None:
            self._gui_events.put({"event": "suggest", "data": {"actions": actions}})
            return {"ok": True, "sent": True}
        return {"ok": False, "message": "GUI не активен"}

    # ─── ask_user: переспрашивание пользователя ───

    def _bind_ask_bus(self, bus):
        self._sse_bus = bus
        self._ask_route = None
        try:
            self._ask_route = bus.route_for_store(self.entity_manager.db.path)
        except Exception:
            log.warn("ask_user", "ask route unavailable")

    def _ask_scope(self):
        bus = getattr(self, "_sse_bus", None)
        route = getattr(self, "_ask_route", None)
        if bus is None or not bus.valid_route(route):
            raise ValueError("ask route unavailable")
        return bus, route

    def ask_user_snapshot(self):
        _, route = self._ask_scope()
        with self._pending_asks_lock:
            pending = []
            for identity, meta in self._pending_ask_metadata.items():
                waiter = self._pending_asks.get(identity)
                if (meta["route"] is route and meta["phase"] == "published"
                        and waiter is meta["waiter"] and not waiter[0].is_set() and not waiter[1]):
                    projection = dict(meta["projection"])
                    projection["options"] = list(projection["options"])
                    pending.append(projection)
            pending.sort(key=lambda item: item["open_seq"])
            return {"event": "ask_user_snapshot", "channel": "user", "version": 2,
                    "watermark": self._ask_revisions.get(route, 0), "pending": pending}

    def _claim_ask_locked(self, request_id, waiter, meta, state, bus, route, response=""):
        """Linearization point; caller holds pending lock and has resolved scope."""
        if (self._pending_asks.get(request_id) is not waiter
                or self._pending_ask_metadata.get(request_id) is not meta
                or meta["route"] is not route
                or meta["phase"] not in ("registering", "published")
                or (meta["phase"] == "registering" and state != "cancelled")):
            return False
        if meta["phase"] == "published":
            from event_bus import ask_close_projection
            revision = self._ask_revisions.get(route, 0) + 1
            projection = ask_close_projection({"event": "ask_user_close", "channel": "user",
                "action_id": meta["projection"]["action_id"], "version": 1,
                "request_id": request_id, "state": state, "revision": revision})
            # Prevalidated; EventBus enqueue cannot fail after partial delivery.
            bus.emit("ask_user_close", {"version": 1, "request_id": request_id, "state": state},
                     channel="user", action_id=projection["action_id"], route=route, revision=revision)
            self._ask_revisions[route] = revision
        meta["phase"] = state
        waiter[1].append(response)
        waiter[0].set()
        return True

    def _ask_user(self, **kwargs):
        """Задать вопрос пользователю и ДОЖДАТЬСЯ ответа.

        Блокирует агентский цикл до получения ответа или timeout.
        Вопрос отправляется через SSEBus (в chat stream) или gui_events (fallback).
        Ответ приходит через POST /api/ask_user/respond.
        """
        question = kwargs.get("question", "")
        if not question:
            return {"success": False, "error": "question обязателен"}

        options = kwargs.get("options")
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except (json.JSONDecodeError, TypeError):
                options = [options]
        default = kwargs.get("default", "")
        timeout = min(int(kwargs.get("timeout", 300)), 86400)  # max 24h

        try:
            bus, route = self._ask_scope()
        except Exception:
            log.warn("ask_user", "ask route unavailable")
            return {"success": False, "error": "Нет активного GUI/чата для ask_user"}

        owner = self.entity_manager
        request_id = uuid.uuid4().hex

        # Создаём Event для блокировки
        event = threading.Event()
        response_box: list = []  # mutable container для ответа

        with self._pending_asks_lock:
            while request_id in self._pending_asks:
                request_id = uuid.uuid4().hex
            waiter = (event, response_box)
            self._pending_asks[request_id] = waiter
            meta = _AskLifecycle(route=route, waiter=waiter, phase="registering",
                                 entity_manager=owner, row_id=0)
            self._pending_ask_metadata[request_id] = meta

        request_entry_id = 0
        try:
            if not owner.has_type("user_requests"):
                from queue_adapter import ReviewQueue
                owner.create_type(
                    type_id=ReviewQueue.USER_REQUESTS_TYPE_ID,
                    title="Запросы к пользователю",
                    description="Очередь вопросов от Koan, ожидающих ответа пользователя",
                    icon="❓",
                    schema=ReviewQueue.USER_REQUESTS_SCHEMA,
                )
            context_bits = []
            if self._current_action_id is not None:
                context_bits.append(f"action_id={self._current_action_id}")
            if options:
                context_bits.append(
                    "options=" + json.dumps(options, ensure_ascii=False)[:400]
                )
            if default:
                context_bits.append(f"default={default}")
            add_result = owner.add_entry(
                "user_requests",
                title=question,
                description=f"[ask_user] {question}",
                data={
                    "source_type": "ask_user",
                    "source_id": 0,
                    "question": question,
                    "status": "pending",
                    "response": "",
                    "context": " | ".join(context_bits),
                    "tool_request_id": request_id,
                },
            )
            request_entry_id = int((add_result.get("entry") or {}).get("id") or 0)
        except Exception:
            log.warn("ask_user", "user_requests add failed")
        if request_entry_id:
            with self._pending_asks_lock:
                meta["row_id"] = request_entry_id
                if self._pending_asks.get(request_id) is waiter:
                    self._pending_ask_entities[request_id] = request_entry_id

        ask_data = {"request_id": request_id, "question": question, "options": options or []}
        if default:
            ask_data["default"] = default
        if "owner_word_required" in kwargs:
            ask_data["owner_word_required"] = kwargs["owner_word_required"]
        sent = False
        try:
            from event_bus import ask_projection
            with self._pending_asks_lock:
                if self._pending_asks.get(request_id) is waiter and not event.is_set() and not response_box:
                    sequence = self._ask_sequences.get(route, 0) + 1
                    revision = self._ask_revisions.get(route, 0) + 1
                    projection = ask_projection(ask_data, self._current_action_id, sequence, revision)
                    bus.emit("ask_user", ask_data, channel="user", action_id=self._current_action_id,
                             persist=False, route=route, open_seq=sequence, revision=revision)
                    self._ask_sequences[route] = sequence
                    self._ask_revisions[route] = revision
                    self._pending_ask_metadata[request_id].update(phase="published", projection=projection)
                    sent = True
        except Exception:
            log.warn("ask_user", "ask publication unavailable")

        publication_failed = False
        if not sent:
            with self._pending_asks_lock:
                if meta["phase"] == "registering":
                    meta["phase"] = "error"
                    publication_failed = True
                req_entry_id = 0
                if publication_failed and self._pending_asks.get(request_id) is waiter:
                    self._pending_asks.pop(request_id, None)
                    self._pending_ask_metadata.pop(request_id, None)
                    req_entry_id = self._pending_ask_entities.pop(request_id, 0)
        if publication_failed:
            if req_entry_id:
                try:
                    owner.update_entry(
                        "user_requests", req_entry_id,
                        data={
                            "status": "error",
                            "closed_reason": "Нет активного GUI/чата для ask_user",
                            "answered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        },
                    )
                except Exception:
                    pass
            return {
                "success": False,
                "error": "Нет активного GUI/чата. Прими решение сам или выведи текст.",
            }

        # Блокируемся до ответа пользователя
        log.action("ask_user", "wait", "waiting for explicit answer")
        try:
            event.wait(timeout=timeout)
            terminal = "timeout"
        except Exception:
            log.warn("ask_user", "ask wait failed")
            terminal = "error"

        with self._pending_asks_lock:
            self._claim_ask_locked(request_id, waiter, meta, terminal, bus, route, default if terminal == "timeout" else "")
            state = meta["phase"]
            req_entry_id = 0
            if self._pending_asks.get(request_id) is waiter:
                self._pending_asks.pop(request_id, None)
                self._pending_ask_metadata.pop(request_id, None)
                req_entry_id = self._pending_ask_entities.pop(request_id, 0)

        if state == "error":
            if req_entry_id:
                try:
                    owner.update_entry("user_requests", req_entry_id,
                        data={"status": "error", "closed_reason": "ask unavailable",
                              "answered_at": time.strftime("%Y-%m-%d %H:%M:%S")})
                except Exception:
                    pass
            return {"success": False, "error": "ask unavailable"}
        if state in ("answered", "cancelled"):
            log.ok("ask_user", "Ответ получен")
            if req_entry_id and state == "answered":
                try:
                    owner.update_entry(
                        "user_requests", req_entry_id,
                        data={
                            "status": "answered",
                            "response": response_box[0],
                            "closed_reason": "Ответ получен через ask_user",
                            "answered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        },
                    )
                except Exception:
                    pass
            return {"success": True, "response": response_box[0]}
        else:
            log.warn("ask_user", "ask timeout")
            if req_entry_id:
                try:
                    owner.update_entry(
                        "user_requests", req_entry_id,
                        data={
                            "status": "timeout",
                            "response": default,
                            "closed_reason": f"Пользователь не ответил за {timeout}с",
                            "answered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        },
                    )
                except Exception:
                    pass
            return {
                "success": False,
                "timeout": True,
                "response": default,
                "message": f"Пользователь не ответил за {timeout}с",
            }

    def respond_to_ask(self, request_id: str, response: str, *, expected_entry_id=None) -> bool:
        """Вызывается из gui_server при получении ответа от пользователя."""
        try:
            bus, route = self._ask_scope()
        except Exception:
            return False
        with self._pending_asks_lock:
            entry = self._pending_asks.get(request_id)
            meta = self._pending_ask_metadata.get(request_id)
            if entry is None or meta is None or meta["phase"] != "published":
                return False
            if expected_entry_id is not None and (
                type(expected_entry_id) is not int or expected_entry_id <= 0
                or meta["row_id"] != expected_entry_id
            ):
                return False
            if not self._claim_ask_locked(request_id, entry, meta, "answered", bus, route, response):
                return False
            req_entry_id = meta["row_id"]
            owner = meta["entity_manager"]
        if req_entry_id:
            try:
                owner.update_entry(
                    "user_requests", req_entry_id,
                    data={
                        "status": "answered",
                        "response": response,
                        "closed_reason": "Ответ получен через user_requests/ask_user UI",
                        "answered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )
            except Exception:
                pass
        return True

    def cancel_all_asks(self):
        """Claim only this store's nonterminal waiters; cancellation is success/empty."""
        try:
            bus, route = self._ask_scope()
        except Exception:
            return
        with self._pending_asks_lock:
            for identity, meta in list(self._pending_ask_metadata.items()):
                waiter = self._pending_asks.get(identity)
                if waiter is not None and self._claim_ask_locked(identity, waiter, meta, "cancelled", bus, route):
                    self._pending_asks.pop(identity, None)
                    self._pending_ask_entities.pop(identity, None)
                    self._pending_ask_metadata.pop(identity, None)

    # ─── Мониторинг активности пользователя ───

    def _activity_summary(self, **kwargs):
        """Сводка активности пользователя."""
        last_n = int(kwargs.get("last_n", 20))
        return self.activity_monitor.get_summary(last_n)

    # ── Credential/Resource tools: see credential_tools.py ──
    # ─── Scheduler (планировщик действий) ───

    def _schedule_create(self, **kwargs):
        """Создать запланированное действие.

        Параметры: name, interval (например '5m', '1h', 'every 30s'),
        action (текст задачи), action_type (task/tool).
        """
        sched = self.scheduler
        if sched is None:
            return {"success": False, "error": "Scheduler не инициализирован"}
        name = kwargs.get("name", "")
        interval = kwargs.get("interval", "")
        action = kwargs.get("action", "")
        if not name or not interval or not action:
            return {"success": False, "error": "Укажите name, interval и action"}
        return sched.create(
            name=name,
            interval=interval,
            action=action,
            action_type=kwargs.get("action_type", "task"),
        )

    def _schedule_list(self, **kwargs):
        """Список запланированных действий. Параметры: нет."""
        sched = self.scheduler
        if sched is None:
            return {"success": False, "error": "Scheduler не инициализирован"}
        return sched.list_actions()

    def _schedule_toggle(self, **kwargs):
        """Включить/выключить запланированное действие. Параметры: id."""
        sched = self.scheduler
        if sched is None:
            return {"success": False, "error": "Scheduler не инициализирован"}
        action_id = kwargs.get("id", "")
        if not action_id:
            return {"success": False, "error": "Укажите id"}
        return sched.toggle(str(action_id))

    def _schedule_delete(self, **kwargs):
        """Удалить запланированное действие. Параметры: id."""
        sched = self.scheduler
        if sched is None:
            return {"success": False, "error": "Scheduler не инициализирован"}
        action_id = kwargs.get("id", "")
        if not action_id:
            return {"success": False, "error": "Укажите id"}
        return sched.delete(str(action_id))

    def _activity_status(self, **kwargs):
        """Статус монитора активности."""
        return self.activity_monitor.get_status()

    def _activity_toggle(self, **kwargs):
        """Вкл/выкл мониторинг активности."""
        enabled = kwargs.get("enabled", "true")
        val = str(enabled).lower() in ("true", "1", "yes", "on")
        self.activity_monitor.enabled = val

    # ─── ToolGuard (защита от зависших инструментов) ───

    def _tool_guard_status(self, **kwargs):
        """Статус ToolGuard: отключённые инструменты, статистика ошибок, таймауты. Параметры: нет."""
        return {"success": True, **self.tool_guard_status()}

    def _tool_guard_reset(self, **kwargs):
        """Сбросить circuit breaker для инструмента. Параметры: tool (имя), all (bool — сбросить все)."""
        self._init_tool_guard()
        if kwargs.get("all"):
            count = len(self._tg_disabled)
            self._tg_disabled.clear()
            self._tg_failures.clear()
            return {"success": True, "message": f"Сброшено {count} отключённых инструментов"}
        tool = kwargs.get("tool", "")
        if not tool:
            return {"success": False, "error": "Укажите tool (имя) или all=true"}
        if tool in self._tg_disabled:
            del self._tg_disabled[tool]
            self._tg_failures[tool] = 0
            return {"success": True, "message": f"Circuit breaker для '{tool}' сброшен"}
        return {"success": False, "error": f"'{tool}' не был отключён"}

    # ─── Лента событий (Feed) ───

    def _feed_read(self, **kwargs):
        """Прочитать записи из ленты событий. Параметры: limit, before_id, tags, hide_noise."""
        limit = min(int(kwargs.get("limit", 20)), 100)
        before_id = kwargs.get("before_id")
        if before_id is not None:
            before_id = int(before_id)
        tags = kwargs.get("tags")
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        hide_noise = kwargs.get("hide_noise", False)
        if isinstance(hide_noise, str):
            hide_noise = hide_noise.lower() in ("true", "1", "yes")

        page = self.feed.get_page(
            before_id=before_id,
            limit=limit,
            tags=tags,
            hide_noise=hide_noise,
        )
        items = page.get("items", [])
        # Compact: strip body to summary for LLM context economy
        compact = []
        for e in items:
            compact.append({
                "id": e.get("id"),
                "time": e.get("time", ""),
                "type": e.get("type", ""),
                "title": e.get("title", ""),
                "summary": e.get("summary_medium", e.get("body", "")[:500]),
                "source": e.get("source", ""),
                "tags": e.get("tags", []),
            })
        return {
            "success": True,
            "entries": compact,
            "count": len(compact),
            "has_more": page.get("has_more", False),
            "total_in_feed": self.feed.count(),
        }

    def _feed_search(self, **kwargs):
        """Поиск по ленте: текст + теги. Параметры: query, tags, limit."""
        query = kwargs.get("query", "")
        if not query:
            return {"success": False, "error": "Укажите query"}
        tags = kwargs.get("tags")
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        limit = min(int(kwargs.get("limit", 20)), 100)
        results = self.feed.search(query, tags=tags, limit=limit)
        compact = []
        for e in results:
            compact.append({
                "id": e.get("id"),
                "time": e.get("time", ""),
                "type": e.get("type", ""),
                "title": e.get("title", ""),
                "summary": e.get("summary_medium", e.get("body", "")[:500]),
                "source": e.get("source", ""),
                "tags": e.get("tags", []),
            })
        return {"success": True, "results": compact, "count": len(compact)}

    def _feed_push(self, **kwargs):
        """Добавить запись в ленту. Параметры: event_type, title, body, source, data, contexts."""
        event_type = kwargs.get("event_type", "")
        title = kwargs.get("title", "")
        if not event_type or not title:
            return {"success": False, "error": "Укажите event_type и title"}
        body = kwargs.get("body", "")
        source = kwargs.get("source", "agent")
        data = kwargs.get("data")
        contexts = kwargs.get("contexts")
        entry = self.feed.push(event_type, title, body=body, source=source,
                               data=data, contexts=contexts)
        return {"success": True, "entry_id": entry.get("id")}

    # ─── Мета-статус Koan ───

    def _koan_status(self, **kwargs):
        """Полный статус Koan: модель, режим, баланс, здоровье, токены, аптайм."""
        result = {"success": True}

        # Текущая модель
        provider = getattr(self, "llm_provider", None)
        if provider:
            result["model"] = getattr(provider, "model", "unknown")
            result["provider_type"] = type(provider).__name__

        # Reflections status
        refl = self.reflections
        if refl:
            result["reflections_enabled"] = getattr(refl, "enabled", False)
            result["reflections_running"] = getattr(refl, "_running", False)
            sm = getattr(refl, "_stack_manager", None)
            if sm:
                result["idle_power"] = sm.idle_power
                result["agent_style"] = sm.agent_style
                result["cycle_counter"] = sm.cycle_counter
                result["copilot_modes"] = sm.copilot_modes

        # Task/review counts
        ts = self.task_stack
        rs = self.review_stack
        if ts:
            result["pending_tasks"] = getattr(ts, "count_pending", lambda: getattr(ts, "pending", 0))()
        if rs:
            result["pending_reviews"] = getattr(rs, "count_pending", lambda: 0)()

        # Token summary
        try:
            from token_tracker import token_tracker
            summary = token_tracker.get_summary()
            result["tokens"] = {
                "total_calls": summary.get("total_calls", 0),
                "total_tokens": summary.get("total_est_tokens", 0),
                "total_cost": summary.get("total_cost_est", 0),
                "last_hour_calls": summary.get("last_hour_calls", 0),
                "last_hour_cost": summary.get("last_hour_cost", 0),
            }
        except Exception:
            pass

        # Feed summary
        result["feed_entries"] = self.feed.count()

        # Uptime (approximate from feed first entry)
        result["plugins_count"] = len(self.plugin_loader.names)
        result["entity_types"] = len(self.entity_manager.get_dynamic_types())

        return result

    def _token_stats(self, **kwargs):
        """Статистика токенов LLM. Параметры: нет."""
        try:
            from token_tracker import token_tracker
            return {"success": True, **token_tracker.get_summary()}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _balance_info(self, **kwargs):
        """Баланс фоновых режимов. Параметры: verbose (bool)."""
        refl = self.reflections
        if not refl:
            return {"success": False, "error": "Reflections engine недоступен"}
        sm = getattr(refl, "_stack_manager", None)
        if not sm:
            return {"success": False, "error": "StackManager недоступен"}

        verbose = kwargs.get("verbose", False)
        if isinstance(verbose, str):
            verbose = verbose.lower() in ("true", "1", "yes")

        stacks = sm.list_stacks()
        modes = []
        for s in stacks:
            mode_info = {
                "mode": s.get("mode", ""),
                "weight": s.get("weight", 0),
                "pending": s.get("pending", 0),
                "runs": s.get("runs", 0),
                "enabled": s.get("enabled", True),
            }
            if verbose:
                mode_info["last_run"] = s.get("last_run", "")
                mode_info["cooldown_until"] = s.get("cooldown_until", "")
            modes.append(mode_info)

        return {
            "success": True,
            "idle_power": sm.idle_power,
            "agent_style": sm.agent_style,
            "cycle_counter": sm.cycle_counter,
            "copilot_modes": sm.copilot_modes,
            "modes": modes,
            "queue_order": sm._queue_order,
        }
