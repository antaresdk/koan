"""
Koan Consciousness API — Фасад.

Центральный модуль управления AI-сознанием системы Koan.
Основной ReAct-цикл (как для GUI-чата, так и для фоновых действий)
работает через единый путь:
    priority_queue → executor.py → agent_executor_v2.AgentExecutor
                                 → llm_call_wrapper.make_gui_llm_fn
                                 → provider.chat(messages, tools)

KoanConsciousness — тонкий фасад вокруг PromptMixin (сборка системного
промпта) и OllamaMixin (вспомогательные /api/generate вызовы: think,
analyze, compile, optimize, планировщик).
"""

import json
from pathlib import Path
from typing import Optional, Dict, Any

from prompts.base import PromptBuilder
from tools import ToolsManager
from memory import Memory
from planner import TaskPlanner
from context import ContextManager
from project_registry import ProjectRegistry
from logger import log, _safe_print

from api.ollama import OllamaMixin
from api.prompt import PromptMixin
from context_processor import ContextProcessor
from skill_manager import SkillManager
from credentials import CredentialStore
from scheduler import ScheduledActionManager
from feature_flags import FeatureFlags
from model_compat import (
    PREFERRED_DEFAULT_OLLAMA_MODEL,
    apply_preferred_default_model,
    ensure_model_profiles,
    remember_model_profile,
    activate_model_profile,
    infer_model_compat,
)
from llm_provider import (
    EMBED_KEY_CLOUD, create_provider, check_cloud_access, cloud_key_service,
    move_open_keys_to_vault, open_key_places, public_profiles,
    resolve_cloud_api_key, set_cloud_key_reader,
)
from vector_store import VectorStore
from error_learner import ErrorLearner
from resource_connector import ResourceConnector
from vision_describer import VisionDescriber
from universal_index import UniversalIndex
from descriptor import DescriptorBuilder
from instruction_index import InstructionIndex
from identity_bus import IdentityBus
from pii_store import PiiStore
from pii_utils import get_or_create_device_key


# Максимальное количество итераций агентского цикла
MAX_AGENT_ITERATIONS = 15

