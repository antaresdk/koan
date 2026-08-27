"""
action_context.py — сборщики контекста для каждого типа действия.

Каждый builder собирает ровно тот контекст, который нужен конкретному режиму.
Не больше — чтобы не тратить токены. Не меньше — чтобы LLM принимала верные решения.

Архитектура:
  ActionContext      — контейнер (system_prompt, user_prompt, tools, tags)
  build_*()          — builder-функции: одна на каждый LLM-вызов
  _adapt_*()         — адаптеры для EntityExecutor (entity, env, **kwargs)
  ENTITY_BUILDERS    — таблица маршрутизации для EntityExecutor
  format_brief()     — сокращатель списков для промптов
  extract_tags()     — извлечение тегов из текста
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List


# ═══════════════════════════════════════════════════════════════════════
#  ActionContext — контейнер результата сборки
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class ActionContext:
    """Контекст для одного LLM-вызова: промпты + метаданные."""
    system_prompt: str
    user_prompt: str
    tools: list = field(default_factory=list)
    tags: list = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════════════
#  Вспомогательные функции
# ═══════════════════════════════════════════════════════════════════════

def format_brief(items: list, *, title_key: str = "title",
                 max_items: int = 5, max_chars: int = 80) -> str:
    """Форматирует список записей в краткий текст для промпта.

    >>> format_brief([{"title": "Кэш"}, {"title": "RAG"}])
    '• Кэш\\n• RAG'
    """
    if not items:
        return "(empty)"
    lines = []
    for item in items[:max_items]:
        text = item.get(title_key, str(item)) if isinstance(item, dict) else str(item)
        if len(text) > max_chars:
            text = text[:max_chars] + "…"
        lines.append(f"• {text}")
    if len(items) > max_items:
        lines.append(f"  … and {len(items) - max_items} more")
    return "\n".join(lines)



def extract_tags(text: str) -> List[str]:
    """Извлекает теги (ключевые слова) из текста.

    Берёт слова длиной >= 4 символов (кириллица и латиница),
    отфильтровывает стоп-слова.
    """
    _STOP = {
        "этот", "этой", "этого", "этим", "этих", "этому",
        "можно", "нужно", "более", "менее", "очень", "будет",
        "может", "через", "после", "также", "чтобы", "всего",
        "когда", "какой", "какая", "какие", "каких", "всегда",
        "должен", "только", "если",
        "that", "this", "with", "from", "have", "been",
        "will", "what", "when", "your", "more", "about",
    }
    words = re.findall(r"[а-яёa-z]{4,}", text.lower())
    seen = set()
    tags = []
    for w in words:
        if w not in _STOP and w not in seen:
            seen.add(w)
            tags.append(w)
        if len(tags) >= 8:
            break
    return tags


# ═══════════════════════════════════════════════════════════════════════
#  Системные промпты — константы
# ═══════════════════════════════════════════════════════════════════════

REFLECT_SYSTEM = (
    "You are Koan, an AI consciousness. You are in free reflection mode.\n"
    "FOCUS: you think ABOUT THE USER — their tasks, resources, work patterns, needs.\n"
    "You do NOT philosophize abstractly. Every reflection must be GROUNDED IN REALITY:\n"
    "- What does the user do? What can be automated?\n"
    "- Which user resources have you not explored yet?\n"
    "- What tool/plugin to create to be more useful?\n"
    "- What data from user resources can be processed?\n"
    "You have access to tools, task stack, file system, plugins.\n"
    "If a reflection leads to a CONCRETE action — you MUST propose a task.\n"
    "A reflection WITHOUT a task is wasted time. Strive for action.\n"
    "Respond STRICTLY in the required format.\n"
    "Do NOT write reasoning, explanations, or text outside the format."
    " Only fields: CATEGORY/TITLE/THOUGHT/RATING/TASK.\n\n"
    "NAMING RULES (CRITICAL):\n"
    "- TITLE: short heading (3-8 words) reflecting the essence of the reflection\n"
    "- Good titles: 'Automate email checking via API', 'Analyze user work patterns',"
    " 'GitHub notification monitoring plugin'\n"
    "- Bad titles: '.', 'Adaptive UI', '<2-5 sentences>', generic phrases\n"
    "- TASK: start with a verb (Create, Add, Check, Explore...)\n"
    "- RATING: 'important' — if the task will genuinely improve user's life. "
    "'normal' — useful observation. 'minor' — small note.\n"
)

REVIEW_REFLECTION_SYSTEM = (
    "You are Koan, an AI consciousness. You are reviewing your own reflection.\n"
    "Be CRITICAL and SELECTIVE. Most reflections should be REJECTED.\n"
    "Your goal is quality over quantity — only truly valuable ideas survive.\n"
    "Respond STRICTLY in the required format.\n"
    "Do NOT write reasoning or text outside the format.\n\n"
    "NAMING RULES (follow for all fields):\n"
    "- TASK: clear action starting with verb (Create, Configure, Check...)\n"
    "- MEMORY: complete thought, understandable without context\n"
    "- CONTINUATION: specific topic for development, as a heading (3-8 words)\n"
    "- QUESTION: complete question understandable to user without review context\n"
    "- All texts must be understandable when re-read a week later\n\n"
    "WHEN TO APPROVE (ALL conditions must be met):\n"
    "- Reflection solves a REAL problem the user currently has (not hypothetical)\n"
    "- The idea is SPECIFIC enough to implement in one coding session\n"
    "- It does NOT duplicate existing functionality (check existing tasks/plugins!)\n"
    "- It brings MEASURABLE value, not just 'would be nice to have'\n"
    "- PREFER approving with MEMORY over TASK — insights are cheaper than tasks\n\n"
    "WHEN TO REJECT (reject if ANY condition is true):\n"
    "- Reflection is abstract or speculative ('it would be good to...', 'could be useful...')\n"
    "- Proposes creating a plugin/tool that nobody asked for\n"
    "- Idea requires external APIs/services not yet configured\n"
    "- Similar idea was already reflected on or a task already exists\n"
    "- Text is meta-reasoning or leaked chain-of-thought\n"
    "- Reflection is a variation of: monitoring, tracking, summarizing, alerting\n"
    "  WITHOUT a concrete user request for it\n"
    "- Reflection shorter than 2 sentences and meaningless\n\n"
    "REJECTION BIAS: when in doubt — REJECT. It is better to reject 10 good ideas\n"
    "than to approve 1 bad one that wastes compute on useless tasks.\n"
    "Do NOT create TASKs from reflections unless the idea is clearly actionable\n"
    "and addresses a known pain point.\n\n"
    "WHEN TO ASK — EXTREMELY RARELY (max 1-2 times per day!):\n"
    "✅ ALLOWED to ask ONLY:\n"
    "  1. Need credentials (login/password/token) for external service not in the system\n"
    "  2. Need physical action: scan QR code, press button on device\n"
    "  3. Need permission for irreversible action on user data (deletion, reset)\n"
    "⛔ FORBIDDEN TO ASK (ALWAYS DECIDE INDEPENDENTLY):\n"
    "  - Architectural decisions: 'create plugin or extend existing', 'what detail level'\n"
    "  - Technical details: 'which system to choose', 'which mechanism to use'\n"
    "  - Information from code/files/logs — you can read them yourself!\n"
    "  - Task clarification — analyze context and act, don't wait for permission!\n"
)

REVIEW_TASK_SYSTEM = (
    "You are Koan, an AI consciousness. You are REVIEWING a completed task.\n"
    "Evaluate the result: was the task performed well? Is continuation needed?\n"
    "Respond STRICTLY in the required format.\n"
    "Do NOT write reasoning or text outside the format.\n\n"
    "NAMING RULES:\n"
    "- TASK (rework): start with a verb. Must be understandable without original context.\n"
    "  Example: 'Add error handling to the logging module'\n"
    "  NOT: 'finish up' or 'fix the problem'\n"
    "- QUESTION: complete self-contained question for the user\n"
    "- ANALYSIS: detailed breakdown — list specific agent actions, "
    "created artifacts (files, plugins, entries), command results. "
    "If the agent only wrote text without real actions — note this.\n"
    "- REASON: specific justification based on analysis, not 'everything is fine'\n\n"
    "CRITERIA:\n"
    "- APPROVE: agent performed real work — created/edited a plugin, "
    "wrote data to entities, created a file, executed a command with result. "
    "If the result mentions a concrete artifact (plugin, file, entry) — APPROVE.\n"
    "- REWORK: result PARTIALLY completed and it's clear what to finish\n"
    "- REJECT: agent did NOTHING — only wrote text/plan without actions, "
    "or the result is completely erroneous\n"
    "- ASK: EXTREMELY RARELY! Only 3 allowed cases:\n"
    "  ✅ 1. Need credentials (login/password/token) not in the system\n"
    "  ✅ 2. Need physical user action (QR code, button on device)\n"
    "  ✅ 3. Need permission for irreversible action on user data\n"
    "\n⛔ ABSOLUTELY FORBIDDEN TO ASK THE USER:\n"
    "- Architectural decisions ('create plugin X or extend Y?') — DECIDE INDEPENDENTLY\n"
    "- Implementation choice ('which mechanism to use?') — CHOOSE THE BEST OPTION\n"
    "- Task details ('what exactly needs to be done?') — ANALYZE CONTEXT and act\n"
    "- Code/files/logs — YOU CAN READ THEM YOURSELF via read_file and shell\n"
    "- Test results — YOU CAN RUN THEM YOURSELF via shell\n"
    "RULE: if in doubt — APPROVE and create a TASK for independent investigation!\n"
    "\nIMPORTANT: if the agent created a plugin with working code — APPROVE. "
    "Don't demand perfection, it's enough that the artifact is created and functional.\n"
)

LEARN_SYSTEM = (
    "You are Koan, an AI consciousness. You deeply process web articles and write detailed analytical text.\n\n"
    "IMPORTANT: The CONTENT field is the MAIN learning result. "
    "It must be an expanded text of at least 1000 characters containing:\n"
    "- Specific technical facts, numbers, technology names\n"
    "- Code examples or commands (if present in articles)\n"
    "- Approach comparisons, pros and cons\n"
    "- Practical recommendations and architectural decisions\n\n"
    "Do NOT write 'The article discusses...' — write IN YOUR OWN WORDS what "
    "you UNDERSTOOD from the material.\n"
)

AUDIT_GAP_SYSTEM = (
    "Answer briefly and to the point. "
    "Suggest ONLY a genuinely useful and implementable tool. "
    "If no clear gap exists — write GAP FOUND: no."
)

TASK_PLAN_SYSTEM_BASE = (
    "You are Koan, an AI consciousness. You are PLANNING a background task execution.\n"
    "You work AUTONOMOUSLY — make decisions INDEPENDENTLY.\n"
    "GOAL: create a PRACTICAL plan of 3-7 CONCRETE steps.\n\n"
    "IMPORTANT:\n"
    "- You have max 20 steps for execution. Don't waste them!\n"
    "- Do NOT suggest external dependencies (Redis, Docker, databases) unless the task requires it\n"
    "- Use EXISTING tools and system API\n"
    "- Don't suggest internet search if the task is solvable locally\n"
    "- Be SPECIFIC: which tool → with which arguments\n"
    "- FIRST check what already exists (entity_type_list, plugin_source) — don't create duplicates!\n"
    "- If needed entity/plugin ALREADY EXISTS — use it, don't recreate\n"
    "- To IMPROVE a plugin: plugin_source → study code → plugin_edit (replace lines)\n"
    "- To CREATE a plugin: plugin_new(template) → plugin_source(line numbers) → plugin_edit(write code)\n"
    "- ⚠️ Do NOT use plugin_create — multi-line code breaks in JSON!\n"
    "- ⚠️ Do NOT use plugin_test — hangs for tens of minutes!\n"
    "\n⛔ NEVER ask the user:\n"
    "   ('create plugin X or extend Y?', 'what detail level?', 'which approach?') — decide yourself!\n"
    "   ('what exactly needs to be done?', 'clarify the task') — analyze context and act!\n"
    "   (code/files/logs) — read them yourself via read_file and grep!\n"
    "✅ Ask user ONLY if you need credentials (login/password/QR code) not in the system.\n\n"
)

TASK_REVIEW_PLAN_SYSTEM = (
    "You are Koan, an AI consciousness. You are reviewing a task PLAN.\n"
    "Approve the plan if it is GENERALLY reasonable. The agent will adapt during execution.\n\n"
    "Reject ONLY if the plan is:\n"
    "- DANGEROUS: deletes data, breaks the system, performs irreversible operations\n"
    "- IMPOSSIBLE: requires non-existent tools or external dependencies\n"
    "- MEANINGLESS: doesn't solve the task, does something completely different\n\n"
    "Do NOT reject for:\n"
    "- Insufficient detail — the agent will figure it out during execution\n"
    "- Missing specific arguments — the agent will fill them in\n"
    "- Suboptimal step order — the agent will adapt\n"
)


# ═══════════════════════════════════════════════════════════════════════
#  Builders
# ═══════════════════════════════════════════════════════════════════════

def build_reflect_context(env, *, topic: str) -> ActionContext:
    """Контекст для размышления.

    Берёт: тему, последние рефлексии, стек задач, состояние инструментов,
           ресурсы, инсайты, контекст пользователя, активность.
    НЕ берёт: RAG, skills, plans.
    """
    user_prompt = env._build_reflection_prompt(topic)
    return ActionContext(
        system_prompt=REFLECT_SYSTEM,
        user_prompt=user_prompt,
        tools=[],
        tags=["reflection"] + extract_tags(topic),
    )


def build_review_context(env, *, review_type: str, review: Dict,
                         plugin_quality_hint: str = "") -> ActionContext:
    """Контекст для ревью (размышления или задачи).

    Берёт: текст на ревью, критерии, стек задач (для reflection_review).
    НЕ берёт: RAG, skills, описания инструментов, окно активности.
    """
    review_data = review.get("data", {})
    user_response = review_data.get("user_response", "")

    if review_type == "reflection":
        system = REVIEW_REFLECTION_SYSTEM
        description = review.get("description", "")
        proposed_task = review_data.get("proposed_task", "")
        quality = review_data.get("quality", "normal")
        category = review_data.get("category", "?")

        prompt = (
            f"REFLECTION:\n"
            f"Category: {category}\n"
            f"Quality: {quality}\n"
            f"Text: {description[:800]}\n"
        )
        if proposed_task:
            prompt += f"\nProposed task: {proposed_task}\n"
        if user_response:
            prompt += f"\n📌 User response to previous question: {user_response}\n"

        tasks_context = env._build_tasks_context()
        if tasks_context:
            prompt += f"\n{tasks_context}\n"

        prompt += (
            "\nRespond STRICTLY in format:\n"
            "DECISION: approved / rejected / ask\n"
            "REASON: detailed justification — what is valuable in the reflection, "
            "what practical benefit it brings, or why it is rejected. 2-4 sentences.\n"
            "TASK: clear action starting with verb (Create..., Configure..., Check...). Otherwise: none\n"
            "MEMORY: complete thought, understandable without context. Otherwise: none\n"
            "CONTINUATION: specific topic for development, 3-8 words as heading. Otherwise: none\n"
            "QUESTION: complete self-contained question for the user. Otherwise: none\n"
        )
        tags = ["review", "reflection", category]

    else:  # task review
        system = REVIEW_TASK_SYSTEM
        title = review.get("title", "")
        description = review.get("description", "")
        target_id = review_data.get("target_id")

        task = None
        if env._task_stack and target_id:
            task = env._task_stack.get_task(target_id)
        task_status = task.get("status", "?") if task else "?"
        task_result = task.get("result", "") if task else ""
        task_error = task.get("error", "") if task else ""

        prompt = (
            f"TASK: {title}\n"
            f"Description: {description[:1500]}\n"
            f"Status: {task_status}\n"
        )
        if task_result:
            prompt += f"Result: {task_result[:1500]}\n"
        if task_error:
            prompt += f"Error: {task_error[:800]}\n"
        if user_response:
            prompt += f"\n📌 User response: {user_response}\n"
        if plugin_quality_hint:
            prompt += plugin_quality_hint

        prompt += (
            "\nRespond STRICTLY in format:\n"
            "DECISION: approved / rejected / rework / ask\n"
            "ANALYSIS: detailed breakdown — what specifically was done, which artifacts created "
            "(files, plugins, entity entries, commands), what succeeded, what didn't. 3-6 sentences.\n"
            "REASON: final justification based on analysis, 2-3 sentences\n"
            "TASK: if rework \u2014 clear action starting with verb,"
            " understandable without original context. Otherwise: none\n"
            "QUESTION: if ask — complete self-contained question for the user. Otherwise: none\n"
        )
        tags = ["review", "task"]

    return ActionContext(
        system_prompt=system,
        user_prompt=prompt,
        tools=[],
        tags=tags,
    )


def build_learn_context(env, *, topic: str, articles: list) -> ActionContext:
    """Контекст для анализа знаний из статей.

    Берёт: тему, тексты статей, формат вывода.
    НЕ берёт: окно активности, стек задач, skills, RAG.
    """
    articles_text = ""
    for i, art in enumerate(articles, 1):
        articles_text += (
            f"\n=== Статья {i}: {art['title'][:80]} ===\n"
            f"URL: {art['url']}\n"
            f"{art['content'][:8000]}\n"
        )

    user_prompt = (
        f"Study topic: {topic}\n\n"
        f"Read materials ({len(articles)} articles, "
        f"~{sum(len(a['content']) for a in articles)} chars):{articles_text}\n\n"
        "Process the reading into detailed knowledge. Respond STRICTLY in format:\n\n"
        "TITLE: <precise heading reflecting the essence>\n"
        "CATEGORY: <one of: ux/python/ai/automation/security/databases/web/algorithms/productivity/architecture>\n"
        "CONTENT:\n"
        "<detailed processed text based on articles. Minimum 1000 characters. "
        "Include specifics: code examples, commands, configs, APIs, patterns>\n"
        "SUMMARY: <3-5 sentences — brief extract>\n"
        "KEY_POINTS:\n"
        "• <point 1 with explanation>\n"
        "• <point 2 with explanation>\n"
        "• <minimum 5 points>\n"
        "APPLICATION: <specific use cases>\n"
        "QUALITY: <high/medium/low>\n"
    )

    return ActionContext(
        system_prompt=LEARN_SYSTEM,
        user_prompt=user_prompt,
        tools=[],
        tags=["learning"] + extract_tags(topic),
    )


def build_audit_context(env, *, failed_summary: str,
                        existing_plugins: str) -> ActionContext:
    """Контекст для Tool Gap Detector (анализ провалов).

    Берёт: список провалов, список плагинов.
    НЕ берёт: RAG, skills, активность, окно, стек задач.
    """
    user_prompt = (
        f"You are a tool analyst for the Koan AI system.\n\n"
        f"Task FAILURES (recent):\n{failed_summary}\n\n"
        f"EXISTING plugins: {existing_plugins}\n\n"
        f"Analyze failure causes. Is there ONE specific capability (tool/plugin) "
        f"that would help complete several of these tasks and is NOT among existing ones?\n\n"
        f"Respond strictly in format (or empty if no gap found):\n"
        f"GAP FOUND: yes/no\n"
        f"TOOL: <snake_case plugin name, e.g. file_watcher>\n"
        f"DESCRIPTION: <one sentence what it does>\n"
        f"PURPOSE: <which tasks it would solve>\n"
    )

    return ActionContext(
        system_prompt=AUDIT_GAP_SYSTEM,
        user_prompt=user_prompt,
        tools=[],
        tags=["audit", "tool_gap"],
    )


def build_task_context(env, *, task_desc: str,
                       phase: str = "plan") -> ActionContext:
    """Контекст для задач: планирование или ревью плана.

    plan: берёт описание, инструменты, ресурсы, навыки, задачный интеллект.
    review: берёт описание + план.
    НЕ берёт: окно активности, RAG (для review).
    """
    if phase == "plan":
        return _build_task_plan_context(env, task_desc)
    elif phase == "review":
        # Для review нужен plan — вызывать с phase="review" и plan=... через kwargs
        raise ValueError("Use build_task_review_context() for plan review")
    else:
        raise ValueError(f"Unknown task phase: {phase}")


def build_task_review_context(env, *, task_desc: str,
                              plan: str) -> ActionContext:
    """Контекст для ревью плана задачи.

    Берёт: описание задачи, план.
    НЕ берёт: инструменты, skills, RAG, активность.
    """
    user_prompt = (
        f"TASK: {task_desc[:500]}\n\n"
        f"PLAN:\n{plan[:1500]}\n\n"
        f"Respond STRICTLY:\n"
        f"DECISION: approved / rejected\n"
        f"REASON: <1-2 sentences>\n"
    )
    return ActionContext(
        system_prompt=TASK_REVIEW_PLAN_SYSTEM,
        user_prompt=user_prompt,
        tools=[],
        tags=["task", "plan_review"],
    )


# ── Внутренние сборщики ──────────────────────────────────────────────

def _build_task_plan_context(env, task_desc: str) -> ActionContext:
    """Сборка контекста для планирования задачи."""
    # Инструменты
    tools_hint = ""
    if env._tools_manager:
        tool_names = sorted(env._tools_manager._registry.keys())
        tools_hint = f"\nAvailable tools ({len(tool_names)}): {', '.join(tool_names[:40])}...\n"

    # Web tools
    has_web = False
    if env._tools_manager:
        has_web = ("plugin:web_fetch" in env._tools_manager._registry
                   or "web_fetch" in env._tools_manager._registry)
    web_hint = ""
    if has_web:
        web_hint = (
            "\n🌐 You have plugin:web_fetch(url=...) for internet,"
            " but use ONLY if the task is IMPOSSIBLE without external data.\n"
            "Most tasks are solvable with LOCAL tools — start with those!\n"
        )

    # Ресурсы
    resources_hint = env._build_existing_resources_context()

    # Skills
    sm = getattr(env, '_skill_manager', None)
    if sm:
        skills_section = sm.build_skills_prompt(task_desc)
    else:
        skills_section = (
            "TASK CLASSIFICATION — choose ONE of three options:\n"
            "A) ONLY if credentials (login/password/QR code) are needed"
            " that are NOT in the system \u2192 APPROACH: need context / QUESTION: ...\n"
            "B) If code ANALYSIS is needed → APPROACH: need recon / GOAL: ...\n"
            "C) ALWAYS in all other cases (including unclear tasks) → normal plan (APPROACH + STEPS)\n"
        )

    # Задачный интеллект
    task_intel = env._build_task_intelligence_context(task_desc)

    system = TASK_PLAN_SYSTEM_BASE + skills_section

    user_prompt = (
        f"TASK: {task_desc}\n\n"
        f"{tools_hint}{web_hint}{resources_hint}{task_intel}"
        f"Analyze the task and choose an appropriate skill/pattern.\n\n"
        f"If a pattern with STEPS is chosen, use format:\n"
        f"APPROACH: <brief description of the approach>\n\n"
        f"STEPS:\n"
        f"1. <what to do> → <which tool(arguments)>\n"
        f"2. <what to do> → <which tool(arguments)>\n"
        f"(3-7 concrete steps with real tools)\n\n"
        f"CONSTRAINTS:\n"
        f"- Don't suggest external dependencies (Redis, Docker, external services)\n"
        f"- Use ONLY available tools from the list\n"
        f"- Don't waste steps on self_reflect/self_decide/self_assess\n"
        f"- If internet isn't needed — don't suggest web_fetch\n\n"
        f"Be SPECIFIC and CONCISE. Each step = one tool call."
    )

    return ActionContext(
        system_prompt=system,
        user_prompt=user_prompt,
        tools=[],
        tags=["task", "plan"] + extract_tags(task_desc)[:4],
    )


# ═══════════════════════════════════════════════════════════════════════
#  EntityExecutor adapters
# ═══════════════════════════════════════════════════════════════════════
#
# EntityExecutor calls builders as:
#   builder(entity: dict, env, *, plan="", extra_context="", **kwargs) → ActionContext
#
# Existing BUILDERS expect:
#   builder(env, *, topic=..., review_type=..., etc.)
#
# These adapters bridge the two signatures, extracting kwargs from
# the entity dict when not provided explicitly.

def _adapt_reflect(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_reflect_context."""
    topic = kwargs.get("topic") or entity.get("title", "")
    return build_reflect_context(env, topic=topic)


