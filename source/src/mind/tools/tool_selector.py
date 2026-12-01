"""
Koan Tool Selector — smart tool selection for LLM context.

Given a task description and mode, selects relevant tools
from 200+ available. Used to include only relevant JSON
tool schemas in copilot queue context (for external LLMs).

Architecture: 3-layer hybrid selection
──────────────────────────────────────
Layer 1 — CORE:     Always-included essentials (~8 tools)
Layer 2 — MODE:     Mode-specific tools (chat/task/reflect/review/digest/learn)
Layer 3 — KEYWORD:  Bilingual keyword→tool-group matching (deterministic, fast)
Layer 4 — SEMANTIC: Vector similarity via VectorStore recall() (optional)

Fallback: if vector store unavailable → keyword-only.
If total < MIN_TOOLS → add default general set.

Usage:
    selector = ToolSelector()
    selector.wire(tools_manager=tm, vector_store=vs)
    schemas = selector.get_schemas("проверь почту", mode="chat")
"""

from __future__ import annotations

import re
import threading
import time
from typing import List, Set, Optional, Dict

from logger import log


# ═══════════════════════════════════════════
#  Constants
# ═══════════════════════════════════════════

MIN_TOOLS = 10
DEFAULT_MAX_TOOLS = 100
TOOL_TRUST_MIN_SCORE = 0.3
_TOOL_TRUST_REFRESH_SEC = 60.0
_TOOL_TRUST_AREA_ID = "tool_selection"

# Stop words — too common to be useful as plugin keywords
_STOP_WORDS = frozenset({
    "tool", "tools", "плагин", "plugin", "используй", "args", "action",
    "результат", "result", "возвращает", "returns", "return",
    "через", "этот", "кoan", "koan", "данных", "данные", "data",
    "обязательно", "required", "описание", "description",
    "dict", "string", "true", "false", "none", "type", "name",
    "json", "list", "bool", "file", "path", "with", "from",
    "that", "this", "have", "will", "been", "more", "what",
    "when", "your", "each", "then", "also", "только", "можно",
    "нужно", "будет", "если", "всех", "всем", "есть", "или",
})

# Layer 1: Core tools — always included
CORE_TOOLS: Set[str] = {
    "feed_read", "feed_push", "feed_search",
    "koan_status",
}

# Always in the chat's set, past the cap: the Body's two calls, whose operations are found at run
# time, so no keyword list can name them (owner's word 2026-10-31: a tool made for the model is the
# model's without anyone remembering to add it).
CHAT_ALWAYS: Set[str] = {"body_request", "body_wait"}

# Layer 2: Mode-specific tools
MODE_TOOLS: Dict[str, Set[str]] = {
    "chat": {
        # Read/search
        "read_file", "list_dir", "tree", "grep", "find", "file_info",
        "extract_functions", "shell",
        # Tasks
        "task_list", "task_add", "task_detail",
        # Reflections
        "reflection_list", "reflection_get", "reflection_search",
        "reflection_edit", "reflection_delete", "reflection_stats",
        "reflection_status", "reflection_toggle",
        # Self
        "self_test", "self_reflect", "self_assess", "self_decide",
        "self_goal_add", "self_goal_list", "self_goal_done",
        "self_insight_add", "self_insight_list", "self_journal",
        # Entities
        "entity_list", "entity_detail", "entity_type_list",
        "entity_type_create", "entity_type_update", "entity_type_remove",
        "entity_add", "entity_update", "entity_remove",
        # Tool discovery
        "tool_categories", "tools_in_category",
        "category_add", "category_remove",
        # Resource tools (common in chat)
        "resource_status", "resource_fetch", "resource_check", "resource_connect",
        "refresh_session_state",
        "intent_execute",
        "capability_list", "capability_execute", "navigator_apply", "recipe_list", "surface_detect",
        "credential_get", "credential_list_by_service",
        # Scheduling
        "schedule_create", "schedule_list", "schedule_toggle", "schedule_delete",
        # Digest
        "digest_run",
    },
    "task": {
        # Full file operations
        "read_file", "write_file", "append_file", "replace_in_file",
        "multi_replace_in_file", "insert_at_line", "delete", "mkdir",
        "move", "copy", "find", "list_dir", "tree", "file_info",
        # Code
        "run_command", "run_python", "run_script", "grep",
        "count_lines", "extract_functions", "diff",
        "shell", "pip_install",
        # Tasks
        "task_list", "task_detail", "task_done", "task_fail",
        # Git
        "git_diff", "git_log", "git_branch",
        # Testing & build
        "test_run", "build",
        "intent_execute",
    },
    "reflect": {
        "feed_read", "reflection_search", "knowledge_base_search",
    },
    "review": {
        "tasks_get", "reflections_get", "grep", "read_file",
    },
    "digest": {
        "resource_check", "resource_fetch", "look",
    },
    "learn": {
        "plugin:web_search", "plugin:web_fetch", "knowledge_base_add",
    },
    "research": {
        "read_file", "grep", "find", "list_dir", "tree",
        "shell",
        "task_list", "task_add",
    },
    "rebalance": {
        "balance_info", "token_stats",
        "task_list",
        "reflection_list", "reflection_stats",
    },
    "monitor": {
        "resource_status", "resource_check", "resource_connect", "resource_fetch",
        "refresh_session_state",
        "capability_list", "capability_execute", "navigator_apply", "recipe_list", "surface_detect",
        "credential_get", "credential_list_by_service",
        "channels_list", "channels_get", "channels_add", "channels_search",
        "channels_delete",
        "gui_toast",
    },
}

