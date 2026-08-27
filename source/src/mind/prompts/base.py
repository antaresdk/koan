"""
PromptBuilder — модульный конструктор системных промптов.

Загружает секции из .md файлов, собирает промпт из именованных секций,
поддерживает переменные подстановки и пользовательские оверрайды.
Опционально использует InstructionIndex для RAG-driven выбора секций.
"""

from pathlib import Path
from typing import Optional


# ── Профили: наборы секций для разных контекстов ──
PROFILES: dict[str, list[str]] = {
    "gui_agent": [
        "identity", "language", "rules_core", "rules_speed", "rules_answer",
        "rules_privacy", "rules_resourcefulness",
        "rules_code", "rules_files", "rules_plugins", "rules_entities",
        "rules_build", "rules_gui", "rules_env", "rules_search",
        "rules_device_interaction",
        "rules_satellite_knowledge",
        "rules_device_state_machine",
        "rules_clarification",
        "rules_vision",
        "rules_world_model",
        "self_awareness", "format_tool", "format_plan",
    ],
    "background_agent": [
        "identity_bg", "language", "rules_bg", "rules_research", "rules_search",
    ],
    "lightweight": [
        "identity", "language", "rules_core", "rules_speed", "rules_privacy",
        "format_tool",
    ],
    "general": [
        "identity", "language", "rules_core", "rules_speed", "rules_answer",
        "rules_privacy", "reasoning", "rules_resourcefulness",
        "rules_entities", "rules_persons", "self_awareness", "rules_general", "rules_web",
        "rules_login_algorithm", "rules_channels", "rules_channel_adapters",
        "rules_learn",
        "rules_copilot",
        "rules_user_requests",
        "rules_contours",
        "format_tool",
    ],
    "self_gui": [
        "identity", "language", "rules_core", "rules_code", "rules_files",
        "rules_gui", "rules_selfgui", "format_tool",
    ],
}

