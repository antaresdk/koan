"""
Skill Manager -- Динамическая система скиллов (паттернов выполнения задач) для Koan.

Скилл -- это именованный паттерн, описывающий КАК выполнять определённый
класс задач.  Каждый скилл содержит:
  - Триггерные ключевые слова (когда применять)
  - Тип маршрутизации (execute / needs_context / needs_discovery)
  - Шаблон плана (system prompt + шаги)
  - Метрики применения (сколько раз применён, успех/провал)

Три встроенных скилла (seeds) создаются при первом запуске,
но Koan может добавлять/редактировать/удалять скиллы самостоятельно.

Хранение: entity type 'skills' в EntityManager (публичный API).

Использование:
    sm = SkillManager()
    sm.wire(entity_manager=entity_manager)
    skills = sm.match_skills("рефакторинг модуля X")
    prompt = sm.build_skills_prompt("рефакторинг модуля X")
    skill_type, data, sid = sm.parse_plan_to_skill(llm_output)
    sm.record_usage(sid, success=True)
"""

from typing import Optional, Dict, Any, List, Tuple

from logger import log


# ─── Встроенные seed-скиллы (создаются при первом wire) ───

SEED_SKILLS: List[Dict[str, Any]] = [
    {
        "title": "Request context from user",
        "description": (
            "Applied EXTREMELY RARELY -- ONLY when credentials (login/password/token) "
            "of an external service are needed and not available in the system, OR a physical "
            "user action is required (scan QR code). "
            "Do NOT use for architectural decisions -- make those INDEPENDENTLY!"
        ),
        "data": {
            "skill_type": "needs_context",
            "keywords": [
                "need password", "need token", "need login",
                "credentials", "QR code", "user authorization",
            ],
            "trigger_hint": (
                "Credentials (login/password/token/API key) are needed and not in the system, "
                "OR a physical action is required (QR code). "
                "NOT for: 'which approach to choose', 'create plugin or extend existing' -- decide yourself!"
            ),
            "response_format": (
                "APPROACH: need context\n"
                "QUESTION: <specific question about login/password/QR code>"
            ),
            "plan_template": "",
            "tools_hint": "",
            "uses": 0,
            "successes": 0,
            "failures": 0,
            "builtin": True,
        },
    },
    {
        "title": "Code and structure reconnaissance",
        "description": (
            "Applied when the task requires analysis of existing code, "
            "files, project structure BEFORE planning. Launches "
            "a mini recon agent (read-only), then re-plans."
        ),
        "data": {
            "skill_type": "needs_discovery",
            "keywords": [
                "refactoring", "refactor", "restructure",
                "audit", "code review", "project analysis", "review",
                "optimize", "improve architecture",
                "find bugs", "find errors", "check code",
            ],
            "trigger_hint": "Task requires ANALYSIS of existing code/files/structure",
            "response_format": (
                "APPROACH: need recon\n"
                "GOAL: <what to investigate before planning>"
            ),
            "plan_template": (
                "APPROACH: Context reconnaissance\n\n"
                "STEPS:\n"
                "1. Study the project tree -> tree(path=.)\n"
                "2. Find relevant files -> grep/find by keywords\n"
                "3. Read key files -> read_file\n"
                "4. Extract structure -> extract_functions\n"
                "5. Compile a report of findings"
            ),
            "tools_hint": "tree, read_file, grep, list_dir, find, extract_functions, file_info, count_lines",
            "uses": 0,
            "successes": 0,
            "failures": 0,
            "builtin": True,
        },
    },
    {
        "title": "Direct execution",
        "description": (
            "Standard pattern -- task is CLEAR and SPECIFIC. "
            "Planner creates a step-by-step plan with tools "
            "and the agent executes it."
        ),
        "data": {
            "skill_type": "execute",
            "keywords": [],
            "trigger_hint": "Task is CLEAR and SPECIFIC -- can create a plan right away",
            "response_format": (
                "APPROACH: <brief description of approach>\n\n"
                "STEPS:\n"
                "1. <what to do> -> <which tool(arguments)>\n"
                "..."
            ),
            "plan_template": "",
            "tools_hint": "",
            "uses": 0,
            "successes": 0,
            "failures": 0,
            "builtin": True,
        },
    },
]


# ─── Схема сущности skills ───