# Layer 3: Keyword → tool names
# Tuples of (pattern_str, set_of_tool_names)
_RESOURCE_TOOLSET = {
    "credential_get", "credential_list_by_service",
    "resource_status", "resource_check", "resource_connect", "resource_fetch",
    "refresh_session_state", "capability_list", "capability_execute",
    "navigator_apply", "recipe_list", "surface_detect",
}
_KEYWORD_RULES_RAW: List[tuple] = [
    # ── Email / Mail ──
    (r"почт|email|e-mail|mail\.ru|gmail|inbox|ящик|письм", set(_RESOURCE_TOOLSET)),
    # ── Resources / Web ──
    (r"ресурс|resource|сайт|site|web|url|http|браузер|browser|fetch|scrape", set(_RESOURCE_TOOLSET)),
    # ── Social / Messengers ──
    (r"вк|vk\.com|telegram|телеграм|max\.ru|messenger|соц.сет|social|чат(?!\.)|chat", set(_RESOURCE_TOOLSET)),
    (
        r"capability|способност|recipe|рецепт|surface|поверхност|session state|session_state"
        r"|сесс|goal|execute|выполни capability",
        {
            "capability_list", "capability_execute", "navigator_apply",
            "recipe_list", "surface_detect", "refresh_session_state",
        },
    ),
    # ── Digest ──
    (r"дайджест|digest|сводк|обзор|новост|news",
     {"digest_run", "reflection_list", "task_list",
      "resource_status", "resource_fetch"}),
    # ── Channels / Monitoring ──
    (r"канал|channel|мониторинг|monitor|отслежив|track|групп|group|непрочитан|unread",
     {"channels_list", "channels_get", "channels_add", "channels_search",
      "channels_delete", "resource_status", "gui_toast"}),
    # ── Files ──
    (r"файл|file|папк|folder|директор|directory|каталог|catalog|path",
     {"read_file", "write_file", "list_dir", "tree", "find", "file_info",
      "delete", "mkdir", "move", "copy", "append_file",
      "replace_in_file", "multi_replace_in_file", "insert_at_line"}),
    # ── Code ──
    (r"код|code|скрипт|script|python|функци|function|класс|class|модул|module",
     {"run_command", "run_python", "run_script", "grep",
      "count_lines", "extract_functions", "diff",
      "read_file", "write_file", "replace_in_file"}),
    # ── Testing ──
    (r"тест|test|pytest|assert",
     {"test_run", "run_python", "grep", "read_file"}),
    # ── Git ──
    (r"git|коммит|commit|ветк|branch|мерж|merge|пулл|pull|push|diff",
     {"git_diff", "git_log", "git_branch"}),
    # ── Build ──
    (r"сборк|собер|build|компиляц|compile|бинар|binary|\.exe",
     {"build", "test_run", "shell"}),
    # ── Tasks ──
    (r"задач|task|план|plan|приоритет|priority|deadline|срок",
     {"task_add", "task_list", "task_detail", "task_done", "task_fail"}),
    # ── Reflection ──
    (r"рефлекс|reflect|мысл|thought|идея|idea|инсайт|insight",
     {"reflection_list", "reflection_get", "reflection_search",
      "reflection_edit", "reflection_stats",
      "self_reflect", "self_insight_add", "self_insight_list"}),
    # ── Skills ──
    (r"навык|skill|паттерн|pattern|шаблон|template",
     {"skill_list", "skill_get", "skill_stats"}),
    # ── Processes ──
    (r"процесс|process|приложени|app|запуст|launch|убить|kill",
     {"process_list", "process_detail", "process_kill", "process_start"}),
    # ── Services ──
    (r"сервис|service|служб|daemon",
     {"service_list", "service_control"}),
    # ── Network ──
    (r"сеть|network|порт|port|ping|dns|http|connect|подключ",
     {"net_ports", "net_ping", "net_dns", "net_http"}),
    # ── Windows ──
    (r"окно|window|фокус|focus",
     {"window_list", "window_focus", "window_close"}),
    # ── Packages ──
    (r"пакет|package|установ|install|pip|npm|winget|choco",
     {"pip_install", "package_list", "package_install", "shell"}),
    # ── Environment ──
    (r"переменн|env|environment|cpu|ram|gpu|память|диск|disk|vram",
     {"env_get", "env_set", "sys_resources", "system_info"}),
    # ── Vision ──
    (r"скриншот|screenshot|изображен|image|vision|фото|photo|картинк|пиччер|смотри|глянь|"
     r"что на экране|что видишь|экран|look.at|see.screen|телефон|phone|устройств|device|satellite|сателлит",
     {"look",
      "plugin:satellite_explore", "plugin:device_click", "plugin:relay_connect"}),
    # ── Device navigation / actions ──
    # IMPORTANT: only fire when the query has explicit DEVICE context
    # ('телефон/устройств/satellite/сателлит/phone/device'). Plain
    # "открой X" / "open X" without device context is host-side intent —
    # routed through intent_execute (which auto-includes intent_execute via
    # MODE_TOOLS["chat"]) and host_app_discovery, NOT satellite_explore.
    (r"(?:телефон|phone|устройств|device|satellite|сателлит).{0,40}(?:открой|open|запусти|launch|нажми|tap|click|перейди|navigate|swipe|свайп|жест|gesture|домой|home|назад|back)"
     r"|(?:открой|open|запусти|launch|нажми|tap|click|перейди|navigate|swipe|свайп|жест|gesture|домой|home|назад|back).{0,40}(?:телефон|phone|устройств|device|satellite|сателлит)"
     r"|настройк.{0,30}(?:телефон|phone|устройств|device)|settings.{0,30}(?:phone|device)",
     {"plugin:satellite_explore", "plugin:device_click", "look",
      "plugin:relay_connect"}),
    # ── Credentials ──
    (r"пароль|password|credential|логин|login|auth|токен|token|api.key",
     {"credential_save", "credential_get", "credential_list",
      "credential_list_by_service", "credential_delete", "credential_update"}),
    # ── Plugins ──
    (r"плагин|plugin|расширени|extension",
     {"plugin_list", "plugin_source", "plugin_new", "plugin_edit", "plugin_remove",
      "plugin_create", "plugin_reset", "plugin_layers"}),
    # ── Entities ──
    (r"сущност|entity|тип.данн|data.type|реестр|registry",
     {"entity_type_list", "entity_type_create", "entity_type_update",
      "entity_add", "entity_update", "entity_remove",
      "entity_list", "entity_detail"}),
    # ── Scheduler ──
    (r"расписани|schedule|cron|таймер|timer|запланир",
     {"schedule_create", "schedule_list", "schedule_toggle", "schedule_delete"}),
    # ── Memory / Knowledge ──
    (r"памят|запомн|remember|знани|knowledge|факт|fact|база.знаний",
     {"self_insight_add", "self_insight_list",
      "memory_recall"}),
    # ── Clipboard ──
    (r"буфер|clipboard|копир|copy|вставить|paste",
     {"clipboard_read", "clipboard_write"}),
    # ── GUI ──
    (r"gui|интерфейс|уведомлен|notification|toast|подсказк",
     {"gui_toast", "gui_suggest"}),
    # ── Activity ──
    (r"активност|activity|монитор|monitor|отслежив|track",
     {"activity_summary", "activity_status", "activity_toggle"}),
    # ── World model (autonomy) — high-level readers ──
    (r"запусти|запуск|включи|открой|посмотри|проверь|найди|посоветуй|launch|open|start|run|check|find|"
     r"что я обычно|как я обычно|мои предпочтен|что я люблю|что я смотр|"
     r"фильм|movie|сериал|show|игр(?!аю)|game|world.?fact|world.?model|инвентар|inventory|эпизод|episode",
     {"world_context_for", "world_facts_about", "episodes_for_subject",
      "inventory_lookup", "world_fact_record_use", "curiosity_propose"}),
]