# ── Секции, подключаемые динамически по ключевым словам запроса ──
DYNAMIC_SECTIONS: dict[str, list[str]] = {
    "rules_persons": [
        "person", "персон", "человек", "contact", "контакт",
        "identity", "иденти", "identifier", "person_search",
        "person_get", "person_context_for", "person_episodes", "person_explain",
    ],
    "rules_plugins": [
        "плагин", "plugin", "инструмент", "tool", "bridge", "мост",
    ],
    "rules_entities": [
        "сущност", "entity", "менеджер", "manager", "crud",
    ],
    "rules_build": [
        "собрать", "build", "pyinstaller", "exe", "сборк",
    ],
    "rules_gui": [
        "gui", "интерфейс", "css", "html", "веб",
    ],
    "self_awareness": [
        "self_test", "self_reflect", "диагност", "рефлекс", "introspect",
        "самоанализ", "самосознан",
    ],
    "rules_env": [
        "среда", "окружен", "python", "pip", "tkinter", "pyqt",
        "node", "docker",
    ],
    "reasoning": [
        "ресурс", "resource", "проверь", "check", "почт", "mail",
        "посмотри", "что нового", "что там", "зайди", "открой",
        "подключись", "залогинься", "connect",
        "habr", "хабр", "gmail", "vk", "вк", "telegram", "max", "макс",
        "найди", "find", "удали", "delete", "создай", "create",
        "сделай", "напиши", "write", "запомни", "remember", "сохрани",
        "покажи", "show", "сколько", "count", "расскажи", "describe",
        "добавь", "add",
        "изучи", "learn", "study", "узнай", "исследуй",
    ],
    "rules_general": [
        "самоанализ", "диагност",
        "задач", "task", "проверь себя", "оцени",
        "digest", "дайджест", "сводк", "обзор", "summary",
        "ресурс", "resource", "почт", "mail",
    ],
    "rules_research": [
        "ресурс", "resource", "исследован", "research", "api",
        "стратег", "strategy", "роль", "role", "topic", "тема",
        "изучи", "learn", "study", "узнай", "исследуй",
    ],
    "rules_web": [
        "почт", "mail", "email", "e-mail", "браузер", "browser",
        "сайт", "site", "url", "открой", "зайди", "web",
        "credential", "логин", "login", "авториз",
        "экран", "screen", "видишь", "глянь", "скриншот", "screenshot",
        "телефон", "phone", "device", "устройств", "satellite", "сателлит",
    ],
    "rules_login_algorithm": [
        "логин", "login", "авториз", "auth", "войти", "sign in",
        "вход", "credential", "пароль", "password", "2fa",
        "resource_fetch", "resource_connect", "refresh_session_state", "capability_execute", "vision_login",
    ],
    "rules_search": [
        "поиск", "search", "найди", "find", "семантик", "semantic",
        "тег", "tag", "тема", "topic", "recall", "memory", "память",
    ],
    "rules_clarification": [
        "ask_user", "переспрос", "уточн", "подтвер", "confirm",
        "clarif", "неоднозначн", "несколько", "какой из",
    ],
    "rules_user_requests": [
        "user_request", "blocked", "app-password", "app_password",
        "2fa", "oauth", "токен", "token", "credential", "credentials",
        "требует", "нужны данные", "нужен пароль", "нужен код",
        "pairing", "пейринг", "pin", "пин-код",
        "запрос пользовател", "спросить пользовател", "эскалац",
    ],
    "rules_channels": [
        "канал", "channel", "мониторинг", "monitor", "группа", "group",
        "чат", "inbox", "лента", "отслежив", "уведомлен", "notify",
        "unread", "непрочитан",
    ],
    "rules_channel_adapters": [
        "channel_adapter", "channeladapter", "адаптер канал", "channel adapter",
        "channel_key", "create_channel_adapter", "fetch_events",
        "messenger-адаптер", "messenger adapter", "plugin канал",
        "rss", "feed", "imap", "matrix", "telegram plugin",
        "напиши адаптер", "подключи мессенджер", "подключи канал",
        "подключи почт", "новый канал", "свой канал",
    ],
    "rules_copilot": [
        "копилот", "copilot", "скажи копилоту", "передай копилоту",
        "попроси копилот", "пусть копилот", "через копилот",
        "copilot_bridge", "bridge",
    ],
    "rules_learn": [
        "изучи", "learn", "study", "узнай", "исследуй", "research",
        "тему", "изучен", "обучен", "глубок", "разобра",
    ],
    "rules_contours": [
        "контур", "contour", "conscious", "subconscious",
        "сознательн", "подсознательн", "readiness", "готовност",
        "bootstrap", "developing",
    ],
    "rules_device_interaction": [
        "скриншот", "screenshot", "screencap", "adb", "tap", "тап",
        "клик", "click", "нажми", "press", "кнопк", "button",
        "координат", "coord", "bbox", "локализ", "locate", "найди на экране",
        "телефон", "phone", "satellite", "сателлит", "устройств", "device",
        "uiautomator", "ui-автоматиз", "автоматиз интерфейс",
        "свайп", "swipe", "листай", "листни", "scroll", "прокрут",
        "жест", "gesture", "ввод текст", "keyevent", "input ",
    ],
    "rules_vision": [
        "скриншот", "screenshot", "screen", "экран", "look",
        "посмотри", "глянь", "что видн", "что на экран", "что видишь",
        "изменилось", "обновилось", "что нового на экран",
        "где кнопк", "где на экран", "куда кликать", "найди на экране",
        "vision", "картинк", "изображен", "image",
    ],
    "rules_satellite_knowledge": [
        "телефон", "phone", "satellite", "сателлит", "устройств", "device",
        "настройки", "settings", "открой на телефон", "запусти на телефон",
        "экран телефон", "изучи", "explore", "карта устройств", "навигац",
        "приложен", "app", "home screen",
    ],
    "rules_world_model": [
        "запусти", "запуск", "включи", "открой", "проверь", "найди",
        "посмотри", "поставь", "launch", "open", "start", "run", "check",
        "find", "look up", "посоветуй", "что я обычно", "как я обычно",
        "мои предпочтен", "user preferences", "world", "модел мир",
        "контекст пользоват", "что я люблю", "что я смотр",
        "фильм", "movie", "сериал", "show", "игр", "game",
    ],
    "rules_device_state_machine": [
        "состояни", "state", "переход", "transition", "state_machine",
        "machine", "boundary", "границ", "anchor", "якорн",
        "huawei", "хуавей", "honor", "хонор", "emui", "harmonyos",
        "goto_state", "record_state", "record_transition", "list_states",
        "apps_catalog", "каталог приложен", "go_home", "open_recents",
        "minimize_app", "go_back", "shade", "swipe_left", "swipe_right",
        "изучи экран", "обойди экран", "карта состоян",
        "заполни экран", "заполни все экран", "пройди по экран",
        "обойди все", "все экраны", "пробеги по экран", "собери экран",
        "все приложен", "какие приложен", "что установлен",
    ],
}


