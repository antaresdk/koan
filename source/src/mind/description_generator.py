"""
description_generator — общий хелпер для синтеза description через LLM,
если запись/элемент очереди создаётся с пустым описанием.

Используется ВЕЗДЕ, где появляется description=пусто:
  - reflections/copilot_queue.py  (Copilot Queue)
  - reflections/stack.py          (task/review/reflection стеки)
  - api/agent.py / прочие места создания сущностей

Вызывающий код инжектит `llm_call(prompt, system) -> Optional[str]`
(обычно self._call_ollama_interruptible). Helper НЕ держит ссылку на LLM
сам, чтобы не плодить циклические импорты.
"""
from __future__ import annotations

import json as _json
import re as _re
from typing import Any, Callable, Mapping, Optional


_META_PREFIXES = (
    r"^thinking process[:\s]",
    r"^analysis[:\s]",
    r"^reasoning[:\s]",
    r"^let me think",
    r"^step \d+[:\.]",
    r"^\d+[\.\)]\s*\*\*",
    r"^role[:\s]",
    r"^input[:\s]",
    r"^okay[,\s]",
    r"^so[,\s]",
)


def _scrub(text: str) -> str:
    """Очистить сырой LLM-вывод от reasoning/meta-маркеров."""
    if not text:
        return ""
    text = text.strip()
    if "</think>" in text:
        text = text.split("</think>", 1)[-1].strip()
    # Drop meta-prefixed paragraphs up to 5 раз
    for _ in range(5):
        stripped_any = False
        for pat in _META_PREFIXES:
            if _re.match(pat, text, _re.IGNORECASE):
                nl = text.find("\n\n")
                if 0 < nl < 600:
                    text = text[nl:].strip()
                    stripped_any = True
                    break
        if not stripped_any:
            break
    text = text.strip().strip('"').strip("'").strip("«»").strip()
    text = _re.sub(r"^#+\s*", "", text)
    text = _re.sub(r"^\*\*([^*]+)\*\*\s*", r"\1 ", text)
    return text


def _shrink_context(context: Optional[Mapping[str, Any]]) -> str:
    """Сжать контекст до короткого JSON для промпта."""
    if not isinstance(context, Mapping) or not context:
        return ""
    preview: dict[str, Any] = {}
    for k, v in context.items():
        if isinstance(v, (str, int, float, bool)):
            preview[k] = v
        elif isinstance(v, (list, tuple)) and len(v) <= 3:
            preview[k] = list(v)
    if not preview:
        return ""
    try:
        return _json.dumps(
            preview, ensure_ascii=False, default=str,
        )[:600]
    except Exception:
        return ""


def generate_description(
    *,
    mode: str,
    title: str,
    context: Optional[Mapping[str, Any]] = None,
    llm_call: Optional[Callable[[str, Optional[str]], Optional[str]]] = None,
    max_chars: int = 300,
) -> str:
    """Синтезировать 1-2 фразы описания для записи/элемента очереди.

    Args:
        mode:     Режим/тип записи (reflect, task, review, knowledge_base, …).
        title:    Заголовок записи.
        context:  Опциональный короткий dict с контекстом (фильтруется).
        llm_call: Callable(prompt, system) -> Optional[str]. Если None —
                  возвращается "".
        max_chars: Жёсткая отсечка длины результата.

    Returns:
        Очищенный текст или "" если LLM не дал ничего пригодного.
    """
    if not title or not title.strip():
        return ""
    if llm_call is None:
        return ""

    ctx_str = _shrink_context(context)
    system = (
        "Ты помогаешь сформулировать description для записи Koan. "
        "Верни ОДНУ-ДВЕ короткие фразы на русском, что именно эта "
        "запись/задача означает или должна сделать. Никаких префиксов, "
        "кавычек, нумерации или мета-пояснений (\"Thinking process\", "
        "\"Analysis\", и т.п.) — только сам текст описания "
        f"(макс {max_chars} символов)."
    )
    prompt = (
        f"Режим/тип: {mode or '(unknown)'}\n"
        f"Заголовок: {title}\n"
        f"Контекст: {ctx_str or '(пусто)'}\n\n"
        "Описание:"
    )
    try:
        text = llm_call(prompt, system)
    except TypeError:
        # Fallback: каллер принимает system только как kwarg
        try:
            text = llm_call(prompt, system=system)  # type: ignore[call-arg]
        except Exception:
            return ""
    except Exception:
        return ""
    text = _scrub(text or "")
    return text[:max_chars]