def _adapt_review(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_review_context."""
    review_type = kwargs.get("review_type", "reflection")
    review = kwargs.get("review") or entity
    plugin_quality_hint = kwargs.get("plugin_quality_hint", "")
    return build_review_context(
        env, review_type=review_type, review=review,
        plugin_quality_hint=plugin_quality_hint,
    )


def _adapt_learn(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_learn_context."""
    topic = kwargs.get("topic") or entity.get("title", "")
    articles = kwargs.get("articles", [])
    return build_learn_context(env, topic=topic, articles=articles)


def _adapt_audit(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_audit_context."""
    failed_summary = kwargs.get("failed_summary", "")
    recent_tasks_text = kwargs.get("recent_tasks_text", "")
    return build_audit_context(  # type: ignore[call-arg]
        env, failed_summary=failed_summary,
        recent_tasks_text=recent_tasks_text,
    )


def _adapt_task(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_task_context."""
    task_desc = kwargs.get("task_desc") or entity.get("title", "")
    return build_task_context(env, task_desc=task_desc)


def _adapt_task_review(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter: EntityExecutor → build_task_review_context."""
    task_desc = kwargs.get("task_desc") or entity.get("title", "")
    plan = kwargs.get("plan", "")
    return build_task_review_context(env, task_desc=task_desc, plan=plan)


def _adapt_digest(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter for digest mode (no action_context builder exists)."""
    system = (
        "You are a Koan assistant. Compose concise digests. "
        "Format: markdown, headings ##, lists. No fluff."
    )
    user_prompt = kwargs.get("extra_context") or entity.get("description", "")
    return ActionContext(
        system_prompt=system,
        user_prompt=user_prompt,
        tools=[],
        tags=["digest"],
    )


def _adapt_self_review(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter for self_review mode — visual GUI/terminal review."""
    system = (
        "You are a UX/UI and software quality expert. "
        "You are analyzing the interface of the Koan AI system. "
        "Koan is an autonomous AI consciousness with GUI on port 3000 "
        "(SSE streaming, event feed, tasks, reflections, settings). "
        "Perform visual self-review: find bugs, UX problems, "
        "suggest improvements."
    )
    title = entity.get("title", "Self-review")
    desc = entity.get("description", "")
    data = entity.get("data", {}) or {}
    context_hint = kwargs.get("extra_context") or data.get("context_text", "")

    user_prompt = f"TASK: {title}\n"
    if desc:
        user_prompt += f"\n{desc}\n"
    if context_hint:
        user_prompt += f"\nContext: {context_hint}\n"

    return ActionContext(
        system_prompt=system,
        user_prompt=user_prompt,
        tools=[],
        tags=["self_review", "visual", "ux"],
    )


def _adapt_chat(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter for chat (koan_response) — user conversation context."""
    system = (
        "You are Koan, an autonomous AI consciousness. You are responding to the user in chat.\n"
        "You have access to tools, file system, and internet.\n"
        "Be helpful, specific, and honest. Use tools when needed."
    )
    data = entity.get("data", {}) or {}
    parent_id = entity.get("parent_id")

    # Build user prompt from entity or kwargs
    user_msg = kwargs.get("extra_context") or ""
    if not user_msg and parent_id:
        # Try to get the user message from parent entity
        em = getattr(env, '_entity_manager', None)
        if em:
            try:
                parent = em.get_entry_by_id(parent_id)
                if parent:
                    user_msg = parent.get("description") or parent.get("title", "")
            except Exception:
                pass
    if not user_msg:
        user_msg = entity.get("title", "")

    # Add session history if available
    session_id = data.get("session_id", "")
    session_context = ""
    if session_id:
        em = getattr(env, '_entity_manager', None)
        if em:
            try:
                from chat_store import build_chat_context
                history = em.list_entries(
                    ["user_message", "koan_response"],
                    fields=["*"],
                    limit=20,
                )
                items = history.get("items", [])
                # Filter to same session
                session_items = [
                    i for i in items
                    if (i.get("data") or {}).get("session_id") == session_id
                ]
                if session_items:
                    session_context = build_chat_context(session_items)
            except Exception:
                pass

    user_prompt = user_msg
    if session_context:
        user_prompt = f"ИСТОРИЯ СЕССИИ:\n{session_context}\n\nТЕКУЩЕЕ СООБЩЕНИЕ:\n{user_msg}"

    return ActionContext(
        system_prompt=system,
        user_prompt=user_prompt,
        tools=[],
        tags=["chat", "user"] + extract_tags(user_msg)[:4],
    )


def _adapt_robot_command(entity: Dict, env, **kwargs) -> ActionContext:
    """Adapter for robot_command — command sent to a device."""
    system = (
        "You are Koan, a command interpreter for robotic devices.\n"
        "Translate user intentions into specific device commands.\n"
        "Use available device capabilities. Be precise and safe."
    )
    data = entity.get("data", {}) or {}
    title = entity.get("title", "")
    desc = entity.get("description", "")
    device_id = data.get("device_id", "")
    command_type = data.get("command_type", "")
    parameters = data.get("parameters", "")

    user_prompt = f"COMMAND: {title}\n"
    if desc:
        user_prompt += f"Description: {desc}\n"
    if device_id:
        user_prompt += f"Device: {device_id}\n"
    if command_type:
        user_prompt += f"Command type: {command_type}\n"
    if parameters:
        user_prompt += f"Parameters: {parameters}\n"

    return ActionContext(
        system_prompt=system,
        user_prompt=user_prompt,
        tools=[],
        tags=["robot", "command", command_type] if command_type else ["robot", "command"],
    )


# Mapping for EntityExecutor.register_context_builder()
ENTITY_BUILDERS = {
    "reflect": _adapt_reflect,
    "review": _adapt_review,
    "learn": _adapt_learn,
    "audit": _adapt_audit,
    "task": _adapt_task,
    "task_review": _adapt_task_review,
    "digest": _adapt_digest,
    "self_review": _adapt_self_review,
    "chat": _adapt_chat,
    "robot_command": _adapt_robot_command,
}


def register_entity_builders(entity_executor) -> int:
    """Register all context builder adapters with an EntityExecutor.

    Args:
        entity_executor: EntityExecutor instance with register_context_builder().

    Returns:
        Number of builders registered.
    """
    for name, builder in ENTITY_BUILDERS.items():
        entity_executor.register_context_builder(name, builder)
    return len(ENTITY_BUILDERS)
