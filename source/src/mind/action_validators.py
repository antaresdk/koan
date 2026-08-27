"""
action_validators.py — гибридная валидация ответов LLM (код + LLM).

Четыре уровня:
  1. ФОРМАТ  (код, 0 токенов) — парсится ли ответ, есть ли обязательные поля
  2. ДОПУСТИМОСТЬ (код, 0 токенов) — значения в пределах нормы
  3. ЭВРИСТИКИ (код, 0 токенов) — длина, шаблонность, дубликаты
  4. СЕМАНТИКА  (LLM, ~300 токенов) — осмысленность, релевантность теме

Каждый валидатор возвращает ValidationResult.
Если needs_llm=True — вызывающий код должен дополнительно вызвать llm_validate().
"""

import re
from dataclasses import dataclass
from typing import Optional, Dict, List, Any, Callable


# ─── Результат валидации ────────────────────────────────────────────

@dataclass
class ValidationResult:
    """Результат валидации ответа LLM."""
    ok: bool
    data: Optional[Dict[str, Any]] = None       # Распарсенные данные (если ok)
    retry_hint: Optional[str] = None             # Подсказка для retry (если не ok)
    needs_llm: bool = False                      # Нужна ли LLM-валидация следующим шагом
    llm_check: Optional[str] = None              # Вопрос для LLM-валидатора


# ─── Шаблонные фразы (эвристика уровня 3) ──────────────────────────

# Фразы, которые слабые модели вставляют вместо реальных мыслей
_TEMPLATE_PHRASES_RU = [
    "в данной статье рассматривается",
    "в этой статье рассматривается",
    "статья рассматривает",
    "рассмотрим основные аспекты",
    "рассмотрим подробнее",
    "давайте рассмотрим",
    "является важным аспектом",
    "играет важную роль",
    "представляет собой",
    "в современном мире",
    "в настоящее время",
    "таким образом, можно сделать вывод",
    "подводя итоги",
    "в заключение можно сказать",
    "необходимо отметить, что",
    "следует подчеркнуть",
    "стоит отметить",
    "как известно",
    "не секрет, что",
    "очевидно, что",
]

_TEMPLATE_PHRASES_EN = [
    "in this article",
    "this article covers",
    "let's explore",
    "it's worth noting",
    "in conclusion",
    "as we can see",
    "in today's world",
    "it is important to note",
    "article title",
    "key points here",
    "summary of article",
    "title of the article",
]

# Маркеры незаполненных шаблонов
_PLACEHOLDER_MARKERS = [
    "[title]", "[summary]", "[key points]", "[название]",
    "[категория]", "[содержание]", "название статьи",
    "краткое описание", "заголовок статьи",
]


def is_obvious_template(text: str) -> bool:
    """Эвристика: текст — шаблонный мусор, а не реальная мысль.

    Проверяет наличие шаблонных фраз и плейсхолдеров.
    Не ловит ВСЁ (для этого нужен уровень 4 — LLM),
    но ловит очевидные случаи бесплатно.
    """
    if not text or len(text) < 10:
        return True
    lower = text.lower().strip()

    # Плейсхолдеры — точно шаблон
    for marker in _PLACEHOLDER_MARKERS:
        if marker.lower() in lower:
            return True

    # Считаем шаблонные фразы
    template_hits = 0
    for phrase in _TEMPLATE_PHRASES_RU:
        if phrase in lower:
            template_hits += 1
    for phrase in _TEMPLATE_PHRASES_EN:
        if phrase in lower:
            template_hits += 1

    # 2+ шаблонных фразы в одном тексте — точно мусор
    if template_hits >= 2:
        return True

    # 1 шаблонная фраза в коротком тексте (<300 символов) — подозрительно
    if template_hits >= 1 and len(lower) < 300:
        return True

    return False


def _is_empty_value(val: str) -> bool:
    """Проверка что значение — «пустое» (нет, -, пусто)."""
    return val.lower().strip() in ("нет", "нет.", "-", "", "—", "none", "n/a")