class KoanConsciousness(PromptMixin, OllamaMixin):
    """Основное сознание системы Koan."""

    def _resolve_reflections_vision_provider(self):
        """Late-bind the reflections vision provider after runtime wiring."""
        reflections = getattr(getattr(self, 'tools', None), 'reflections', None)
        getter = getattr(reflections, '_get_vision_provider', None)
        if callable(getter):
            return getter()
        return None

    def __init__(self, config_path: Optional[str] = None, workspace: Optional[str] = None):
        log.action("mind", "Инициализация сознания")
        self._bundled_config_path = (
            Path(config_path) if config_path
            else (Path(__file__).parent.parent / "ollama" / "config.json")
        )
        self._config_path = self._bundled_config_path
        self.config = self._load_config(str(self._bundled_config_path))
        ensure_model_profiles(self.config)

        # Базовые значения до инициализации data_root
        self.base_url = f"http://{self.config['host']}:{self.config['port']}"
        self.model = self.config['model']
        self.model_compat = infer_model_compat(self.model, self.config.get("compat"))

        self.prompts = self._load_prompts()
        log.data("mind", "промпты", ", ".join(self.prompts.keys()) if self.prompts else "нет")

        # Модульный конструктор промптов
        _prompts_dir = Path(__file__).parent.parent / "prompts"
        self.prompt_builder = PromptBuilder(_prompts_dir)
        log.ok("mind", f"PromptBuilder: {len(list(_prompts_dir.glob('*.md')))} секций")

        # Инструменты сознания
        self.tools = ToolsManager(workspace, own_model_usage=True)
        self._model_usage_tracker = self.tools._model_usage_tracker
        log.ok("tools", f"Загружено {len(self.tools._registry)} инструментов")

        # Персистентный конфиг в data/_config (не теряется при ребилде)
        self._bootstrap_runtime_config()
        self._enforce_preferred_default_model(persist=True, rewire=False)
        self.model = self.config['model']
        self.model_compat = infer_model_compat(self.model, self.config.get("compat"))

        # LLM provider (Ollama / OpenAI-compat / cloud)
        managed = getattr(self, "body_image_runtime", None)
        if managed is not None:
            managed.invalidate_provider()
        self.llm_provider = create_provider(self.config)
        self.base_url = getattr(self.llm_provider, 'base_url', f"http://{self.config['host']}:{self.config['port']}")
        log.data("mind", "модель", self.model)
        log.data("mind", "провайдер", self.llm_provider.provider_type)
        log.data("mind", "сервер", self.base_url)

        # Переключаем логи в data_root (переживают ребилд .exe)
        _dr = Path(self.tools.data_root)
        log.set_log_dir(str(_dr / "_logs"))

        # Token tracker — внутренний учёт токенов
        log.ok("tokens", "Token tracker инициализирован")

        # Память, планировщик, контекст — хранилища в data_root (переживают ребилд)
        self.memory = Memory(str(_dr / "_memory"))
        log.ok("memory", f"Хранилище: {self.memory.memory_dir}")
        self.planner = TaskPlanner(self, self.memory)
        log.ok("planner", "Планировщик готов")
        self.context = ContextManager(str(_dr / "_context"))
        log.ok("context", f"Контексты: {self.context.context_dir}")
        self.registry = ProjectRegistry(
            self.tools.projects_dir,
            build_dir=self.tools.build_dir,
            entity_manager=self.tools.entity_manager,
        )
        log.ok("registry", f"Реестр проектов: {self.registry.registry_path}")

        # Регистрируем провайдеры сущностей для навигации
        self.tools.register_entity_providers(
            memory=self.memory,
            context=self.context,
            registry=self.registry
        )

        # Подключаем интроспекцию ко всем подсистемам
        self.tools.introspection.wire(
            tools=self.tools,
            memory=self.memory,
            context=self.context,
            registry=self.registry,
            task_stack=self.tools.task_stack,
            ollama_check=self.is_alive,
            ollama_call=lambda prompt, system=None, think=None: self._call_ollama_silent(
                prompt, system=system, think=think),
        )
        log.ok("introspection", "Интроспекция подключена ко всем подсистемам")

        self._processing_stack = False  # Защита от рекурсии стека задач

        # Скилл-менеджер — динамические паттерны задач (обучаемые)
        self.skill_manager = SkillManager()
        self.skill_manager.wire(entity_manager=self.tools.entity_manager)
        log.ok("skills", f"Скиллов загружено: {self.skill_manager.count()}")

        # Review Manager — placeholder, replaced by ReviewQueue after wire()
        self.review_manager = None

        # Credential Store — зашифрованное хранилище паролей/токенов (п.3.2)
        self.credential_store = CredentialStore(str(_dr))
        set_cloud_key_reader(self.credential_store.resolve_ref)
        self._move_open_cloud_keys()
        svc_count = self.credential_store.list_services().get('count', 0)
        log.ok("credentials", f"Credential Store подключён ({svc_count} сервисов)")

        # PII store — raw values live outside entity_store with TTL.
        self.pii_store = PiiStore(str(_dr))
        self.device_hmac_key = get_or_create_device_key(
            credential_store=self.credential_store,
        )
        self.tools.pii_store = self.pii_store
        self.tools.device_hmac_key = self.device_hmac_key
        log.ok("pii", f"PiiStore подключён ({self.pii_store.record_count()} записей)")

        self.identity_bus = IdentityBus.instance()
        log.ok("identity_bus", "IdentityBus подключён")
        try:
            from activity.attribution import subscribe_person_attribution
            from ugvl.person_resolver import subscribe_identifier_sighting_attribution
            from ugvl.person_resolver import PersonResolver

            self._participant_attribution_unsub = subscribe_person_attribution(
                self.identity_bus,
                self.tools.entity_manager,
            )
            self._identifier_attribution_unsub = subscribe_identifier_sighting_attribution(
                self.identity_bus,
                self.tools.entity_manager,
            )
            self.person_resolver = PersonResolver(
                entity_manager=self.tools.entity_manager,
                identity_bus=self.identity_bus,
                pii_store_ro=self.pii_store,
                device_key=self.device_hmac_key,
            )
            self.tools.person_resolver = self.person_resolver
        except Exception as exc:
            self._participant_attribution_unsub = None
            self._identifier_attribution_unsub = None
            self.person_resolver = None
            self.tools.person_resolver = None
            log.warn("identity_bus", f"participant attribution subscribe failed: {exc}")

        # Feature flags — persistent boolean-переключатели для миграций
        # (см. docs/strategy/MIGRATION_PLAN_D_CHAT_UNIFIED.md, этап 0)
        self.feature_flags = FeatureFlags(str(_dr))
        _flag_count = len(self.feature_flags.all())
        log.ok("feature_flags", f"Feature flags подключены ({_flag_count} установлено)")

        # Scheduler — планировщик cron-подобных действий (п.3.3)
        self.scheduler = ScheduledActionManager(str(_dr))
        log.ok("scheduler", f"Scheduler подключён ({self.scheduler.list_actions().get('count', 0)} действий)")

        # Контекст-процессор — LLM-суммаризация контекстов (п.1.5)
        self.context_processor = ContextProcessor(str(_dr))
        self.context_processor.wire(
            ollama_url=self.base_url,
            model=self.model,
            options=self.config.get("options", {}),
            interrupt_fn=lambda: self.tools.reflections._interrupted(),
            llm_provider=self.llm_provider,
        )
        log.ok("ctx_proc", f"ContextProcessor подключён (очередь: {self.context_processor.pending_count()})")

        # VectorStore — семантическая память (RAG) (п.2.1)
        self.vector_store = VectorStore(str(_dr))
        try:
            self.vector_store.wire(
                **self._embed_wire_kwargs()
            )
            log.ok("vector", f"VectorStore подключён (docs={self.vector_store.get_stats().get('total_documents', 0)})")
        except Exception as e:
            log.warn("vector", f"VectorStore недоступен: {e}")

        # ErrorLearner — обучение на ошибках tool calling (п.2.5)
        self.error_learner = ErrorLearner(entity_manager=self.tools.entity_manager)
        self.error_learner.wire(
            entity_manager=self.tools.entity_manager,
            vector_store=self.vector_store,
        )
        self.prompt_builder.wire_error_learner(self.error_learner)
        log.ok("error_learner", "ErrorLearner подключён")

        # VisionDescriber — универсальная система описания изображений
        self.vision_describer = VisionDescriber(
            get_vision_provider=self._resolve_reflections_vision_provider,
            get_settings=lambda: self.config,
            data_root=_dr,
        )
        log.ok("vision", "VisionDescriber подключён")

        # SmartLook — единый фасад для всех визуальных задач (look tool)
        try:
            from smart_look import SmartLook
            self.smart_look = SmartLook(
                data_root=str(_dr),
                vision_describer=self.vision_describer,
                tools_manager=self.tools,
            )
            log.ok("vision", "SmartLook подключён")
        except Exception as _e:
            self.smart_look = None
            log.warn("vision", f"SmartLook init failed: {_e}")

        # ResourceConnector — стандартизированный коннектор к ресурсам пользователя
        self.resource_connector = ResourceConnector(
            entity_manager=self.tools.entity_manager,
            tools_manager=self.tools,
            data_root=str(_dr),
            get_vision_provider=self._resolve_reflections_vision_provider,  # type: ignore[arg-type]
            vision_describer=self.vision_describer,
        )
        log.ok("resources", "ResourceConnector подключён")

        # ── DI: подключить все late-bound компоненты к ToolsManager ──
        self.tools.wire(
            credential_store=self.credential_store,  # type: ignore[arg-type]
            resource_connector=self.resource_connector,
            vision_describer=self.vision_describer,
            smart_look=self.smart_look,
            feature_flags=self.feature_flags,
            scheduler=self.scheduler,  # type: ignore[arg-type]
            skill_manager=self.skill_manager,  # type: ignore[arg-type]
            error_learner=self.error_learner,  # type: ignore[arg-type]
            context_processor=self.context_processor,  # type: ignore[arg-type]
            vector_store=self.vector_store,  # type: ignore[arg-type]
            llm_provider=self.llm_provider,  # type: ignore[arg-type]
            model_compat=self.model_compat,
        )

        # ── Architecture: UniversalIndex (Stage B3) ──
        # Wraps VectorStore internals with hash-based incremental indexing
        try:
            _db = self.tools.entity_manager.db
            _embedder = getattr(self.vector_store, '_embedder', None)
            _vindex = getattr(self.vector_store, '_index', None)
            if _embedder and _vindex:
                self.universal_index = UniversalIndex(_db, _embedder, _vindex)
                self.descriptor_builder = DescriptorBuilder()
                log.ok("index", "UniversalIndex подключён (hash-based incremental)")
            else:
                self.universal_index = None
                self.descriptor_builder = None
                log.warn("index", "UniversalIndex: VectorStore не готов")
        except Exception as e:
            self.universal_index = None
            self.descriptor_builder = None
            log.warn("index", f"UniversalIndex: {e}")

        # ── InstructionIndex: RAG-driven prompt section selection ──
        self.instruction_index = InstructionIndex(self.universal_index)
        try:
            from tools.tool_schemas import TOOL_SCHEMAS
            _plugin_loader = getattr(self.tools, 'plugin_loader', None)
            _entity_reg = getattr(self.tools.entity_manager, '_registry', None)
            _ii_stats = self.instruction_index.index_all(
                prompt_builder=self.prompt_builder,
                plugin_loader=_plugin_loader,
                tool_schemas=TOOL_SCHEMAS,
                entity_registry=_entity_reg,
            )
            self.prompt_builder.wire_instruction_index(self.instruction_index)
            log.ok("index", f"InstructionIndex: {_ii_stats.get('total', 0)} карт "
                   f"(rules={_ii_stats.get('rules', 0)}, "
                   f"tools={_ii_stats.get('tools', 0)}, "
                   f"plugins={_ii_stats.get('plugins', 0)})")
        except Exception as e:
            log.warn("index", f"InstructionIndex: {e}")

        # Подключить InstructionIndex в ToolsManager — чтобы plugin_create/edit/remove/reset
        # автоматически переиндексировали плагины в RAG.
        try:
            self.tools.wire(instruction_index=self.instruction_index)
        except Exception as e:
            log.warn("index", f"tools.wire(instruction_index): {e}")

        # Размышления: подключаем к Ollama + EntityManager + Queue (SQLite) + Tools
        self.tools.reflections.wire(**self._reflections_wire_kwargs())
        try:
            self.tools.action_runner.set_model_resolver(self._resolve_action_model)
        except Exception as e:
            log.warn("mind", f"action_runner.set_model_resolver: {e}")
        self.vision_describer.wire(
            get_vision_provider=self._resolve_reflections_vision_provider,
        )
        self.resource_connector.wire(
            get_vision_provider=self._resolve_reflections_vision_provider,
            vision_describer=self.vision_describer,
            gateway=getattr(self.tools, "graph_gateway", None),
        )
        # Sync queue references (QueueAdapter/ReviewQueue created during wire)
        self.tools.sync_queues()
        # Sync review_manager reference back (may have been replaced by ReviewQueue)
        self.review_manager = self.tools.review_manager
        # Pool provider → балансировщик (после того как _balancer создан в wire)
        self._bind_pool_runtime()
        log.ok("reflections", "Размышления подключены к сознанию")

        if self._enforce_preferred_default_model(persist=True, rewire=True):
            log.ok("mind", f"Дефолтная модель после wire: {self.model}")

        # Нормализуем и сохраняем профили модели после полного старта
        self._save_config()

        log.separator()

    def _enforce_preferred_default_model(self, *, persist: bool = True, rewire: bool = False) -> bool:
        """Перевести gpt-oss:20b → qwen3.5:9b в конфиге, balancer и контурах."""
        try:
            reflections = getattr(self.tools, "reflections", None)
            changed = apply_preferred_default_model(
                self.config,
                reflections=reflections,
                data_root=getattr(self.tools, "data_root", None),
            )
            if not changed:
                return False
            self.model = self.config.get("model", self.model)
            self.model_compat = infer_model_compat(self.model, self.config.get("compat"))
            if persist:
                self._save_config()
            if rewire:
                self._rewire_llm_clients()
            return True
        except Exception as e:
            log.warn("mind", f"enforce preferred default model: {e}")
            return False

    def _bootstrap_runtime_config(self):
        """Загрузить/создать персистентный конфиг в data/_config."""
        try:
            runtime_cfg = Path(self.tools.data_root) / "_config" / "ollama_config.json"
            runtime_cfg.parent.mkdir(parents=True, exist_ok=True)

            if runtime_cfg.exists():
                loaded = self._load_config(str(runtime_cfg))
                ensure_model_profiles(loaded)
                self.config = loaded
                # ── Защита от программного дрифта модели ──
                pinned = self.config.get("pinned_model")
                current = self.config.get("model", "")
                if pinned and current != pinned:
                    log.warn("mind",
                        f"Модель дрифтнула: config={current}, pinned={pinned} → восстановлена")
                    self.config["model"] = pinned
                    self.config["active_profile"] = pinned
                    runtime_cfg.write_text(
                        json.dumps(self.config, ensure_ascii=False, indent=2),
                        encoding="utf-8")
            else:
                ensure_model_profiles(self.config)
                remember_model_profile(
                    self.config,
                    model=self.config.get("model", ""),
                    options=self.config.get("options", {}),
                    compat=self.config.get("compat"),
                )
                # Первый запуск — сохраняем текущую модель как pinned
                self.config["pinned_model"] = self.config.get("model", "")
                runtime_cfg.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")

            self._config_path = runtime_cfg
        except Exception as e:
            log.warn("mind", f"Не удалось инициализировать runtime-конфиг: {e}")

        # Применить STT-настройки в env, чтобы их подхватил venv-сайдкар
        # транскрипции (faster-whisper). Это не LLM-параметры — отдельный канал.
        try:
            import os as _os
            stt_model = self.config.get("stt_model", "small") or "small"
            stt_lang = self.config.get("stt_language", "ru") or "ru"
            _os.environ["KOAN_STT_MODEL"] = str(stt_model)
            _os.environ["KOAN_STT_LANGUAGE"] = str(stt_lang)
        except Exception as e:
            log.warn("mind", f"STT env init failed: {e}")

    def _save_config(self):
        """Сохранить текущий конфиг (в data/_config при наличии)."""
        try:
            ensure_model_profiles(self.config)
            remember_model_profile(
                self.config,
                model=self.config.get("model", ""),
                options=self.config.get("options", {}),
                compat=self.config.get("compat"),
            )
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            self._config_path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            log.warn("mind", f"Не удалось сохранить конфиг: {e}")

    def _embed_wire_kwargs(self) -> dict:
        """Kwargs для VectorStore.wire() — единая точка правды для embedding.

        Embedding работает НЕЗАВИСИМО от основного LLM-провайдера.
        По умолчанию — Ollama (nomic-embed-text на localhost).
        Настраивается через GUI: Настройки → Vector Store.
        """
        ollama_url = f"http://{self.config.get('host', 'localhost')}:{self.config.get('port', 11434)}"
        return dict(
            ollama_url=ollama_url,
            embed_model=self.config.get("embed_model", "nomic-embed-text"),
            embed_provider=self.config.get("embed_provider", "ollama"),
            embed_base_url=self.config.get("embed_base_url", ""),
            embed_api_key=resolve_cloud_api_key(
                EMBED_KEY_CLOUD, self.config.get("embed_api_key", "")),
            entity_manager=self.tools.entity_manager,
            hybrid_config=self.config.get("hybrid_search", None),
            rag_autoindex=self.config.get("rag_autoindex", None),
        )

    def activate_chat_provider(self) -> bool:
        """Activate chat-specific LLM provider if configured in mode_models.

        Checks mode_models['chat'] — if a profile is assigned, switches
        self.model / self.llm_provider / self.model_compat temporarily.
        Also handles pool: prefix in the default model (round-robin resolution).
        Call restore_chat_provider() when done.

        Returns True if provider was switched.
        """
        # Guard: already activated — no-op (prevents double-switch)
        if getattr(self, '_saved_chat_provider', None):
            return False
        try:
            r = getattr(self.tools, 'reflections', None)
            if not r:
                return False
            # Φ6: per-mode → group → global (default model = config['model']).
            default_model = self.config.get("model", "")
            profile_key = r._balancer.resolve_model(
                "chat", global_default="")
            if not profile_key:
                # Нет per-mode/group override — пул в дефолте?
                if default_model.startswith("pool:"):
                    profile_key = default_model
                else:
                    return False

            # Resolve pool if needed
            pool_name = None
            if profile_key.startswith("pool:"):
                pool_name = profile_key[5:]
                resolved = r._balancer.resolve_pool_model(pool_name)
                if not resolved:
                    return False
                profile_key, _ = resolved
                r._balancer.save()

            # Skip if same as default
            if profile_key == self.config.get("active_profile", ""):
                return False

            entry = r._get_or_create_provider(profile_key)
            if not entry:
                return False

            prov, model_name, compat, prof_options = entry

            # Save current state
            self._saved_chat_provider = (
                self.llm_provider, self.model, self.model_compat,
                self.config.get("options", {}),
            )
            self._active_pool_name = pool_name  # for rotate_pool_provider
            self._active_pool_profile = profile_key  # for rate-limit tracking

            # Switch
            managed = getattr(self, "body_image_runtime", None)
            if managed is not None:
                managed.invalidate_provider()
            self.llm_provider = prov
            self.model = model_name
            self.model_compat = compat
            if prof_options:
                self.config["options"] = prof_options

            # Pool mode: provider fails fast on 429 (no retries)
            prov.pool_mode = True

            from logger import log
            log.data("consciousness", "chat_provider",
                     f"Chat → {model_name} ({prov.provider_type})")
            return True
        except Exception as e:
            from logger import log
            log.warn("consciousness", f"activate_chat_provider error: {e}")
            return False

    def restore_chat_provider(self):
        """Restore default LLM provider after chat-specific execution."""
        saved = getattr(self, '_saved_chat_provider', None)
        if not saved:
            return
        managed = getattr(self, "body_image_runtime", None)
        if managed is not None:
            managed.invalidate_provider()
        self.llm_provider, self.model, self.model_compat, saved_options = saved
        self.config["options"] = saved_options
        self._saved_chat_provider = None
        self._active_pool_name = None

    def rotate_pool_provider(self) -> bool:
        """Switch to next model in pool after rate limit.

        Marks the current model as rate-limited (60s cooldown),
        then picks the next available model from the pool.
        Returns True if successfully rotated to a DIFFERENT model,
        False if no pool, exhausted, or all models rate-limited.
        """
        pool_name = getattr(self, '_active_pool_name', None)
        if not pool_name:
            return False

        try:
            r = getattr(self.tools, 'reflections', None)
            if not r:
                return False

            # Mark current model as rate-limited
            current_profile = getattr(self, '_active_pool_profile', None)
            if current_profile:
                r._balancer.mark_pool_model_rate_limited(
                    current_profile, cooldown=60.0)

            # Resolve next model, skipping rate-limited ones
            resolved = r._balancer.resolve_pool_model(
                pool_name, skip_rate_limited=True)
            if not resolved:
                return False

            profile_key, _ = resolved
            entry = r._get_or_create_provider(profile_key)
            if not entry:
                return False

            prov, model_name, compat, prof_options = entry

            r._balancer.save()
            managed = getattr(self, "body_image_runtime", None)
            if managed is not None:
                managed.invalidate_provider()
            self.llm_provider = prov
            self.model = model_name
            self.model_compat = compat
            self._active_pool_profile = profile_key
            if prof_options:
                self.config["options"] = prof_options

            # Pool mode: provider fails fast on 429
            prov.pool_mode = True

            from logger import log
            log.data("consciousness", "pool_rotate",
                     f"Pool rotate → {model_name} ({prov.provider_type})")
            return True
        except Exception as e:
            from logger import log
            log.warn("consciousness", f"rotate_pool_provider error: {e}")
            return False

    def _reflections_wire_kwargs(self) -> dict:
        """Общие kwargs для reflections.wire() — единая точка правды."""
        return dict(
            ollama_url=self.base_url,
            model=self.model,
            options=self.config.get("options", {}),
            compat=self.model_compat,
            entity_manager=self.tools.entity_manager,
            tools_manager=self.tools,
            context_fn=lambda: self.context.get_focus().get("prompt_label", ""),
            activity_monitor=self.tools.activity_monitor,
            review_manager=self.review_manager,
            skill_manager=self.skill_manager,
            context_processor=self.context_processor,
            feed=self.tools.feed,
            llm_provider=self.llm_provider,
            config=self.config,
            scheduler=self.scheduler,
            prompt_builder=self.prompt_builder,
            entity_executor=getattr(self.tools, 'entity_executor', None),
            instruction_index=getattr(self, 'instruction_index', None),
            feature_flags=self.feature_flags,
        )

    def _resolve_action_model(self, *, mode: str, source: str = "",
                              explicit_model: str = "") -> str:
        """Единая точка правды для llm_actions.model."""
        explicit = str(explicit_model or "").strip()
        if explicit:
            return explicit
        if mode == "chat":
            return str(getattr(self, "model", "") or self.config.get("model", "")).strip()
        refl = getattr(self.tools, "reflections", None)
        if refl is not None and hasattr(refl, "resolve_action_model"):
            try:
                return str(refl.resolve_action_model(mode)).strip()
            except Exception as e:
                log.warn("mind", f"_resolve_action_model[{mode}]: {e}")
        return str(getattr(self, "model", "") or self.config.get("model", "")).strip()

    def _bind_pool_runtime(self):
        """Привязать PoolProvider (если используется) к балансировщику.

        Вызывается после `reflections.wire()` — в этот момент `_balancer`
        и `_get_or_create_provider` уже доступны. Безопасно вызывать
        повторно при _rewire_llm_clients.
        """
        prov = getattr(self, "llm_provider", None)
        if not prov or getattr(prov, "provider_type", "") != "pool":
            return
        r = getattr(self.tools, "reflections", None)
        if not r:
            return
        try:
            balancer = r._balancer
            prov.bind(
                resolver=lambda pool_name: balancer.resolve_pool_model(
                    pool_name, skip_rate_limited=True),
                factory=r._get_or_create_provider,
            )
        except Exception as e:
            log.warn("consciousness", f"_bind_pool_runtime: {e}")

    def _rewire_llm_clients(self):
        """Переинициализировать подсистемы, зависящие от model/options/compat."""
        # Пересоздаём LLM-провайдер
        managed = getattr(self, "body_image_runtime", None)
        if managed is not None:
            managed.invalidate_provider()
        self.llm_provider = create_provider(self.config)
        self.base_url = getattr(self.llm_provider, 'base_url', f"http://{self.config['host']}:{self.config['port']}")

        if hasattr(self, "context_processor") and self.context_processor:
            self.context_processor.wire(
                ollama_url=self.base_url,
                model=self.model,
                options=self.config.get("options", {}),
                interrupt_fn=lambda: self.tools.reflections._interrupted(),
                llm_provider=self.llm_provider,
            )
        if hasattr(self, "tools") and getattr(self.tools, "reflections", None):
            self.tools.reflections.wire(**self._reflections_wire_kwargs())
            self.tools.sync_queues()
            self.review_manager = self.tools.review_manager
            # Pool provider → новый балансировщик (после повторного wire)
            self._bind_pool_runtime()
        # VectorStore: обновляем конфиг эмбеддингов
        if hasattr(self, "vector_store") and self.vector_store:
            try:
                self.vector_store.wire(**self._embed_wire_kwargs())
            except Exception:
                pass

        # Обновляем ссылки на провайдер и compat в tools (Vision п.2.4)
        if hasattr(self, "tools"):
            self.tools.llm_provider = self.llm_provider
            self.tools.model_compat = self.model_compat

    def _is_free_model(self, profile_key: str) -> bool:
        """Проверить, является ли профиль бесплатной моделью или free-пулом."""
        if profile_key.startswith("pool:"):
            pool_name = profile_key[5:]
            r = getattr(self.tools, 'reflections', None) if hasattr(self, 'tools') else None
            if r:
                pool = r._balancer.model_pools.get(pool_name, {})
                models = pool.get("models", [])
                profiles = self.config.get("model_profiles", {})
                return all(
                    profiles.get(m, {}).get("model", m).endswith(":free")
                    for m in models
                ) if models else False
            return False
        profiles = self.config.get("model_profiles", {})
        prof = profiles.get(profile_key, {})
        model_id = prof.get("model", profile_key)
        return model_id.endswith(":free")

    def _describe_model_switch(self, current: str, target: str) -> dict:
        """Описание перехода для GUI-подтверждения."""
        profiles = self.config.get("model_profiles", {})
        target_prof = profiles.get(target, {})
        target_model = target_prof.get("model", target)
        is_paid = not self._is_free_model(target) and not target.startswith("pool:")
        if is_paid and (current.startswith("pool:") or self._is_free_model(current)):
            return {
                "target_label": target_model,
                "message": f"⚠️ Переход с бесплатной на платную модель: {target_model}",
            }
        return {
            "target_label": target_model,
            "message": f"Переключить модель на {target_model}?",
        }

    def switch_model(self, target: str, force: bool = False) -> Dict[str, Any]:
        """Переключить модель/профиль и переинициализировать LLM-подсистемы.

        Args:
            target: Имя профиля/модели для переключения.
            force: Пропустить подтверждение (True = пользователь подтвердил в GUI).
        """
        target = (target or "").strip()
        if not target:
            return {"success": False, "error": "empty target"}

        current = self.config.get("model", "")

        # ── Защита: требуем подтверждение при любом изменении модели ──
        if not force and target != current:
            # Определяем тип перехода для UI
            warning = self._describe_model_switch(current, target)
            return {
                "success": False,
                "requires_confirmation": True,
                "current_model": current,
                "target_model": warning["target_label"],
                "target_profile": target,
                "warning": warning["message"],
            }

        # Сохраняем текущий профиль перед переключением
        remember_model_profile(
            self.config,
            model=self.model,
            options=self.config.get("options", {}),
            compat=self.model_compat,
        )

        active_profile = activate_model_profile(self.config, target)
        self.model = self.config.get("model", target)
        self.model_compat = infer_model_compat(self.model, self.config.get("compat"))

        self._rewire_llm_clients()
        # Фиксируем выбор: pinned_model защищает от программного дрифта
        self.config["pinned_model"] = self.config.get("model", target)
        self._save_config()
        log.ok("consciousness",
            f"switch_model → {self.model} (pinned, force={force})")

        # ── Сбросить mode_models при смене модели ──
        # Когда пользователь явно переключает модель, фоновые режимы
        # с конкретными профилями должны сброситься на новый дефолт.
        # Но привязки к пулам (pool:*) сохраняются — они не зависят от модели.
        reflections = getattr(self.tools, "reflections", None) if hasattr(self, "tools") else None
        pool_preserved = {}
        if reflections:
            old_mm = reflections.mode_models
            # Сохраняем привязки к пулам — они валидны независимо от модели
            pool_preserved = {k: v for k, v in old_mm.items()
                              if v.startswith("pool:")}
            cleared = {k: v for k, v in old_mm.items()
                       if not v.startswith("pool:")}
            if cleared:
                log.ok("consciousness",
                       f"switch_model → сброс {len(cleared)} профильных mode_models, "
                       f"сохранено {len(pool_preserved)} pool-привязок")
            reflections._balancer.mode_models_locked = False
            reflections.set_mode_models(pool_preserved, force=True)

        return {
            "success": True,
            "active_profile": self.config.get("active_profile"),
            "model": self.model,
            "provider": self.llm_provider.provider_type,
            "provider_info": self.llm_provider.describe(),
            "base_url": self.base_url,
            "options": self.config.get("options", {}),
            "compat": self.model_compat,
            "profile": active_profile,
            "mode_models_reset": True,
            "pool_preserved": list(pool_preserved.keys()) if pool_preserved else [],
        }

    def get_model_profiles(self) -> Dict[str, Any]:
        """Вернуть активный профиль и список сохранённых профилей."""
        ensure_model_profiles(self.config)
        return {
            "active_profile": self.config.get("active_profile"),
            "model": self.model,
            "provider": self.llm_provider.provider_type,
            "provider_info": self.llm_provider.describe(),
            "base_url": self.base_url,
            "options": self.config.get("options", {}),
            "compat": self.model_compat,
            "profiles": public_profiles(self.config.get("model_profiles", {})),
        }

    def _move_open_cloud_keys(self):
        """Открытые ключи старых профилей — в хранилище. В журнал идут только имена."""
        def write(service: str, value: str) -> bool:
            return self.credential_store.put_system_secret(
                service, value, notes="API key moved from ollama_config.json",
                require_encryption=True,
            ).get("success", False)

        try:
            result = move_open_keys_to_vault(
                self.config, self.credential_store.resolve_ref, write)
        except Exception as e:
            log.warn("credentials", f"Перенос ключей не выполнен: {type(e).__name__}")
            return
        if result["moved"]:
            self._save_config()
            log.ok("credentials", f"Ключи перенесены в хранилище: {', '.join(result['moved'])}")
        if result["kept"]:
            log.warn("credentials", f"Ключи остались в конфиге: {', '.join(result['kept'])}")

    def check_cloud(self, cloud_name: str, api_key: str = "") -> Dict[str, Any]:
        """Проверить доступность облачного провайдера."""
        return check_cloud_access(cloud_name, api_key)

    def add_cloud_profile(self, name: str, model: str, cloud_name: str,
                          api_key: str = "", cloud_base_url: str = "",
                          folder_id: str = "",
                          options: Optional[Dict] = None) -> Dict[str, Any]:
        """Добавить профиль облачной модели.

        Ключ уходит в хранилище классом `koan.*`, в конфиге остаётся пусто:
        конфиг читается GUI, входит в выгрузку диагностики и лежит открыто.
        Новый ключ заменяет прежний для всего облака: старое значение в другом
        профиле иначе выиграло бы у него при чтении.
        """
        profile_key = name or model
        if api_key:
            saved = self.credential_store.put_system_secret(
                cloud_key_service(cloud_name), api_key,
                notes=f"API key for cloud LLM provider {cloud_name}",
                require_encryption=True)
            if not saved.get("success"):
                return {"success": False, "error": f"Ключ не сохранён: {saved.get('error')}"}
            for cloud, holder, field in open_key_places(self.config):
                if cloud == cloud_name.lower().strip():
                    holder[field] = ""
        profile = {
            "model": model,
            "provider": "openai_compat",
            "cloud_name": cloud_name,
            "cloud_base_url": cloud_base_url,
            "api_key": "",
            "folder_id": folder_id,
            "options": options or {},
            "compat": infer_model_compat(model),
            "updated_at": __import__('datetime').datetime.utcnow().isoformat(timespec='seconds') + 'Z',
        }
        ensure_model_profiles(self.config)
        self.config["model_profiles"][profile_key] = profile
        self._save_config()
        return {"success": True, "profile": profile_key, "data": profile}

    def _load_config(self, config_path: Optional[str]) -> Dict[str, Any]:
        """Загрузка конфигурации Ollama."""
        if config_path is None:
            config_path = Path(__file__).parent.parent / "ollama" / "config.json"

        try:
            with open(config_path, 'r', encoding='utf-8-sig') as f:  # type: ignore[arg-type]
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError) as e:
            log.warn("mind", f"Конфиг не найден/повреждён ({e}), использую умолчания")
            return {
                "host": "localhost",
                "port": 11434,
                "model": PREFERRED_DEFAULT_OLLAMA_MODEL,
                "options": {"num_ctx": 32768, "num_gpu": 99, "temperature": 0.15},
                "response_language": "Russian"
            }

    def _load_prompts(self) -> Dict[str, str]:
        """Загрузка системных промптов."""
        prompts_dir = Path(__file__).parent.parent / "prompts"
        prompts = {}

        for prompt_file in prompts_dir.glob("*.md"):
            prompts[prompt_file.stem] = prompt_file.read_text(encoding='utf-8')

        return prompts

    # ─── Публичное API (делегирует в миксины) ───

    def compile(self, source_code: str) -> Dict[str, Any]:
        """Компиляция кода на языке Koan."""
        log.action("mind", "Компиляция", f"{len(source_code)} символов")
        system_prompt = self.prompts.get("compiler", "")
        result = self._call_ollama(source_code, system=system_prompt)
        if result is None:
            return {"success": False, "error": "Нет соединения с Ollama"}

        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return {"success": False, "error": "Invalid compiler response", "raw": result}

    def optimize(self, ast: Dict[str, Any], level: str = "O2") -> Dict[str, Any]:
        """Оптимизация AST."""
        log.action("mind", f"Оптимизация (уровень {level})")
        system_prompt = self.prompts.get("optimizer", "")
        payload = json.dumps({"ast": ast, "level": level})
        result = self._call_ollama(payload, system=system_prompt)
        if result is None:
            return {"success": False, "error": "Нет соединения с Ollama"}

        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return {"success": False, "error": "Invalid optimizer response", "raw": result}

    def analyze(self, source_code: str) -> Dict[str, Any]:
        """Анализ кода."""
        log.action("mind", "Анализ кода", f"{len(source_code)} символов")
        system_prompt = self.prompts.get("analyzer", "")
        result = self._call_ollama(source_code, system=system_prompt)
        if result is None:
            return {"success": False, "error": "Нет соединения с Ollama"}

        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return {"success": False, "error": "Invalid analyzer response", "raw": result}

    def think(self, query: str, stream: bool = True) -> str:
        """Свободное мышление — общий запрос к сознанию."""
        log.action("mind", "Мышление", query[:60])
        # Инжектим контекст если есть фокус
        context_block = self.context.get_context_for_prompt()
        system = context_block if context_block else None
        if context_block:
            log.data("context", "инжект", f"{len(context_block)} символов контекста")

        self.context.add_to_history("user", query)
        response = self._call_ollama(query, system=system, stream=stream)
        if response is None:
            response = "Ошибка: нет соединения с Ollama."
        self.context.add_to_history("koan", response)
        log.ok("context", "История обновлена")
        return response

    def use_tool(self, tool_name: str, **kwargs) -> Dict[str, Any]:
        """Использовать инструмент напрямую."""
        return self.tools.call(tool_name, **kwargs)

    def get_control_runtime(self):
        """Вернуть singleton ControlRuntime (CC-A) или None при kill-switch.

        Прокси к reflections._init_control_runtime() — single source of truth.
        """
        r = getattr(self.tools, "reflections", None) if hasattr(self, "tools") else None
        if r is None:
            return None
        getter = getattr(r, "get_control_runtime", None)
        return getter() if callable(getter) else None

    # ─── is_alive остаётся в фасаде (используется в __init__ wire) ───

    _alive_cache: bool = False
    _alive_cache_ts: float = 0.0
    _ALIVE_TTL: float = 120.0  # секунды — не пинговать API чаще

    def is_alive(self) -> bool:
        """Проверка доступности сознания (через LLM-провайдер, с TTL-кэшем)."""
        import time as _time
        now = _time.monotonic()
        if now - self._alive_cache_ts < self._ALIVE_TTL:
            return self._alive_cache

        log.action("mind", "Проверка связи", self.base_url)
        try:
            alive = self.llm_provider.is_alive()
            if alive:
                log.ok("mind", "Сознание доступно")
            else:
                log.error("mind", f"LLM-провайдер недоступен ({self.llm_provider.provider_type})")
            self._alive_cache = alive
            self._alive_cache_ts = now
            return alive
        except Exception as e:
            log.error("mind", f"Нет соединения с LLM: {e}")
            self._alive_cache = False
            self._alive_cache_ts = now
            return False


# Singleton экземпляр сознания
_consciousness: Optional['KoanConsciousness'] = None


def get_consciousness() -> 'KoanConsciousness':
    """Получить экземпляр сознания."""
    global _consciousness
    if _consciousness is None:
        _consciousness = KoanConsciousness()
    return _consciousness


if __name__ == "__main__":
    # Тестовый запуск
    mind = KoanConsciousness()

    if mind.is_alive():
        _safe_print("✓ Сознание Koan активно")
        _safe_print(f"  Модель: {mind.model}")
        _safe_print(f"  Сервер: {mind.base_url}")
    else:
        _safe_print("✗ Сознание недоступно. Запустите Ollama:")
        _safe_print("  ollama serve")
        _safe_print("  ollama pull qwen3.5:9b  # рекомендуемая модель (она же vision)")