# Compile patterns once at import time
_KEYWORD_RULES: List[tuple] = [
    (re.compile(pattern, re.IGNORECASE), tools)
    for pattern, tools in _KEYWORD_RULES_RAW
]

# Entity type_id → keyword patterns
# When matched, generates entity CRUD tools: {type_id}_add/_list/_get/_search/_delete
ENTITY_KEYWORDS: Dict[str, str] = {
    "resources":       r"почт|email|mail|ресурс|resource|сайт|site|вк|vk|telegram|дайджест|digest|inbox",
    "channels":        r"канал|channel|мониторинг|monitor|групп|group|чат|inbox|отслежив|track|непрочитан|unread",
    "knowledge_base":  r"знани|knowledge|факт|fact|база.знаний|изуч|learn|энциклопед|wiki",
    "reflections":     r"рефлекс|reflect|мысл|thought|размышл",
    "reviews":         r"ревью|review|рецен",
    "digest":          r"дайджест|digest|сводк|summary",
    "skills":          r"навык|skill|паттерн|умен",
    "user_profile":    r"профил|profile|пользовател|user|личн",
    "failure_lessons": r"ошибк|error|урок|lesson|failure|провал",
    "research_topics": r"исследован|research|тема|topic|изучен|study",
    "tool_feedback":   r"feedback|обратн.связ|жалоб",
    "login_sequences": r"логин|login|авторизац|auth|вход|signin",
}