class PromptBuilder:
    """Модульный конструктор системных промптов из .md секций."""

    def __init__(self, prompts_dir: Path, user_prompts_dir: Optional[Path] = None):
        """
        Args:
            prompts_dir: путь к bundled промптам (prompts/*.md)
            user_prompts_dir: путь к пользовательским оверрайдам (data/_config/prompts/)
        """
        self._dir = Path(prompts_dir)
        self._user_dir = Path(user_prompts_dir) if user_prompts_dir else None
        self._cache: dict[str, str] = {}
        self._instruction_index = None  # InstructionIndex (set via wire)
        self._error_learner = None

    def _load(self, name: str) -> str:
        """Загрузить секцию по имени (с кешированием).

        Порядок: user override → bundled. Пользовательский файл
        полностью заменяет bundled-версию (не дополняет).
        """
        if name not in self._cache:
            text = ""
            # Пользовательский оверрайд (приоритет)
            if self._user_dir:
                user_path = self._user_dir / f"{name}.md"
                if user_path.exists():
                    try:
                        text = user_path.read_text("utf-8").strip()
                    except Exception:
                        text = ""
            # Bundled fallback
            if not text:
                bundled_path = self._dir / f"{name}.md"
                if bundled_path.exists():
                    try:
                        text = bundled_path.read_text("utf-8").strip()
                    except Exception:
                        text = ""
            self._cache[name] = text
        return self._cache[name]

    def invalidate_cache(self) -> None:
        """Сбросить кеш (при редактировании .md файлов)."""
        self._cache.clear()

    def build(self, sections: list[str], **kwargs) -> str:
        """Собрать промпт из именованных секций.

        Args:
            sections: список имён секций (без .md)
            **kwargs: переменные для подстановки ({workspace}, {model}, ...)

        Returns:
            Готовый system prompt
        """
        parts = []
        for name in sections:
            text = self._load(name)
            if text:
                # Подстановка переменных — только те, что переданы
                for k, v in kwargs.items():
                    text = text.replace(f"{{{k}}}", str(v))
                parts.append(text)
        return "\n\n".join(parts)

    def build_mode_examples(self, mode: str, **kwargs) -> str:
        """Build optional few-shot examples for a specific mode."""
        mode_name = str(mode or "").strip()
        if not mode_name:
            return ""
        section = f"examples/{mode_name}"
        if not self._load(section):
            return ""
        return self.build([section], **kwargs)

    def build_recent_failures_preamble(self, mode: str = "", *, limit: int = 5) -> str:
        """Build a compact recent-failure preamble for the system prompt."""
        learner = self._error_learner
        if learner is None:
            return ""

        try:
            lessons = learner.get_recent_lessons(mode=mode, limit=limit)
        except Exception:
            return ""

        if not lessons:
            return ""

        lines = ["Avoid these recent failures:"]
        for lesson in lessons:
            if not isinstance(lesson, dict):
                continue
            data = lesson.get("data", {})
            if not isinstance(data, dict):
                continue
            tool_name = str(data.get("tool", "")).strip()
            error_text = str(data.get("error", "")).strip()
            resolution = str(data.get("resolution", "")).strip()
            if not error_text:
                continue
            line = f"- {tool_name}: {error_text}" if tool_name else f"- {error_text}"
            if len(line) > 180:
                line = line[:177].rstrip() + "..."
            if resolution:
                short_resolution = resolution[:100].strip()
                if len(resolution) > 100:
                    short_resolution += "..."
                line = f"{line} -> {short_resolution}"
            lines.append(line)

        if len(lines) == 1:
            return ""
        return "\n".join(lines)

    # ── Token budget mechanism ──

    _PRIORITY: dict[str, int] = {
        # Lower = more important, kept first when trimming
        "identity": 0, "identity_bg": 0, "language": 0,
        "rules_core": 1, "rules_speed": 1, "format_tool": 1,
        "rules_answer": 2, "rules_privacy": 2,
        "rules_clarification": 3, "self_awareness": 3,
        "rules_code": 4, "rules_files": 4, "format_plan": 4,
        "rules_resourcefulness": 5, "reasoning": 5, "rules_search": 5,
        "rules_entities": 6, "rules_persons": 6, "rules_plugins": 6, "rules_build": 6,
        "rules_gui": 7, "rules_env": 7, "rules_selfgui": 7,
        "rules_vision": 8, "rules_web": 8, "rules_device_interaction": 8,
        "rules_device_state_machine": 8, "rules_satellite_knowledge": 8,
        "rules_login_algorithm": 9,
        "rules_channels": 10, "rules_channel_adapters": 10,
        "rules_chat": 10, "rules_copilot": 10, "rules_learn": 10,
        "rules_research": 10, "rules_general": 10, "rules_bg": 10,
    }

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        """Cheap token estimate: ~4 chars per token for English."""
        return max(1, len(text) // 4)

    @staticmethod
    def _truncate_section(text: str, max_chars: int) -> str:
        """Truncate a section body to max_chars, prefer cutting at line boundary."""
        if len(text) <= max_chars:
            return text
        head = text[:max_chars]
        # Prefer cut at last paragraph/line boundary
        for sep in ("\n\n", "\n"):
            i = head.rfind(sep)
            if i > max_chars * 0.6:
                head = head[:i]
                break
        return head.rstrip() + "\n…"

    def build_with_budget(
        self,
        sections: list[str],
        max_chars: int,
        *,
        per_section_floor: int = 200,
        **kwargs,
    ) -> str:
        """Собрать промпт, вписавшись в бюджет символов.

        Стратегия: высокоприоритетные секции получают полный размер; если
        бюджет ещё не исчерпан — распределяется между остальными пропорционально,
        но не меньше `per_section_floor` символов. Если общий минимум всё равно
        больше бюджета — дропаются секции с наихудшим приоритетом.
        """
        if max_chars <= 0:
            return self.build(sections, **kwargs)

        # Load + substitute all sections
        raw: list[tuple[str, str]] = []
        for name in sections:
            text = self._load(name)
            if not text:
                continue
            for k, v in kwargs.items():
                text = text.replace(f"{{{k}}}", str(v))
            raw.append((name, text))

        # Sort by priority (ascending = most important first)
        raw.sort(key=lambda item: (self._PRIORITY.get(item[0], 5), sections.index(item[0])))

        # Drop low-priority sections until their min footprint fits the budget
        sep_cost = len("\n\n")
        while raw and (len(raw) * per_section_floor
                       + (len(raw) - 1) * sep_cost) > max_chars:
            raw.pop()  # drop the lowest-priority tail

        if not raw:
            return ""

        # Greedy fit: give each section its natural size first
        remaining = max_chars - (len(raw) - 1) * sep_cost
        chosen: dict[str, str] = {}
        # Process by priority (raw already sorted)
        for name, text in raw:
            if len(text) <= remaining - per_section_floor * (len(raw) - len(chosen) - 1):
                chosen[name] = text
                remaining -= len(text)
            else:
                # Force-fit at least the floor
                allow = max(per_section_floor,
                            remaining - per_section_floor * (len(raw) - len(chosen) - 1))
                allow = min(allow, len(text))
                chosen[name] = self._truncate_section(text, allow)
                remaining -= len(chosen[name])

        # Re-order to original `sections` order
        ordered = [chosen[n] for n in sections if n in chosen]
        return "\n\n".join(ordered)

    def build_profile(self, profile: str, *, max_chars: int = 0,
                      mode: str = "", **kwargs) -> str:
        """Собрать промпт по предопределённому профилю.

        Args:
            profile: имя профиля из PROFILES
            max_chars: если >0 — ограничить итоговый размер, урезая секции
            mode: optional mode-specific few-shot section for background prompts
            **kwargs: переменные для подстановки

        Returns:
            Готовый system prompt
        """
        sections = list(PROFILES.get(profile, []))
        if not sections:
            return ""
        preamble = ""
        if profile == "background_agent":
            mode_name = str(mode or "").strip()
            preamble = self.build_recent_failures_preamble(mode_name)
            if mode_name and self._load(f"examples/{mode_name}"):
                sections.append(f"examples/{mode_name}")
        if preamble and max_chars > 0:
            remaining_chars = max_chars - len(preamble) - len("\n\n")
            if remaining_chars <= 0:
                return self._truncate_section(preamble, max_chars)
            body = self.build_with_budget(sections, remaining_chars, **kwargs)
            return f"{preamble}\n\n{body}" if body else preamble
        if max_chars > 0:
            return self.build_with_budget(sections, max_chars, **kwargs)
        body = self.build(sections, **kwargs)
        if preamble:
            return f"{preamble}\n\n{body}" if body else preamble
        return body

    def get_dynamic_sections(self, task_hint: str,
                             always: Optional[list[str]] = None) -> list[str]:
        """Определить набор секций по контексту задачи.

        Всегда включает базовые секции, динамически добавляет
        специализированные по ключевым словам в task_hint.

        Args:
            task_hint: текст запроса пользователя или описание задачи
            always: секции, которые всегда включаются (по умолчанию — базовый набор)

        Returns:
            Список имён секций
        """
        if always is None:
            always = [
                "identity", "language", "rules_core", "rules_speed",
                "rules_answer", "rules_privacy", "rules_code",
                "format_tool",
            ]

        sections = list(always)
        hint_lower = task_hint.lower() if task_hint else ""

        if hint_lower:
            for section, keywords in DYNAMIC_SECTIONS.items():
                if section not in sections:
                    if any(kw in hint_lower for kw in keywords):
                        sections.append(section)

        # rules_files — почти всегда нужны при наличии кодовых задач
        if "rules_files" not in sections:
            if any(kw in hint_lower for kw in (
                "файл", "file", "код", "code", "напиш", "создай",
                "write", "creat", "edit", "replac",
            )):
                sections.append("rules_files")

        # format_plan — если есть подзадачи
        if "format_plan" not in sections:
            if any(kw in hint_lower for kw in ("план", "plan", "подзадач", "subtask")):
                sections.append("format_plan")

        return sections

    def load_custom_prompt(self, data_root: Path) -> str:
        """Загрузить пользовательский system_prompt.md."""
        try:
            custom_path = data_root / "_config" / "system_prompt.md"
            if custom_path.exists():
                text = custom_path.read_text(encoding="utf-8").strip()
                if text:
                    return (
                        f"\n== USER INSTRUCTIONS ==\n"
                        f"{text}\n"
                        f"== END INSTRUCTIONS ==\n"
                    )
        except Exception:
            pass
        return ""

    # ── InstructionIndex integration ──

    def wire_instruction_index(self, instruction_index) -> None:
        """Подключить InstructionIndex для RAG-driven выбора секций.

        Args:
            instruction_index: InstructionIndex instance
        """
        self._instruction_index = instruction_index

    def wire_error_learner(self, error_learner) -> None:
        """Attach ErrorLearner for recent-failure prompt preambles."""
        self._error_learner = error_learner

    def build_dynamic(self, query: str, *,
                      budget: int = 4000,
                      mode: str = "chat",
                      extra_sections: Optional[list[str]] = None,
                      **kwargs) -> str:
        """Собрать промпт с RAG-driven выбором секций.

        Если InstructionIndex подключён и готов — использует семантический
        поиск для выбора релевантных секций. Иначе — fallback на
        get_dynamic_sections() (keyword matching).

        Args:
            query: текст запроса пользователя
            budget: бюджет токенов для инструкций
            mode: режим работы (chat, task, reflect, ...)
            extra_sections: секции для принудительного включения
            **kwargs: переменные для подстановки

        Returns:
            Собранный system prompt
        """
        idx = self._instruction_index

        if idx and idx.card_count > 0:
            # Keyword-matched dynamic sections → force into RAG prompt
            # RAG может не найти секцию семантически, но ключевые слова
            # (напр. "копилот" → rules_copilot) должны срабатывать всегда
            merged = list(extra_sections or [])
            hint_lower = query.lower() if query else ""
            if hint_lower:
                for section, keywords in DYNAMIC_SECTIONS.items():
                    if section not in merged and any(
                        kw in hint_lower for kw in keywords
                    ):
                        merged.append(section)
            return idx.build_prompt(
                query, budget=budget, mode=mode,
                extra_sections=merged or None, **kwargs,
            )

        # Fallback: keyword-based dynamic sections
        sections = self.get_dynamic_sections(query)
        if extra_sections:
            for s in extra_sections:
                if s not in sections:
                    sections.append(s)
        return self.build(sections, **kwargs)