def _count_cyrillic_ratio(text: str) -> float:
    """Доля кириллических букв среди всех букв."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    cyrillic = sum(1 for c in letters if '\u0400' <= c <= '\u04ff')
    return cyrillic / len(letters)


# ─── Валидатор: reflect ─────────────────────────────────────────────

# Категории из constants.py
REFLECTION_CATEGORIES = {
    # From constants.py (canonical) — shown to LLM in prompt
    "пользователь", "ресурсы", "автоматизация", "инструменты", "интеграции",
    "ошибки", "знания", "навыки", "инициатива", "контекст",
    "api", "здоровье", "инсайты", "уведомления", "оптимизация",
    # Legacy categories (still valid in existing data)
    "архитектура", "ux", "надёжность", "идеи", "производительность",
    "организация", "безопасность", "паттерны", "саморазвитие",
    "креатив", "плагины", "свободная мысль", "ретроспектива",
}


# Mapping of English categories to Russian (for bilingual support)
_CATEGORY_EN_TO_RU = {
    "architecture": "архитектура", "reliability": "надёжность",
    "ideas": "идеи", "performance": "производительность",
    "organization": "организация", "security": "безопасность",
    "patterns": "паттерны", "self-development": "саморазвитие",
    "integrations": "интеграции", "creativity": "креатив",
    "tools": "инструменты", "plugins": "плагины", "errors": "ошибки",
    "free thought": "свободная мысль", "insights": "инсайты",
    "retrospective": "ретроспектива", "knowledge": "знания",
    # New categories from constants.py
    "user": "пользователь", "resources": "ресурсы",
    "automation": "автоматизация", "skills": "навыки",
    "initiative": "инициатива", "context": "контекст",
    "health": "здоровье", "notifications": "уведомления",
    "optimization": "оптимизация",
}


def validate_reflect_result(response: str, topic: str = "") -> ValidationResult:
    """Валидация размышления: формат → допустимость → эвристики → LLM.

    Парсит формат CATEGORY/TITLE/THOUGHT/RATING/TASK (bilingual: EN + RU).
    Возвращает needs_llm=True если эвристики прошли (уровень 4 нужен).
    """
    if not response or not response.strip():
        return ValidationResult(
            ok=False,
            retry_hint="Empty response. Respond in format: CATEGORY: ... TITLE: ... THOUGHT: ... RATING: ... TASK: ..."
        )

    # ── Уровень 1: формат (bilingual) ──
    lines = response.strip().split("\n")
    category = None
    title = None
    thought_lines = []
    quality = None
    task_text = None
    in_thought = False

    for line in lines:
        ls = line.strip()
        upper = ls.upper()
        if upper.startswith("CATEGORY:") or upper.startswith("КАТЕГОРИЯ:"):
            category = ls.split(":", 1)[1].strip().lower()
            in_thought = False
        elif upper.startswith("TITLE:") or upper.startswith("НАЗВАНИЕ:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                title = val
            in_thought = False
        elif upper.startswith("THOUGHT:") or upper.startswith("МЫСЛЬ:"):
            val = ls.split(":", 1)[1].strip()
            if val:
                thought_lines.append(val)
            in_thought = True
        elif upper.startswith("RATING:") or upper.startswith("ОЦЕНКА:"):
            quality = ls.split(":", 1)[1].strip().lower()
            in_thought = False
        elif upper.startswith("TASK:") or upper.startswith("ЗАДАЧА:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                task_text = val
            in_thought = False
        elif in_thought and ls:
            thought_lines.append(ls)

    thought = " ".join(thought_lines).strip()

    # Обязательные поля: категория + мысль
    if not category and not thought:
        return ValidationResult(
            ok=False,
            retry_hint=(
                "Could not parse response. Respond STRICTLY in format:\n"
                "CATEGORY: <one of: архитектура, ux, надёжность, идеи, ...>\n"
                "TITLE: <heading 3-8 words>\n"
                "THOUGHT: <2-5 sentences>\n"
                "RATING: important / normal / minor\n"
                "TASK: <action starting with verb> or none"
            )
        )

    # ── Уровень 2: допустимость ──
    # Normalize English category to Russian
    if category and category not in REFLECTION_CATEGORIES:
        normalized = _CATEGORY_EN_TO_RU.get(category)
        if normalized:
            category = normalized

    if category and category not in REFLECTION_CATEGORIES:
        return ValidationResult(
            ok=False,
            retry_hint=(
                f"Category '{category}' does not exist. "
                f"Valid: {', '.join(sorted(REFLECTION_CATEGORIES))}"
            )
        )

    if quality and quality not in ("important", "normal", "minor"):
        return ValidationResult(
            ok=False,
            retry_hint="RATING must be: important, normal or minor"
        )

    # ── Уровень 3: эвристики ──
    if len(thought) < 80:
        return ValidationResult(
            ok=False,
            retry_hint="Reflection too short. Expand your thought (minimum 2-3 sentences)."
        )

    if is_obvious_template(thought):
        return ValidationResult(
            ok=False,
            retry_hint="Response contains template phrases. Think more specifically about the topic."
        )

    # ── Уровни 1-3 пройдены, собираем данные ──
    parsed = {
        "category": category or "свободная мысль",
        "title": title,
        "thought": thought,
        "quality": quality or "normal",
        "task": task_text,
    }

    # ── Уровень 4: семантика (LLM) ──
    return ValidationResult(
        ok=True,
        data=parsed,
        needs_llm=True,
        llm_check=(
            f"Тема размышления: {topic or 'свободная'}\n"
            f"Текст: {thought[:500]}\n"
            f"Вопрос: текст содержит конкретные мысли по теме, "
            f"или это общие слова, которые подошли бы к любой теме?"
        ),
    )


# ─── Валидатор: review ──────────────────────────────────────────────

def validate_review_result(response: str, review_type: str = "reflection") -> ValidationResult:
    """Валидация ревью: формат → допустимость. Только код, без LLM.

    Для reflection: РЕШЕНИЕ/ПРИЧИНА/ЗАДАЧА/ПАМЯТЬ/ПРОДОЛЖЕНИЕ/ВОПРОС
    Для task: РЕШЕНИЕ/АНАЛИЗ/ПРИЧИНА/ЗАДАЧА/ВОПРОС
    """
    if not response or not response.strip():
        return ValidationResult(
            ok=False,
            retry_hint="Empty response. Respond in format: DECISION: approved/rejected REASON: ..."
        )

    # ── Уровень 1: формат (bilingual EN + RU) ──
    decision = None
    reason = None
    task_text = None
    memory_text = None
    continuation = None
    question = None
    analysis = None

    for line in response.split("\n"):
        ls = line.strip()
        upper = ls.upper()
        if upper.startswith("DECISION:") or upper.startswith("РЕШЕНИЕ:"):
            val = ls.split(":", 1)[1].strip().lower()
            if "approv" in val or "одобр" in val:
                decision = "approved"
            elif "ask" in val or "спрос" in val:
                decision = "ask"
            elif "rework" in val or "дораб" in val:
                decision = "rework"
            elif "reject" in val or "отклон" in val:
                decision = "rejected"
            else:
                decision = "rejected"
        elif upper.startswith("REASON:") or upper.startswith("ПРИЧИНА:"):
            reason = ls.split(":", 1)[1].strip()
        elif upper.startswith("ANALYSIS:") or upper.startswith("АНАЛИЗ:"):
            analysis = ls.split(":", 1)[1].strip()
        elif upper.startswith("TASK:") or upper.startswith("ЗАДАЧА:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                task_text = val
        elif upper.startswith("MEMORY:") or upper.startswith("ПАМЯТЬ:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                memory_text = val
        elif upper.startswith("CONTINUATION:") or upper.startswith("ПРОДОЛЖЕНИЕ:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                continuation = val
        elif upper.startswith("QUESTION:") or upper.startswith("ВОПРОС:"):
            val = ls.split(":", 1)[1].strip()
            if not _is_empty_value(val):
                question = val

    if not decision:
        return ValidationResult(
            ok=False,
            retry_hint=(
                "DECISION not found. Respond strictly in format:\n"
                "DECISION: approved / rejected / ask\n"
                "REASON: <justification>\n"
                "TASK: <action> or none"
            )
        )

    # ── Уровень 2: допустимость ──
    valid_decisions = {"approved", "rejected", "ask"}
    if review_type == "task":
        valid_decisions.add("rework")

    if decision not in valid_decisions:
        return ValidationResult(
            ok=False,
            retry_hint=f"DECISION '{decision}' invalid. Valid: approved, rejected, ask"
        )

    # ── Уровень 3: эвристики ──
    if not reason or len(reason) < 15:
        return ValidationResult(
            ok=False,
            retry_hint="Provide a specific REASON for the decision (at least 1 full sentence)."
        )

    if decision == "ask" and not question:
        return ValidationResult(
            ok=False,
            retry_hint="When DECISION: ask, you must specify QUESTION."
        )

    if decision == "rework" and not task_text:
        return ValidationResult(
            ok=False,
            retry_hint="When DECISION: rework, you must specify TASK with concrete action."
        )

    # ── Всё ok (LLM не нужна — формат жёсткий) ──
    parsed = {
        "decision": decision,
        "reason": reason,
        "task": task_text,
        "memory": memory_text,
        "continuation": continuation,
        "question": question,
        "analysis": analysis,
    }

    return ValidationResult(ok=True, data=parsed)


# ─── Валидатор: learn ────────────────────────────────────────────────

# Допустимые категории для знаний
LEARN_CATEGORIES = {
    # English (from learn prompt)
    "python", "ai", "ml", "ux", "security", "automation",
    "web", "architecture", "devops", "databases", "other",
    "api", "testing", "tools", "networking", "algorithms",
    "productivity",
    # Russian equivalents (model may respond in either)
    "безопасность", "автоматизация", "веб", "архитектура",
    "базы данных", "другое", "тестирование", "инструменты",
    "сети", "алгоритмы", "продуктивность",
}


def validate_learn_result(response: str, topic: str = "") -> ValidationResult:
    """Валидация знания: формат → эвристики → LLM.

    Парсит: НАЗВАНИЕ/КАТЕГОРИЯ/СОДЕРЖАНИЕ/РЕЗЮМЕ/ТЕЗИСЫ/ПРИМЕНЕНИЕ/КАЧЕСТВО.
    """
    if not response or not response.strip():
        return ValidationResult(
            ok=False,
            retry_hint=(
                "Empty response. Respond in format:\n"
                "TITLE: <heading>\nCATEGORY: <category>\n"
                "CONTENT:\n<detailed text>\nSUMMARY: <3-5 sentences>"
            )
        )

    # ── Уровень 1: формат (stateful parser как в learn.py) ──
    knowledge: Dict[str, str] = {}
    current_field = None
    buffer: List[str] = []

    field_map = {
        "TITLE:": "title",       "НАЗВАНИЕ:": "title",
        "CATEGORY:": "category", "КАТЕГОРИЯ:": "category",
        "CONTENT:": "content",   "СОДЕРЖАНИЕ:": "content",
        "SUMMARY:": "summary",   "РЕЗЮМЕ:": "summary",
        "KEY_POINTS:": "key_points", "ТЕЗИСЫ:": "key_points",
        "QUALITY:": "quality",   "КАЧЕСТВО:": "quality",
        "APPLICATION:": "application", "ПРИМЕНЕНИЕ:": "application",
    }

    for line in response.split("\n"):
        ls = line.strip()
        # Очистка markdown-артефактов
        ls_clean = re.sub(r'^[#*_\s]*', '', ls).strip()
        ls_clean = re.sub(r'\*+$', '', ls_clean).strip()
        upper = ls_clean.upper()

        matched_field = None
        for header, field_name in field_map.items():
            if upper.startswith(header):
                matched_field = field_name
                break

        if matched_field:
            if current_field and buffer:
                knowledge[current_field] = "\n".join(buffer).strip()
            current_field = matched_field
            val = ls_clean.split(":", 1)[1].strip() if ":" in ls_clean else ""
            # Убираем markdown-обёртки
            val = re.sub(r'^[*_]+|[*_]+$', '', val).strip()
            buffer = [val] if val else []
        elif current_field and ls:
            buffer.append(ls)

    if current_field and buffer:
        knowledge[current_field] = "\n".join(buffer).strip()

    # Обязательное поле: content или хотя бы summary
    content = knowledge.get("content", "")
    summary = knowledge.get("summary", "")

    if not content and not summary:
        return ValidationResult(
            ok=False,
            retry_hint=(
                "Fields CONTENT or SUMMARY not found. Respond strictly in format:\n"
                "TITLE: ...\nCATEGORY: ...\nCONTENT:\n<detailed text>\n"
                "SUMMARY: <3-5 sentences>"
            )
        )

    # ── Уровень 2: допустимость ──
    quality = knowledge.get("quality", "").lower()
    if quality:
        # Нормализация
        if "высок" in quality or "high" in quality:
            knowledge["quality"] = "high"
        elif "низк" in quality or "low" in quality:
            knowledge["quality"] = "low"
        else:
            knowledge["quality"] = "medium"

    # ── Уровень 3: эвристики ──
    main_text = content or summary
    if len(main_text) < 100:
        return ValidationResult(
            ok=False,
            retry_hint="Content too short (less than 100 chars). Write in more detail."
        )

    if is_obvious_template(main_text):
        return ValidationResult(
            ok=False,
            retry_hint="Text contains template phrases. Retell the essence in your own words."
        )

    # ── Уровень 4: семантика (LLM) ──
    return ValidationResult(
        ok=True,
        data=knowledge,
        needs_llm=True,
        llm_check=(
            f"Тема: {topic}\n"
            f"Извлечённое знание: {main_text[:500]}\n"
            f"Вопрос: это конкретная полезная информация по теме, "
            f"или пересказ очевидного / общие слова?"
        ),
    )


# ─── Валидатор: audit (tool gap detector) ───────────────────────────

def validate_audit_gap_result(response: str) -> ValidationResult:
    """Валидация ответа Tool Gap Detector: формат + допустимость. Без LLM."""
    if not response or not response.strip():
        return ValidationResult(
            ok=False,
            retry_hint=(
                "Empty response. Respond in format:\n"
                "GAP FOUND: yes/no\nTOOL: <snake_case name>\n"
                "DESCRIPTION: <one sentence>\nREASON: <what tasks it solves>"
            )
        )

    # ── Уровень 1: формат ──
    found = None
    tool_name = None
    description = None
    reason = None

    for line in response.splitlines():
        ls = line.strip()
        lower = ls.lower()
        if lower.startswith("gap found:") or lower.startswith("найден гэп:"):
            found = ls.split(":", 1)[-1].strip().lower()
        elif lower.startswith("tool:") or lower.startswith("инструмент:"):
            tool_name = ls.split(":", 1)[-1].strip()
        elif lower.startswith("description:") or lower.startswith("описание:"):
            description = ls.split(":", 1)[-1].strip()
        elif lower.startswith("reason:") or lower.startswith("зачем:"):
            reason = ls.split(":", 1)[-1].strip()

    if found is None:
        return ValidationResult(
            ok=False,
            retry_hint="GAP FOUND field not found. Respond: GAP FOUND: yes or GAP FOUND: no"
        )

    is_found = "да" in found or "yes" in found

    # Если гэпа нет — это валидный ответ
    if not is_found:
        return ValidationResult(ok=True, data={"found": False})

    # ── Уровень 2: допустимость (если гэп найден) ──
    if not tool_name:
        return ValidationResult(
            ok=False,
            retry_hint="Gap found but TOOL not specified. Provide snake_case plugin name."
        )

    # Санитизация имени
    tool_name_clean = re.sub(r'[^a-z0-9_]', '', tool_name.lower().replace('-', '_').replace(' ', '_'))
    if not tool_name_clean or len(tool_name_clean) < 3:
        return ValidationResult(
            ok=False,
            retry_hint=f"Tool name '{tool_name}' is invalid. Use snake_case, minimum 3 chars."
        )

    if not description:
        return ValidationResult(
            ok=False,
            retry_hint="Provide DESCRIPTION of the tool (one sentence)."
        )

    return ValidationResult(ok=True, data={
        "found": True,
        "tool_name": tool_name_clean,
        "description": description,
        "reason": reason or "",
    })


# ─── Валидатор: task plan ───────────────────────────────────────────

def validate_task_plan(response: str) -> ValidationResult:
    """Валидация плана задачи: формат РЕШЕНИЕ/ШАГИ. Без LLM."""
    if not response or not response.strip():
        return ValidationResult(
            ok=False,
            retry_hint="Empty response. Respond: APPROACH: <approach> STEPS: 1. ... 2. ..."
        )

    # ── Уровень 1: формат ──
    has_solution = False
    has_steps = False
    solution_text = ""

    for line in response.split("\n"):
        ls = line.strip()
        upper = ls.upper()
        if upper.startswith("APPROACH:") or upper.startswith("РЕШЕНИЕ:"):
            has_solution = True
            solution_text = ls.split(":", 1)[1].strip().lower()
        elif (re.match(r'^\d+\.', ls) or upper.startswith("STEPS:") or upper.startswith("ШАГИ:")
              or upper.startswith("ШАГ") or upper.startswith("STEP")):
            has_steps = True

    # Допустимые альтернативные решения
    if has_solution and ("нужен контекст" in solution_text or "нужна разведка" in solution_text
                         or "needs context" in solution_text or "needs discovery" in solution_text):
        return ValidationResult(ok=True, data={
            "type": (
                "needs_context" if ("контекст" in solution_text or "context" in solution_text)
                else "needs_discovery"
            ),
            "text": response,
        })

    if not has_solution:
        return ValidationResult(
            ok=False,
            retry_hint="APPROACH not found. Start with: APPROACH: <description of approach>"
        )

    if not has_steps:
        return ValidationResult(
            ok=False,
            retry_hint="STEPS not found. After APPROACH, list numbered steps: 1. ... 2. ..."
        )

    return ValidationResult(ok=True, data={"type": "execute", "text": response})


# ─── LLM-валидатор (уровень 4) ─────────────────────────────────────

LLM_VALIDATOR_SYSTEM = (
    "You check text quality. Respond STRICTLY in format:\n"
    "OK — if the text is meaningful, specific and on-topic\n"
    "PROBLEM: <reason in 1 sentence> — if the text is generic, off-topic or meaningless"
)


def llm_validate(
    check_prompt: str,
    call_fn: Callable[[str, str], Optional[str]],
) -> ValidationResult:
    """Семантическая проверка через LLM. ~200-400 токенов.

    Args:
        check_prompt: Вопрос для LLM (из ValidationResult.llm_check)
        call_fn: Функция вызова LLM (prompt, system) -> response | None
                 Обычно: lambda p, s: self._call_ollama_interruptible(p, system=s)
    """
    try:
        response = call_fn(check_prompt, LLM_VALIDATOR_SYSTEM)
    except Exception:
        # LLM недоступна — пропускаем валидацию, не блокируем систему
        return ValidationResult(ok=True)

    if response is None:
        # Прерывание или таймаут — пропускаем
        return ValidationResult(ok=True)

    response = response.strip()

    # Парсим ответ
    if response.upper().startswith("OK"):
        return ValidationResult(ok=True)

    # Извлекаем причину проблемы
    reason = response
    if "PROBLEM:" in response.upper():
        idx = response.upper().index("PROBLEM:")
        reason = response[idx + 8:].strip()

    if not reason:
        reason = "Ответ не прошёл проверку качества."

    return ValidationResult(ok=False, retry_hint=reason)


# ─── Таблица валидаторов ────────────────────────────────────────────

VALIDATORS = {
    "reflect":     validate_reflect_result,      # Код + LLM
    "review":      validate_review_result,        # Только код
    "learn":       validate_learn_result,         # Код + LLM
    "audit_gap":   validate_audit_gap_result,     # Только код
    "task_plan":   validate_task_plan,            # Только код
    "user_chat":   None,                          # Пользователь оценит сам
}