# Compile entity keyword patterns
_ENTITY_PATTERNS: Dict[str, re.Pattern] = {
    type_id: re.compile(pattern, re.IGNORECASE)
    for type_id, pattern in ENTITY_KEYWORDS.items()
}

# Plugin name → keyword patterns (static hints for well-known plugins;
# dynamic plugins are matched via TOOL_TAGS + TOOL_DESCRIPTION at runtime)
PLUGIN_KEYWORDS: Dict[str, str] = {
    "web_browser":    r"браузер|browser|сайт|site|web|страниц|page|открой|open",
    "web_fetch":      r"fetch|скачат|download|содержим|content|прочитать.сайт|парсинг|parse",
    "web_search":     r"поиск|search|google|интернет|искать|yandex|bing",
    "telegram_monitor": r"telegram|телеграм",
    "vk_sync":        r"вк|vk\.com|вконтакт",
    "git_commit":     r"git|коммит|commit",
    "git_status":     r"git|статус.git|status",
    "api_call":       r"api|запрос|request|http|rest|endpoint",
    "openrouter_credits": r"кредит|credit|openrouter|баланс.api",
    "background_monitor": r"фон|background|монитор|monitor",
}

# Compile plugin keyword patterns
_PLUGIN_PATTERNS: Dict[str, re.Pattern] = {
    name: re.compile(pattern, re.IGNORECASE)
    for name, pattern in PLUGIN_KEYWORDS.items()
}

# Entity CRUD suffixes
_ENTITY_SUFFIXES = ("_add", "_list", "_get", "_search", "_delete")


# ═══════════════════════════════════════════
#  ToolSelector
# ═══════════════════════════════════════════