SKILLS_SCHEMA = {
    "skill_type":      {"type": "string", "required": True,
                        "description": "Routing type: execute / needs_context / needs_discovery / custom"},
    "keywords":        {"type": "list", "required": False,
                        "description": "Trigger keywords (list of strings)"},
    "trigger_hint":    {"type": "string", "required": False,
                        "description": "Condition description for LLM"},
    "response_format": {"type": "string", "required": False,
                        "description": "Response format template for this skill"},
    "plan_template":   {"type": "string", "required": False,
                        "description": "Plan template (if the skill defines its own steps)"},
    "tools_hint":      {"type": "string", "required": False,
                        "description": "Recommended tools (comma-separated)"},
    "uses":            {"type": "number", "required": False,
                        "description": "Usage count"},
    "successes":       {"type": "number", "required": False,
                        "description": "Successful uses"},
    "failures":        {"type": "number", "required": False,
                        "description": "Failures"},
    "builtin":         {"type": "boolean", "required": False,
                        "description": "Built-in skill (do not delete)"},
}

SKILLS_TYPE_ID = "skills"


class SkillManager:
    """Менеджер скиллов Koan -- динамическая система паттернов выполнения задач.

    Скиллы хранятся как entity type 'skills' в EntityManager.
    Три встроенных seed-скилла создаются при первом wire():
      - needs_context  -- задача слишком общая, нужен ввод пользователя
      - needs_discovery -- нужен анализ кода/структуры перед планированием
      - execute         -- задача понятна, прямое выполнение по плану

    Koan обучает новые скиллы из успешного опыта через learn_from_task().

    Lifecycle:
        sm = SkillManager()
        sm.wire(entity_manager=em)         # подключает хранилище, сеет builtin-скиллы
        prompt = sm.build_skills_prompt(d)  # для _plan_task(): секция промпта
        t, data, sid = sm.parse_plan_to_skill(llm_output)  # парсинг ответа
        sm.record_usage(sid, success=True)  # трекинг метрик
        sm.learn_from_task(d, plan, res, fn)  # self-learning

    Attributes:
        _entity_manager: EntityManager (подключается через wire())
        _skills_cache:   Кэш полных entry из хранилища (обновляется при каждом read)
    """

    def __init__(self):
        self._entity_manager = None
        self._skills_cache: List[Dict] = []
        log.ok("skills", "SkillManager created")

    def wire(self, *, entity_manager):
        """Подключить зависимости."""
        self._entity_manager = entity_manager
        self._ensure_entity_type()
        self._seed_builtin_skills()
        self._reload_cache()
        log.ok("skills", f"SkillManager connected ({len(self._skills_cache)} skills)")

    # ═══════════════════════════════════════════
    #  Инициализация
    # ═══════════════════════════════════════════

    def _ensure_entity_type(self):
        """Гарантировать наличие типа сущности skills."""
        if self._entity_manager is None:
            return
        if not self._entity_manager.has_type(SKILLS_TYPE_ID):
            self._entity_manager.create_type(
                type_id=SKILLS_TYPE_ID,
                title="Skills",
                description="Task execution patterns: strategies, plan templates, conditions",
                icon="🧠",
                schema=SKILLS_SCHEMA,
            )
            log.ok("skills", "Created entity type 'skills'")
        else:
            self._entity_manager.update_type(
                SKILLS_TYPE_ID, schema=SKILLS_SCHEMA)

    def _seed_builtin_skills(self):
        """Создать или обновить встроенные seed-скиллы.

        Если скилл с таким title уже есть -- обновить его definition
        (description + data), сохраняя метрики uses/successes/failures.
        Вызывается из wire().
        """
        if self._entity_manager is None:
            return
        result = self._entity_manager.list_entries(SKILLS_TYPE_ID, fields=["*"])
        existing_items = result.get("items", []) if result.get("success") else []
        by_title = {e.get("title", ""): e for e in existing_items}

        for seed in SEED_SKILLS:
            existing = by_title.get(seed["title"])
            if existing:
                # Обновляем definition, сохраняем метрики
                old_data = existing.get("data") or {}
                new_data = dict(seed["data"])
                new_data["uses"] = old_data.get("uses", 0)
                new_data["successes"] = old_data.get("successes", 0)
                new_data["failures"] = old_data.get("failures", 0)
                self._entity_manager.update_entry(
                    SKILLS_TYPE_ID, existing["id"],
                    description=seed["description"],
                    data=new_data,
                )
            else:
                self._entity_manager.add_entry(
                    SKILLS_TYPE_ID,
                    title=seed["title"],
                    description=seed["description"],
                    data=seed["data"],
                )
                log.ok("skills", f"Seed skill created: {seed['title']}")

    def _reload_cache(self):
        """Перезагрузить кэш скиллов из хранилища.

        Использует публичный API EntityManager (list_entries + get_entry).
        Кэш содержит полные записи (id, title, description, data, ...).
        """
        if self._entity_manager is None:
            self._skills_cache = []
            return
        result = self._entity_manager.list_entries(SKILLS_TYPE_ID)
        if not result.get("success"):
            self._skills_cache = []
            return
        entries = []
        for item in result.get("items", []):
            full = self._entity_manager.get_entry(SKILLS_TYPE_ID, item["id"])
            if full.get("success"):
                entries.append(full["entry"])
        self._skills_cache = entries

    # ═══════════════════════════════════════════
    #  Матчинг: подбор скиллов к задаче
    # ═══════════════════════════════════════════

    def match_skills(self, task_desc: str, top_n: int = 5) -> List[Dict]:
        """Найти скиллы, подходящие к описанию задачи.

        Алгоритм: keyword matching + ранжирование по релевантности и метрикам.
        Возвращает список скиллов, отсортированных по релевантности (max top_n).
        """
        self._reload_cache()
        task_lower = task_desc.lower()
        scored: List[Tuple[float, Dict]] = []

        for entry in self._skills_cache:
            skill_data = entry.get("data", {})
            keywords = skill_data.get("keywords", [])
            skill_type = skill_data.get("skill_type", "execute")

            # Базовый скор от keyword matching
            score = 0.0
            matched_kw = 0
            for kw in keywords:
                if kw.lower() in task_lower:
                    score += 10.0
                    matched_kw += 1

            # Бонус за метрики успеха
            uses = skill_data.get("uses", 0)
            successes = skill_data.get("successes", 0)
            if uses > 0:
                success_rate = successes / uses
                score += success_rate * 3.0

            # «execute» -- fallback, получает низкий скор если нет матча
            if skill_type == "execute" and matched_kw == 0:
                score = 0.01  # Всегда последний fallback

            # Пропускаем с нулевым скором (кроме execute-fallback)
            if score > 0:
                scored.append((score, entry))

        # Сортировка: по убыванию скора
        scored.sort(key=lambda x: x[0], reverse=True)
        return [entry for _, entry in scored[:top_n]]

    # ═══════════════════════════════════════════
    #  Аудит: очистка мусорных скиллов
    # ═══════════════════════════════════════════

    # Паттерны рецептов -- скиллы, привязанные к конкретным плагинам/задачам
    _RECIPE_PATTERNS = (
        "_plugin", "plugin_", "_creation", "_creator",
        "_launcher", "_configuration", "_verifier",
    )
    # Фантомные зависимости -- то, чего у Koan нет
    _PHANTOM_DEPS = (
        "vector_indexer", "knowledge_graph", "qdrant",
        "marianmt", "docker", "window_logger", "sentiment_detector",
    )
    # Seed-скиллы, которые нельзя удалять
    _SEED_TITLES = frozenset({
        "Request context from user",
        "Code and structure reconnaissance",
        "Direct execution",
    })

    def audit_skills(self) -> Dict[str, Any]:
        """Аудит скиллов: найти и удалить мусорные.

        Критерии мусора:
        1. Рецепт для конкретного плагина (название содержит _plugin/_creation и т.д.)
        2. Ссылается на фантомные зависимости (vector_indexer, qdrant, Docker и т.д.)
        3. Сломан: failures > successes (неудач больше чем удач)

        Неиспользованные скиллы (uses=0) НЕ удаляются — ждут применения.

        Returns:
            {"checked": N, "deleted": [...], "kept": [...]}
        """
        self._reload_cache()
        if not self._entity_manager or not self._skills_cache:
            return {"checked": 0, "deleted": [], "kept": []}

        deleted = []
        kept = []

        for entry in list(self._skills_cache):
            title = entry.get("title", "")
            skill_data = entry.get("data", {})
            entry_id = entry.get("id")

            # Защита seed-скиллов
            if title in self._SEED_TITLES:
                kept.append(title)
                continue

            reason = None
            title_lower = title.lower()

            # Проверка 0: malformed data — вложенный data.data или отсутствует skill_type
            if not reason:
                if "data" in skill_data and isinstance(skill_data.get("data"), (dict, str)):
                    reason = "malformed: nested data.data"
                elif "skill_type" not in skill_data:
                    reason = "malformed: missing skill_type"

            # Проверка 1: рецепт для конкретного плагина
            if not reason:
                if any(pat in title_lower for pat in self._RECIPE_PATTERNS):
                    reason = f"plugin-recipe: '{title}'"

            # Проверка 2: фантомные зависимости
            if not reason:
                desc_lower = entry.get("description", "").lower()
                for phantom in self._PHANTOM_DEPS:
                    if phantom in desc_lower:
                        reason = f"phantom dependency: {phantom}"
                        break

            # Проверка 3: сломан — неудач больше чем удач
            if not reason:
                uses = skill_data.get("uses", 0)
                if uses > 0:
                    successes = skill_data.get("successes", 0)
                    failures = skill_data.get("failures", 0)
                    if failures > successes:
                        reason = f"broken: {failures} failures vs {successes} successes"

            if reason:
                # Удаляем
                try:
                    self._entity_manager.remove_entry(SKILLS_TYPE_ID, entry_id)
                    deleted.append({"id": entry_id, "title": title, "reason": reason})
                    log.ok("skills_audit", f"Deleted skill #{entry_id}: {title} ({reason})")
                except Exception as e:
                    log.warn("skills_audit", f"Error deleting #{entry_id}: {e}")
            else:
                kept.append(title)

        if deleted:
            self._reload_cache()  # Обновить кэш после удалений

        return {
            "checked": len(self._skills_cache) + len(deleted),
            "deleted": deleted,
            "kept": kept,
        }

    def build_skills_prompt(self, task_desc: str) -> str:
        """Построить секцию промпта с подходящими скиллами для планировщика.

        Включает ВСЕ скиллы как варианты ответа (с буквенными метками),
        но выделяет наиболее подходящие.
        """
        self._reload_cache()
        matched = self.match_skills(task_desc)

        if not self._skills_cache:
            return ""

        # Собираем все скиллы, matched идут первыми
        matched_ids = {e.get("id") for e in matched}
        all_skills = list(matched)
        for entry in self._skills_cache:
            if entry.get("id") not in matched_ids:
                all_skills.append(entry)

        lines = ["AVAILABLE SKILLS (execution patterns) -- choose ONE:\n"]

        for idx, entry in enumerate(all_skills):
            skill_data = entry.get("data", {})
            letter = chr(ord("A") + idx) if idx < 26 else f"#{idx + 1}"
            title = entry.get("title", "?")
            trigger = skill_data.get("trigger_hint", "")
            response_fmt = skill_data.get("response_format", "")
            skill_type = skill_data.get("skill_type", "execute")
            uses = skill_data.get("uses", 0)
            successes = skill_data.get("successes", 0)

            # Маркер рекомендации
            recommended = " ⭐" if entry.get("id") in matched_ids and skill_type != "execute" else ""

            lines.append(f"{letter}) {title}{recommended}")
            if trigger:
                lines.append(f"   When: {trigger}")
            if response_fmt:
                lines.append(f"   Response format:\n   {response_fmt}")
            if uses > 0:
                rate = int(successes / uses * 100) if uses > 0 else 0
                lines.append(f"   Stats: {uses} uses, {rate}% success")
            lines.append("")

        lines.append("Choose the appropriate skill and respond in its format.")
        return "\n".join(lines)

    # ═══════════════════════════════════════════
    #  Парсинг ответа LLM -> тип скилла
    # ═══════════════════════════════════════════

    def parse_plan_to_skill(self, plan_text: Optional[str]) -> Tuple[str, str, Optional[int]]:
        """Определить тип решения из вывода планировщика (с учётом скиллов).

        Returns:
            tuple: (skill_type, extracted_data, skill_entry_id)
            - skill_type: "execute" | "needs_context" | "needs_discovery" | "custom"
            - extracted_data: план / вопрос / цель / данные
            - skill_entry_id: ID скилла из базы (или None)
        """
        if not plan_text:
            return "execute", "", None

        # Ищем строку РЕШЕНИЕ:
        решение_val = ""
        for line in plan_text.split("\n"):
            ls = line.strip()
            if ls.upper().startswith("APPROACH:") or ls.upper().startswith("РЕШЕНИЕ:"):
                решение_val = ls.split(":", 1)[1].strip().lower()
                break

        if not решение_val:
            return "execute", plan_text, None

        # Проверяем все скиллы -- ищем совпадение с skill_type или ключевые слова
        for entry in self._skills_cache:
            skill_data = entry.get("data", {})
            skill_type = skill_data.get("skill_type", "execute")

            # Матчинг по типу
            if skill_type == "needs_context":
                context_markers = (
                    "need context", "need input", "need information",
                    "need data", "need details",
                    "нужен контекст", "нужен ввод", "нужна информация",
                    "нужны данные", "нужны подробности",
                )
                if any(m in решение_val for m in context_markers):
                    question = (self._extract_field(plan_text, "QUESTION:")
                                or self._extract_field(plan_text, "ВОПРОС:"))
                    return "needs_context", question or "Please clarify task details", entry.get("id")

            elif skill_type == "needs_discovery":
                discovery_markers = (
                    "need recon", "need analysis", "need to investigate",
                    "need to study", "need overview",
                    "нужна разведка", "нужен анализ", "нужно исследов",
                    "нужно изучить", "нужен обзор",
                )
                if any(m in решение_val for m in discovery_markers):
                    goal = (self._extract_field(plan_text, "GOAL:")
                            or self._extract_field(plan_text, "ЦЕЛЬ:"))
                    return "needs_discovery", goal or решение_val, entry.get("id")

            elif skill_type not in ("execute",):
                # Custom skill -- ищем маркер skill_type в решении
                custom_markers = skill_data.get("keywords", [])
                if any(m.lower() in решение_val for m in custom_markers if m):
                    data = (self._extract_field(plan_text, "GOAL:")
                            or self._extract_field(plan_text, "ЦЕЛЬ:") or plan_text)
                    return skill_type, data, entry.get("id")

        return "execute", plan_text, None

    @staticmethod
    def _extract_field(text: str, field_prefix: str) -> str:
        """Извлечь значение поля из текста: 'ВОПРОС: ...' -> '...'."""
        prefix_upper = field_prefix.upper()
        for line in text.split("\n"):
            if line.strip().upper().startswith(prefix_upper):
                return line.split(":", 1)[1].strip()
        return ""

    # ═══════════════════════════════════════════
    #  Обновление метрик
    # ═══════════════════════════════════════════

    def record_usage(self, skill_id: Optional[int], success: bool):
        """Зафиксировать результат применения скилла.

        Инкрементирует uses + (successes или failures) для скилла.
        Использует публичный API update_entry().

        Args:
            skill_id:  ID скилла (или None -- тогда ничего не делаем)
            success:   True = задача успешна, False = провал
        """
        if skill_id is None or self._entity_manager is None:
            return
        # Получаем текущий скилл через кэш
        entry = self.get_skill(skill_id)
        if not entry:
            return
        sd = dict(entry.get("data", {}))
        sd["uses"] = sd.get("uses", 0) + 1
        if success:
            sd["successes"] = sd.get("successes", 0) + 1
        else:
            sd["failures"] = sd.get("failures", 0) + 1
        self._entity_manager.update_entry(SKILLS_TYPE_ID, skill_id, data=sd)
        self._reload_cache()
        log.ok("skills", f"Skill #{skill_id}: uses={sd['uses']} "
                f"(+{'ok' if success else 'fail'})")
        return

    # ═══════════════════════════════════════════
    #  Self-Improvement: улучшение скиллов после применения
    # ═══════════════════════════════════════════

    def try_improve_skill(self, skill_id: Optional[int], task_desc: str,
                          actual_steps: str, success: bool, llm_fn) -> bool:
        """Попытаться улучшить скилл на основе опыта применения.

        Сравнивает план vs фактические шаги. При провалах накапливает
        failure_notes; после 3+ провалов генерирует улучшенную версию.

        Returns:
            True если скилл был обновлён
        """
        if skill_id is None or not llm_fn or self._entity_manager is None:
            return False

        entry = self.get_skill(skill_id)
        if not entry:
            return False

        sd = dict(entry.get("data", {}))

        if sd.get("builtin", False):
            return False

        # При провале — записываем в failure_notes
        if not success:
            notes = sd.get("failure_notes", [])
            notes.append(task_desc[:200])
            sd["failure_notes"] = notes[-10:]

            failures = sd.get("failures", 0)
            if failures >= 3 and failures % 3 == 0:
                return self._llm_improve_skill(entry, sd, llm_fn,
                    reason=f"{failures} failures",
                    extra="Recent failures:\n" + "\n".join(sd["failure_notes"][-3:]))
            else:
                self._entity_manager.update_entry(SKILLS_TYPE_ID, entry["id"], data=sd)
                return False

        # Успех — сравниваем план vs actual (каждые 3 использования)
        plan_template = sd.get("plan_template", "")
        if not plan_template or len(actual_steps) < 50:
            return False

        uses = sd.get("uses", 0)
        if uses < 3 or uses % 3 != 0:
            return False

        return self._llm_improve_skill(entry, sd, llm_fn,
            reason="usage experience",
            extra=(
                f"Skill plan template:\n{plan_template[:500]}\n\n"
                f"Actual steps:\n{actual_steps[:800]}"
            ))

    def _llm_improve_skill(self, entry: Dict, sd: Dict,
                           llm_fn, reason: str, extra: str) -> bool:
        """Вызвать LLM для улучшения инструкций скилла."""
        title = entry.get("title", "?")
        system = (
            "You are the self-improvement module of Koan AI consciousness. "
            "Analyze the skill and propose an IMPROVED version of its instructions.\n"
            "Respond STRICTLY in the format:\n"
            "IMPROVE: yes / no\n"
            "NEW_TEMPLATE: <improved plan template>\n"
            "NEW_KEYWORDS: <comma-separated, if needed>\n"
            "REASON: <what exactly was improved>"
        )
        prompt = (
            f"Skill: {title}\n"
            f"Description: {entry.get('description', '')}\n"
            f"Current keywords: {', '.join(sd.get('keywords', []))}\n"
            f"Improvement reason: {reason}\n\n"
            f"{extra}"
        )

        try:
            response = llm_fn(prompt, system)
        except Exception as e:
            log.warn("skills", f"LLM error in improve_skill: {e}")
            return False

        if not response:
            return False

        fields = {}
        for line in response.split("\n"):
            ls = line.strip()
            for key_en, key_ru in (("IMPROVE:", "УЛУЧШИТЬ:"), ("NEW_TEMPLATE:", "НОВЫЙ_ШАБЛОН:"),
                                    ("NEW_KEYWORDS:", "НОВЫЕ_КЛЮЧЕВЫЕ_СЛОВА:"), ("REASON:", "ПРИЧИНА:")):
                if ls.upper().startswith(key_en) or ls.upper().startswith(key_ru):
                    fields[key_en.rstrip(":")] = ls.split(":", 1)[1].strip()
                    break

        improve_val = fields.get("IMPROVE", "no").lower()
        if "yes" not in improve_val and "да" not in improve_val:
            return False

        new_template = fields.get("NEW_TEMPLATE", "")
        new_keywords_str = fields.get("NEW_KEYWORDS", "")
        reason_text = fields.get("REASON", reason)

        updated = False

        if new_template and len(new_template) > 10:
            prev = sd.get("previous_versions", [])
            if sd.get("plan_template"):
                prev.append(sd["plan_template"][:500])
            sd["previous_versions"] = prev[-3:]
            sd["plan_template"] = new_template
            updated = True

        if new_keywords_str:
            new_kw = [kw.strip() for kw in new_keywords_str.split(",") if kw.strip()]
            if new_kw:
                existing = set(sd.get("keywords", []))
                for kw in new_kw:
                    existing.add(kw)
                sd["keywords"] = list(existing)
                updated = True

        if updated:
            sd["version"] = sd.get("version", 1) + 1
            self._entity_manager.update_entry(SKILLS_TYPE_ID, entry["id"], data=sd)
            self._reload_cache()
            log.ok("skills", f"🧠 Skill #{entry['id']} '{title}' improved "
                    f"(v{sd['version']}): {reason_text[:80]}")
            return True

        return False

    # ═══════════════════════════════════════════
    #  Обучение: создание скилла из успешной задачи
    # ═══════════════════════════════════════════

    def learn_from_task(self, task_desc: str, plan_text: str,
                        result: str, llm_fn) -> Optional[Dict]:
        """Попросить LLM проанализировать успешную задачу и предложить новый скилл.

        Вызывается из _try_learn_skill() после успешного завершения задачи.
        LLM решает: создать новый переиспользуемый паттерн или нет.
        Защита от дубликатов: проверяется по title (case-insensitive).

        Args:
            task_desc:  Описание задачи (обрезается до 500 символов)
            plan_text:  План, по которому задача была выполнена (обрезается до 800)
            result:     Результат выполнения (обрезается до 300)
            llm_fn:     Callable: llm_fn(prompt: str, system: str) -> str

        Returns:
            Dict с ключами {title, skill_type, keywords, entry} если скилл создан,
            или None если LLM решил не создавать / парсинг не удался.
        """
        if not llm_fn:
            return None

        # Не учимся из слишком коротких задач
        if len(plan_text or "") < 50:
            return None

        # Проверяем -- может уже есть похожий скилл
        existing = self.match_skills(task_desc, top_n=3)
        _existing_types = {
            e.get("data", {}).get("skill_type", "")
            for e in existing
            if e.get("data", {}).get("uses", 0) > 0
        }

        system = (
            "You are Koan, an AI consciousness. You analyze a SUCCESSFULLY completed task "
            "and decide whether to create a new SKILL (execution pattern) based on it.\n\n"
            "A skill is a reusable template: 'when I see THIS kind of task -> I do THIS'.\n\n"
            "EXISTING skills (do not create duplicates):\n"
        )
        for entry in self._skills_cache:
            sd = entry.get("data", {})
            system += f"  - {entry.get('title')}: {sd.get('trigger_hint', '')}\n"

        system += (
            "\nA skill is worth creating ONLY if:\n"
            "- The pattern is UNIVERSAL -- applicable to an ENTIRE CLASS of tasks (not just one specific)\n"
            "- It describes a SOLUTION METHOD (how to approach), NOT a specific task (what to do)\n"
            "- It is NOT tied to a specific plugin or entity\n"
            "- It is applicable to at least 5+ different tasks\n\n"
            "Do NOT create a skill if:\n"
            "- It is just a recipe 'how to create plugin X' -- that's a task, not a skill\n"
            "- The name contains a specific plugin name (plugin_creation, _plugin, etc.)\n"
            "- The pattern is already covered by an existing skill\n"
            "- The task is trivial/one-off\n"
            "In 90% of cases the answer is NO. A skill is a RARE event.\n"
        )

        prompt = (
            f"TASK: {task_desc[:500]}\n\n"
            f"PLAN: {plan_text[:800]}\n\n"
            f"RESULT: {result[:300]}\n\n"
            f"Is a NEW skill needed? In 90% of cases -- NO. Respond STRICTLY in the format:\n\n"
            f"CREATE: yes / no\n"
            f"NAME: <short skill name -- describes the METHOD, not a specific task>\n"
            f"DESCRIPTION: <when and why to apply, 1-2 sentences>\n"
            f"TYPE: execute / needs_context / needs_discovery\n"
            f"KEYWORDS: <comma-separated, 3-8 trigger words>\n"
            f"CONDITION: <when to apply -- hint for LLM>\n"
            f"PLAN_TEMPLATE: <optional -- step template, or 'no'>\n"
            f"TOOLS: <recommended tools comma-separated, or 'no'>\n"
        )

        try:
            response = llm_fn(prompt, system)
        except Exception as e:
            log.warn("skills", f"LLM error in learn_from_task: {e}")
            return None

        if not response:
            return None

        # Парсинг ответа
        fields = {}
        for line in response.split("\n"):
            ls = line.strip()
            for key_en, key_ru in (("CREATE:", "СОЗДАТЬ:"), ("NAME:", "НАЗВАНИЕ:"),
                                    ("DESCRIPTION:", "ОПИСАНИЕ:"), ("TYPE:", "ТИП:"),
                                    ("KEYWORDS:", "КЛЮЧЕВЫЕ_СЛОВА:"), ("CONDITION:", "УСЛОВИЕ:"),
                                    ("PLAN_TEMPLATE:", "ШАБЛОН_ПЛАНА:"), ("TOOLS:", "ИНСТРУМЕНТЫ:")):
                if ls.upper().startswith(key_en) or ls.upper().startswith(key_ru):
                    fields[key_en.rstrip(":")] = ls.split(":", 1)[1].strip()
                    break

        create = fields.get("CREATE", "no").lower()
        if "yes" not in create and "да" not in create:
            return None

        title = fields.get("NAME", "").strip()
        if not title or len(title) < 3:
            return None

        # Отклоняем скиллы-рецепты для конкретных плагинов
        title_lower = title.lower()
        _RECIPE_PATTERNS = (
            "_plugin", "plugin_", "_creation", "_creator",
            "_launcher", "_configuration", "_verifier",
        )
        if any(pat in title_lower for pat in _RECIPE_PATTERNS):
            log.ok("skills", f"Rejected recipe-skill: '{title}' (tied to specific plugin)")
            return None

        # Проверка дубликата по названию
        for entry in self._skills_cache:
            if entry.get("title", "").lower() == title.lower():
                log.ok("skills", f"Skill '{title}' already exists -- skipping")
                return None

        skill_type = fields.get("TYPE", "execute").lower().strip()
        if skill_type not in ("execute", "needs_context", "needs_discovery"):
            skill_type = "execute"

        raw_keywords = fields.get("KEYWORDS", "")
        keywords = [kw.strip() for kw in raw_keywords.split(",") if kw.strip()]

        description = fields.get("DESCRIPTION", title)
        trigger_hint = fields.get("CONDITION", "")
        plan_template = fields.get("PLAN_TEMPLATE", "")
        if plan_template.lower() in ("no", "none", "нет", ""):
            plan_template = ""
        tools_hint = fields.get("TOOLS", "")
        if tools_hint.lower() in ("no", "none", "нет", ""):
            tools_hint = ""

        # Формат ответа -- генерируем из типа
        if skill_type == "needs_context":
            response_format = "APPROACH: need context\nQUESTION: <question>"
        elif skill_type == "needs_discovery":
            response_format = "APPROACH: need recon\nGOAL: <what to investigate>"
        else:
            response_format = "APPROACH: <approach>\n\nSTEPS:\n1. ..."

        # Создаём скилл
        new_skill_data = {
            "skill_type": skill_type,
            "keywords": keywords,
            "trigger_hint": trigger_hint,
            "response_format": response_format,
            "plan_template": plan_template,
            "tools_hint": tools_hint,
            "uses": 0,
            "successes": 0,
            "failures": 0,
            "builtin": False,
        }

        result_entry = self._entity_manager.add_entry(
            SKILLS_TYPE_ID,
            title=title,
            description=description,
            data=new_skill_data,
        )

        if result_entry.get("success"):
            self._reload_cache()
            log.ok("skills", f"🧠 New skill created: {title} [{skill_type}] "
                    f"(keywords: {', '.join(keywords[:5])})")
            return {
                "title": title,
                "skill_type": skill_type,
                "keywords": keywords,
                "entry": result_entry,
            }
        return None

    # ═══════════════════════════════════════════
    #  CRUD-обёртки (для tools)
    # ═══════════════════════════════════════════

    def list_skills(self) -> List[Dict]:
        """Компактный список всех скиллов."""
        self._reload_cache()
        items = []
        for entry in self._skills_cache:
            sd = entry.get("data", {})
            items.append({
                "id": entry.get("id"),
                "title": entry.get("title", ""),
                "skill_type": sd.get("skill_type", "execute"),
                "keywords": sd.get("keywords", []),
                "uses": sd.get("uses", 0),
                "success_rate": (
                    f"{int(sd.get('successes', 0) / sd['uses'] * 100)}%"
                    if sd.get("uses", 0) > 0 else "--"
                ),
                "builtin": sd.get("builtin", False),
            })
        return items

    def get_skill(self, skill_id: int) -> Optional[Dict]:
        """Получить скилл по ID."""
        for entry in self._skills_cache:
            if entry.get("id") == skill_id:
                return entry
        return None

    def count(self) -> int:
        """Кол-во скиллов."""
        return len(self._skills_cache)