class ToolSelector:
    """Smart tool selection for LLM context.

    Given a task description and mode, selects relevant tools
    from all available (builtin + entities + plugins).

    Wire with tools_manager to validate tool existence.
    Wire with vector_store for semantic (Layer 4) search.
    """

    def __init__(self):
        self._tools_manager = None
        self._vector_store = None
        self._indexed = False
        self._index_lock = threading.Lock()
        self._all_tool_names: Optional[Set[str]] = None
        self._dynamic_plugin_patterns: Optional[Dict[str, re.Pattern]] = None
        self._tool_trust_index = None
        self._tool_trust_index_ts = 0.0

    def wire(self, *, tools_manager=None, vector_store=None):
        """Connect to ToolsManager and VectorStore."""
        if tools_manager is not None:
            self._tools_manager = tools_manager
            self._tool_trust_index = None
            self._tool_trust_index_ts = 0.0
        if vector_store is not None:
            self._vector_store = vector_store

    @staticmethod
    def _normalize_feedback_tool_name(value: object) -> str:
        if not isinstance(value, str):
            return ""
        name = value.strip()
        if not name:
            return ""
        if name.startswith("plugin__"):
            return f"plugin:{name[8:]}"
        return name

    def _build_tool_trust_index(self):
        tools_manager = self._tools_manager
        entity_manager = getattr(tools_manager, "entity_manager", None)
        if entity_manager is None:
            return None

        try:
            result = entity_manager.list_entries(
                "prediction_feedback", limit=500, fields=["*"]
            )
        except Exception:
            return None

        if not isinstance(result, dict):
            return None
        items = result.get("items")
        if not isinstance(items, list) or not items:
            return None

        try:
            from prediction.calibration import FeedbackRecord
            from prediction.trust_signal import TrustSignalIndex
        except Exception:
            return None

        records = []
        for item in items:
            if not isinstance(item, dict):
                continue
            data = item.get("data")
            if not isinstance(data, dict):
                data = {}

            tool_name = self._normalize_feedback_tool_name(
                data.get("tool_name")
                or data.get("rule_name")
                or item.get("tool_name")
                or item.get("rule_name")
            )
            if not tool_name:
                continue

            verdict = data.get("verdict") or item.get("verdict") or ""
            if not isinstance(verdict, str) or not verdict.strip():
                continue

            delay_value = data.get("delay_sec") or item.get("delay_sec") or 0
            try:
                delay_sec = int(delay_value)
            except Exception:
                delay_sec = 0

            records.append(FeedbackRecord(
                prediction_id=str(
                    data.get("prediction_id") or item.get("prediction_id") or item.get("id") or ""
                ),
                verdict=verdict,
                rule_name=tool_name,
                area_id=_TOOL_TRUST_AREA_ID,
                delay_sec=delay_sec,
                note=str(data.get("note") or item.get("note") or ""),
            ))

        if not records:
            return None

        return TrustSignalIndex.from_feedback(records)

    def _get_tool_trust_index(self):
        now = time.monotonic()
        if (
            self._tool_trust_index is not None
            and (now - self._tool_trust_index_ts) < _TOOL_TRUST_REFRESH_SEC
        ):
            return self._tool_trust_index
        self._tool_trust_index = self._build_tool_trust_index()
        self._tool_trust_index_ts = now
        return self._tool_trust_index

    def _tool_trust_score(self, tool_name: str) -> float:
        idx = self._get_tool_trust_index()
        if idx is None:
            return 1.0
        try:
            signal = (
                idx.buckets.get((tool_name, _TOOL_TRUST_AREA_ID))
                or idx.buckets.get((tool_name, "__any__"))
            )
            if signal is None or not getattr(signal, "has_signal", False):
                return 1.0
            return float(signal.multiplier)
        except Exception:
            return 1.0

    def _filter_internal_only_tools(self, tool_names: Set[str]) -> Set[str]:
        """Drop ``internal``-visibility tools from selector candidate set.

        Phase 2 / Section 2 wiring: the dispatcher already blocks direct
        invocation of ``internal_only`` tools when
        ``graph_internal_only_enforced`` is on, but the selector should not
        even *propose* them to LLMs in the first place. Public surface stays
        graph-owned; internal tools are reachable only through the gateway /
        runtime probe context.

        Pure-additive: if ``ToolsManager`` does not expose
        ``get_tool_visibility`` (older wiring or unwired selector) the
        candidate set is returned unchanged.
        """
        if not tool_names:
            return tool_names
        tm = self._tools_manager
        if tm is None:
            return tool_names
        getter = getattr(tm, "get_tool_visibility", None)
        if not callable(getter):
            return tool_names

        allowed: Set[str] = set()
        dropped: List[str] = []
        for name in tool_names:
            try:
                visibility = getter(name)
            except Exception:
                visibility = "public"
            if visibility == "internal":
                dropped.append(name)
                continue
            allowed.add(name)

        if dropped:
            preview = ", ".join(sorted(dropped)[:5])
            log.log(
                "tool_selector",
                f"Filtered internal-only tools: {preview}",
            )
        return allowed

    def _filter_low_trust_tools(self, tool_names: Set[str]) -> Set[str]:
        if not tool_names:
            return tool_names

        allowed: Set[str] = set()
        filtered: List[tuple[str, float]] = []
        for name in tool_names:
            score = self._tool_trust_score(name)
            if score < TOOL_TRUST_MIN_SCORE:
                filtered.append((name, score))
                continue
            allowed.add(name)

        if filtered:
            summary = ", ".join(
                f"{name}={score:.2f}" for name, score in sorted(filtered)[:5]
            )
            log.warn("tool_selector", f"Filtered low-trust tools: {summary}")

        return allowed

    # ── Public API ────────────────────────────

    def select(self, task_hint: str, *,
               mode: str = "",
               max_tools: int = DEFAULT_MAX_TOOLS,
               include_all_entities_and_plugins: bool = False,
               enforce_minimum: bool = True,
               always: Set[str] = frozenset()) -> List[str]:
        """Select relevant tool names for the given task.

        Args:
            task_hint: Task description / user message
            mode: copilot queue mode (chat, task, reflect, review, digest, learn, ...)
            max_tools: Maximum tools to return
            include_all_entities_and_plugins: legacy "open buffet" mode used
                by the general agent — mass-includes every dynamic entity
                tool + every plugin regardless of relevance. Off by default
                because it inflates the prompt and tool schemas to 150+
                items even for trivial requests like "open notepad".
            enforce_minimum: keep the legacy "chat" fallback when the
                selected set is too small. Disable for intentionally compact
                per-mode slices such as weak-model background agents.
            always: tools added after the cap, when they exist and are not internal.

        Returns:
            List of tool names (for get_ollama_tools filter)
        """
        selected: Set[str] = set()
        hint_lower = task_hint.lower().strip() if task_hint else ""

        # Layer 1: Core tools
        selected |= CORE_TOOLS

        # Layer 2: Mode-specific tools
        if mode and mode in MODE_TOOLS:
            selected |= MODE_TOOLS[mode]

        # Layer 3: Keyword matching
        if hint_lower:
            selected |= self._keyword_match(hint_lower)

        # Layer 3.5 (opt-in): mass-include every dynamic entity tool + plugin.
        # Used by the legacy general-agent path; not used by the main ReAct
        # executor (which selects narrowly to keep the prompt compact).
        if include_all_entities_and_plugins and self._tools_manager:
            try:
                em = self._tools_manager.entity_manager
                for dtype in em.get_dynamic_types():
                    for tname in em.tool_names_for_type(dtype):
                        selected.add(tname)
            except Exception:
                pass
            try:
                for pname in self._tools_manager.plugin_loader.names:
                    selected.add(f"plugin:{pname}")
            except Exception:
                pass

        # Layer 4: Semantic search (optional)
        if self._vector_store and hint_lower:
            selected |= self._semantic_match(task_hint)

        # Validate: only include tools that actually exist
        existing = self._get_existing_tools()
        if existing:
            selected = selected & existing

        # Ensure minimum set
        if enforce_minimum and len(selected) < MIN_TOOLS:
            selected |= MODE_TOOLS.get("chat", set())
            if existing:
                selected = selected & existing

        selected = self._filter_internal_only_tools(selected)
        selected = self._filter_low_trust_tools(selected)

        # Sort for deterministic output, truncate
        result = sorted(selected)
        if len(result) > max_tools:
            result = result[:max_tools]
        if always:
            extra = set(always) & existing if existing else set(always)
            result = sorted(set(result) | self._filter_internal_only_tools(extra))

        return result

    def get_schemas(self, task_hint: str, *,
                    mode: str = "",
                    max_tools: int = DEFAULT_MAX_TOOLS,
                    enforce_minimum: bool = True) -> List[dict]:
        """Get JSON tool schemas for the given task.

        Returns schemas in Ollama/OpenAI format ready for
        inclusion in copilot queue context.

        Args:
            task_hint: Task description / user message
            mode: copilot queue mode
            max_tools: Maximum tools to return
            enforce_minimum: keep the legacy minimum-tool fallback when
                selection is sparse.

        Returns:
            List of tool schema dicts
        """
        if not self._tools_manager:
            return []

        names = self.select(
            task_hint,
            mode=mode,
            max_tools=max_tools,
            enforce_minimum=enforce_minimum,
        )
        if not names:
            return []

        return self._tools_manager.get_ollama_tools(tool_names=names)

    def index_tools(self):
        """Index all tool descriptions into VectorStore for semantic search.

        Call after wire() when both tools_manager and vector_store are ready.
        Safe to call multiple times (no-op if already indexed).
        Thread-safe.
        """
        if self._indexed or not self._vector_store or not self._tools_manager:
            return

        with self._index_lock:
            if self._indexed:
                return
            try:
                self._do_index()
                self._indexed = True
            except Exception as e:
                log.warn("tool_selector", f"Failed to index tools: {e}")

    def invalidate(self):
        """Invalidate caches (call after plugin/entity type changes)."""
        self._all_tool_names = None
        self._indexed = False
        self._dynamic_plugin_patterns = None
        self._tool_trust_index = None
        self._tool_trust_index_ts = 0.0

    def recommend(self, query: str, *, top_k: int = 10,
                  min_score: float = 0.35) -> str:
        """Semantic tool recommendation for LLM prompt injection.

        Does RAG search against tool index and returns a compact ranked block
        like:
            RECOMMENDED TOOLS (use first):
            1. plugin:satellite_explore — explore/navigate device
            2. look — screenshot + vision (desktop/device/browser/file)

        Returns empty string if no matches or not ready.
        """
        # Priority hints for device setup / navigation queries
        ui_hint = self._check_satellite_ui_hint(query)
        nav_hint = ui_hint or self._check_navigation_hint(query)

        if not self._vector_store or not self._indexed:
            return nav_hint

        try:
            result = self._vector_store.recall(
                query,
                type_filter="tool_index",
                top_k=top_k,
                min_score=min_score,
            )
            if not result.get("success"):
                return nav_hint

            items = result.get("results", [])
            if not items:
                return nav_hint

            # Validate against existing tools
            existing = self._get_existing_tools()

            lines = []
            if nav_hint:
                lines.append(nav_hint)
                lines.append("")
            lines.append("RECOMMENDED TOOLS (use these first):")
            n = 0
            for r in items:
                name = r.get("title", "")
                if not name:
                    continue
                if existing and name not in existing:
                    continue
                # Extract short description from indexed text_preview
                preview = r.get("text_preview", "")
                desc = ""
                if preview and ": " in preview:
                    desc = preview.split(": ", 1)[1][:80]
                n += 1
                if desc:
                    lines.append(f"  {n}. {name} — {desc}")
                else:
                    lines.append(f"  {n}. {name}")

            if n == 0:
                return nav_hint

            return "\n".join(lines)
        except Exception:
            return nav_hint

    _NAV_PATTERN = re.compile(
        r"(?:открой|открыть|запусти|запустить|launch|open|start|run|перейди в|go to|navigate)\s+(.+?)"
        r"\s+на\s+(?:телефон|устройств|phone|device)\b",
        re.IGNORECASE,
    )
    _HOST_NAV_PATTERN = re.compile(
        r"(?:открой|открыть|запусти|запустить|launch|open|start|run)\s+(.+?)"
        r"\s+на\s+(?:компьютере|компьютер|компе|пк|хосте|host|computer|pc)\b",
        re.IGNORECASE,
    )
    _SATELLITE_PAIR_PATTERN = re.compile(
        r"(?:сопряж|pair|pairing|код\s+пейр|pair code|connect.*satellite|подключ.*satellite|подключ.*сателлит)",
        re.IGNORECASE,
    )
    _SATELLITE_PERMISSION_PATTERN = re.compile(
        r"(?:разрешени|permission|accessibility|battery|баттар|батар|protected apps|app launch|автозапуск|защищ[её]нн)",
        re.IGNORECASE,
    )
    _SATELLITE_OTA_PATTERN = re.compile(
        r"(?:ota|обновл|update|apk|install.*satellite|установ.*satellite|deploy.*satellite|rollout)",
        re.IGNORECASE,
    )
    _DEVICE_CONTEXT_PATTERN = re.compile(
        r"(?:телефон|phone|device|устройств|satellite|сателлит)",
        re.IGNORECASE,
    )

    def _check_satellite_ui_hint(self, query: str) -> str:
        """Force the high-level satellite_ui flow for setup/onboarding queries."""
        if not self._DEVICE_CONTEXT_PATTERN.search(query):
            return ""

        if self._SATELLITE_PAIR_PATTERN.search(query):
            return (
                "⚠️ Для pairing Koan Satellite сначала сгенерируй код через "
                "relay_connect action=pair, затем открой экран одной командой: \n"
                "relay_connect action=satellite_ui device_hint=телефон"
                " route=pairing pair_code=<CODE> relay_api=<api_url> auto_pair=true\n"
                "НЕ используй satellite_explore/device_click для ввода pairing code, если satellite_ui доступен."
            )

        if self._SATELLITE_PERMISSION_PATTERN.search(query):
            return (
                "⚠️ Для permission/setup экрана Koan Satellite используй high-level flow: \n"
                "relay_connect action=satellite_ui device_hint=телефон"
                " route=permissions"
                " permission_target=<accessibility|battery|huawei_app_launch|huawei_protected_apps>\n"
                "Открывай OEM/Android permission screen через satellite_ui first,"
                " и только потом дожимай vendor-диалоги vision-циклами."
            )

        if self._SATELLITE_OTA_PATTERN.search(query):
            return (
                "⚠️ Для установки нового Koan Satellite APK используй OTA flow через Relay: \n"
                "relay_connect action=ota_publish apk_path=<apk_path> version=<version> release_notes=\"...\"\n"
                "relay_connect action=ota_check device_hint=телефон\n"
                "relay_connect action=ota_install device_hint=телефон\n"
                "или relay_connect action=ota_deploy device_hint=телефон install=true\n"
                "НЕ начинай с adb install, если OTA path доступен."
            )

        return ""

    def _check_navigation_hint(self, query: str) -> str:
        """Return a forced hint when query is clearly about opening an app.

        - Explicit phone/device context  → satellite_explore.
        - Explicit host/computer context → intent_execute (RG-6 graph).
        - No explicit context            → silent (let the agent and the
          intent graph decide; do not bias either way).
        """
        host = self._HOST_NAV_PATTERN.search(query)
        if host:
            target = host.group(1).strip().rstrip(".")
            return (
                f"⚠️ Для запуска приложения на компьютере/хосте используй "
                f"intent_execute query=\"{query.strip()}\". "
                f"Граф ресурсов сам найдёт capability или подключит discovery "
                f"для '{target}' на хосте. НЕ используй satellite_explore/look — "
                f"это инструменты для удалённого устройства."
            )
        m = self._NAV_PATTERN.search(query)
        if not m:
            return ""
        target = m.group(1).strip().rstrip(".")
        return (
            f"⚠️ ОБЯЗАТЕЛЬНО используй satellite_explore action=navigate target=\"{target}\" device_hint=\"телефон\"\n"
            f"НЕ используй look или device_click для ОТКРЫТИЯ приложений. "
            f"satellite_explore сам найдёт путь через state machine и откроет приложение."
        )

    # ── Private ───────────────────────────────

    def _keyword_match(self, hint_lower: str) -> Set[str]:
        """Layer 3: Match keywords against builtin tools, entities, plugins."""
        matched: Set[str] = set()

        # 3a: Builtin tool keywords
        for pattern, tools in _KEYWORD_RULES:
            if pattern.search(hint_lower):
                matched |= tools

        # 3b: Dynamic entity tools
        for type_id, pattern in _ENTITY_PATTERNS.items():
            if pattern.search(hint_lower):
                for suffix in _ENTITY_SUFFIXES:
                    matched.add(f"{type_id}{suffix}")

        # 3c: Plugin tools — static (hardcoded known plugins)
        for plugin_name, pattern in _PLUGIN_PATTERNS.items():
            if pattern.search(hint_lower):
                matched.add(f"plugin:{plugin_name}")

        # 3d: Plugin tools — dynamic (from TOOL_TAGS + TOOL_DESCRIPTION)
        dynamic = self._get_dynamic_plugin_patterns()
        for plugin_name, pattern in dynamic.items():
            if plugin_name not in _PLUGIN_PATTERNS and pattern.search(hint_lower):
                matched.add(f"plugin:{plugin_name}")

        return matched

    def _get_dynamic_plugin_patterns(self) -> Dict[str, re.Pattern]:
        """Build keyword patterns from plugin TOOL_TAGS + TOOL_DESCRIPTION.

        Auto-discovers all loaded plugins (base + extension) and creates
        regex patterns from their tags and description words.
        Cached; invalidated by invalidate().
        """
        if self._dynamic_plugin_patterns is not None:
            return self._dynamic_plugin_patterns

        patterns: Dict[str, re.Pattern] = {}
        if not self._tools_manager:
            return patterns

        loader = getattr(self._tools_manager, 'plugin_loader', None)
        if not loader:
            return patterns

        for pname in loader.names:
            info = loader.get_plugin_info(pname)
            if not info:
                continue

            # Collect keywords from tags + description
            keywords: Set[str] = set()
            for tag in info.get("tags", []):
                tag = tag.strip().lower()
                if tag and len(tag) >= 2:
                    keywords.add(re.escape(tag))

            # Extract significant words from description (>=3 chars)
            desc = (info.get("description") or "").lower()
            for word in re.split(r'[\s,.:;!?()\[\]{}]+', desc):
                word = word.strip()
                if len(word) >= 4 and word not in _STOP_WORDS:
                    keywords.add(re.escape(word))

            if keywords:
                try:
                    patterns[pname] = re.compile(
                        "|".join(sorted(keywords)), re.IGNORECASE)
                except re.error:
                    pass

        self._dynamic_plugin_patterns = patterns
        return patterns

    def _semantic_match(self, query: str) -> Set[str]:
        """Layer 4: Vector similarity search for tool descriptions."""
        matched: Set[str] = set()
        try:
            # Ensure tools are indexed
            if not self._indexed:
                # Index in background, don't block
                t = threading.Thread(
                    target=self.index_tools, daemon=True, name="tool-index")
                t.start()
                return matched  # first call — no results yet

            result = self._vector_store.recall(
                query,
                type_filter="tool_index",
                top_k=15,
                min_score=0.30,
            )
            if result.get("success"):
                for r in result.get("results", []):
                    title = r.get("title", "")
                    if title:
                        matched.add(title)
        except Exception:
            pass
        return matched

    def _do_index(self):
        """Build vector index for tool descriptions + plugin tags."""
        vs = self._vector_store
        tm = self._tools_manager

        if not vs or not tm:
            return

        # Check VectorStore readiness
        if not getattr(vs, '_ready', False):
            return

        descriptions = tm.list_tools()
        if not descriptions:
            return

        # Collect plugin tags for enriching search text
        plugin_tags: Dict[str, List[str]] = {}
        loader = getattr(tm, 'plugin_loader', None)
        if loader:
            for pname in loader.names:
                info = loader.get_plugin_info(pname)
                if info and info.get("tags"):
                    plugin_tags[f"plugin:{pname}"] = info["tags"]

        # Build searchable text: tool_name + description + tags (bilingual)
        texts = []
        names = []
        for name, desc in descriptions.items():
            # Combine name + description
            text = f"{name}: {desc}"
            # Append tags for plugins (improves semantic recall)
            tags = plugin_tags.get(name)
            if tags:
                text += f" [{' '.join(tags)}]"
            texts.append(text[:2000])
            names.append(name)

        if not texts:
            return

        # Use VectorStore's embedder directly
        embedder = getattr(vs, '_embedder', None)
        index = getattr(vs, '_index', None)
        if not embedder or not index:
            return

        indexed = 0
        # Embed one by one to avoid batch size issues
        for i, text in enumerate(texts):
            try:
                embs = embedder.embed([text])
                if embs and embs[0]:
                    # Stable entry_id from tool name hash
                    entry_id = abs(hash(names[i])) % (2**31)
                    index.add(
                        type_id="tool_index",
                        entry_id=entry_id,
                        embedding=embs[0],
                        title=names[i],
                        text_preview=text[:300],
                    )
                    indexed += 1
            except Exception:
                continue

        log.ok("tool_selector",
               f"Indexed {indexed}/{len(names)} tools for semantic search")

    def _get_existing_tools(self) -> Optional[Set[str]]:
        """Get set of all existing tool names (cached).

        Uses get_ollama_tools() which includes ALL sources:
        builtin (tool_schemas.py) + dynamic entities + plugins + managers.
        """
        if self._all_tool_names is not None:
            return self._all_tool_names

        if self._tools_manager:
            try:
                # get_ollama_tools() returns the comprehensive list
                all_schemas = self._tools_manager.get_ollama_tools()
                names = set()
                for s in all_schemas:
                    fn = s.get("function", {})
                    name = fn.get("name", "")
                    if name:
                        # Convert plugin__name back to plugin:name
                        if name.startswith("plugin__"):
                            name = "plugin:" + name[8:]
                        names.add(name)
                self._all_tool_names = names
                return self._all_tool_names
            except Exception:
                pass
        return None
