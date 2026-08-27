"""
action_executor.py — единый цикл: LLM-вызов → валидация → retry.

Заменяет дублированные паттерны из 5+ mode-файлов одной функцией.
Каждый режим вызывает execute_action() вместо ручного цикла.

Архитектура:
  ExecutionResult — контейнер результата (ok, data, response, error, retries)
  execute_action() — единый цикл: call → strip → validate → retry
  _retry_llm()     — вспомогательная: повторный вызов LLM с подсказкой

Поддержка Action (Этап 4):
  execute_action() принимает str | Action | None как первый аргумент.
  Если Action — обновляет action.status, retry_count, result_data/error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Union

try:
    from action_validators import VALIDATORS, llm_validate
except ImportError:
    VALIDATORS = {}
    llm_validate = None

try:
    from reflections.parsing import strip_think_tags
except ImportError:
    def strip_think_tags(text):  # type: ignore[misc]
        return re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL).strip()

try:
    from action import Action
except ImportError:
    Action = None  # type: ignore[misc,assignment]

try:
    import koan_log as log
except ImportError:
    try:
        from logger import log
    except ImportError:
        class _Log:
            def action(self, *a, **kw): pass
            def warn(self, *a, **kw): pass
            def ok(self, *a, **kw): pass
        log = _Log()


# ═══════════════════════════════════════════════════════════════════════
#  ExecutionResult — контейнер результата
# ═══════════════════════════════════════════════════════════════════════

@dataclass
class ExecutionResult:
    """Результат выполнения LLM-действия."""
    ok: bool
    data: Optional[Dict[str, Any]] = None       # Распарсенные данные из валидатора
    response: str = ""                           # Очищенный ответ LLM (для fallback)
    error: str = ""                              # Описание ошибки (если не ok)
    retries: int = 0                             # Сколько retry было
    cancelled: bool = False                      # Прервано (interrupt)


# ═══════════════════════════════════════════════════════════════════════
#  execute_action — единый цикл
# ═══════════════════════════════════════════════════════════════════════

def execute_action(
    action_type_or_action: Union[str, Any, None] = None,
    *,
    env,
    context,
    response: str = "",
    max_retries: int = 2,
    validator_kwargs: Optional[dict] = None,
    post_process: Optional[Callable[[str], str]] = None,
    log_prefix: str = "action",
) -> ExecutionResult:
    """Единый цикл: вызов LLM → strip → validate → retry.

    Args:
        action_type_or_action: Тип действия (str) для lookup в VALIDATORS,
                     или Action объект (Этап 4), или None = без валидации.
                     Action: action.type → validator key, auto action.start().
        env: Mixin self (должен иметь _call_ollama_interruptible, _interrupted).
        context: ActionContext (system_prompt + user_prompt).
        response: Предзагруженный ответ (для streaming-режимов).
                  Пустая строка = вызвать LLM.
        max_retries: Макс. кол-во retry при провале валидации (0 = без retry).
        validator_kwargs: Доп. аргументы для валидатора (topic=, review_type=).
        post_process: Опциональная функция очистки ответа.
        log_prefix: Префикс для лог-сообщений.

    Returns:
        ExecutionResult с ok, data, response, error, retries, cancelled.
    """
    # ── Resolve Action ──
    action = None
    if Action is not None and isinstance(action_type_or_action, Action):
        action = action_type_or_action
        action_type = action.type
        action.start()
    else:
        action_type = action_type_or_action

    vkw = validator_kwargs or {}

    # ── 1. Получить ответ LLM ──
    if not response:
        try:
            response = env._call_ollama_interruptible(
                context.user_prompt, system=context.system_prompt)
        except Exception as e:
            result = ExecutionResult(ok=False, error=f"LLM error: {e}")
            if action:
                action.error = result.error
            return result

    if response is None or env._interrupted():
        result = ExecutionResult(ok=False, cancelled=True, error="cancelled")
        if action:
            action.error = "cancelled"
        return result

    # ── 2. Очистка ответа ──
    response = strip_think_tags(response.strip())
    if not response:
        result = ExecutionResult(ok=False, error="empty response after cleanup")
        if action:
            action.error = result.error
        return result

    if post_process:
        response = post_process(response)
        if not response:
            result = ExecutionResult(ok=False, error="empty response after post-processing")
            if action:
                action.error = result.error
            return result

    # ── 3. Lookup валидатора ──
    validator = VALIDATORS.get(action_type) if action_type else None
    if not validator:
        result = ExecutionResult(ok=True, response=response)
        if action:
            action.result_response = response
        return result

    # ── 4. Цикл валидации ──
    validated = response
    for attempt in range(max_retries + 1):
        result = validator(validated, **vkw)

        if not result.ok:
            if attempt < max_retries:
                log.action(log_prefix,
                    f"Валидация не пройдена ({attempt + 1}/{max_retries}): "
                    f"{(result.retry_hint or '')[:80]}")
                retry_resp = _retry_llm(env, context, result.retry_hint, post_process)
                if retry_resp:
                    validated = retry_resp
                    if action:
                        action.retry_count = attempt + 1
                    continue
            # Исчерпаны попытки
            log.warn(log_prefix,
                f"Валидация провалена после {attempt + 1} попыток: "
                f"{(result.retry_hint or '')[:80]}")
            exec_result = ExecutionResult(
                ok=False, response=validated,
                error=result.retry_hint or "validation failed",
                retries=attempt)
            if action:
                action.retry_count = attempt
                action.error = exec_result.error
                action.result_response = validated
            return exec_result

        # Уровень 4: LLM-валидация (если нужна)
        if result.needs_llm and result.llm_check and llm_validate is not None:
            llm_result = llm_validate(
                result.llm_check,
                lambda p, s: env._call_ollama_interruptible(p, system=s),
            )
            if not llm_result.ok:
                if attempt < max_retries:
                    log.action(log_prefix,
                        f"LLM-валидация ({attempt + 1}/{max_retries}): "
                        f"{(llm_result.retry_hint or '')[:80]}")
                    retry_resp = _retry_llm(
                        env, context, llm_result.retry_hint or "", post_process)
                    if retry_resp:
                        validated = retry_resp
                        if action:
                            action.retry_count = attempt + 1
                        continue
                log.warn(log_prefix,
                    f"LLM-валидация провалена: {(llm_result.retry_hint or '')[:80]}")
                exec_result = ExecutionResult(
                    ok=False, response=validated,
                    error=llm_result.retry_hint or "llm validation failed",
                    retries=attempt)
                if action:
                    action.retry_count = attempt
                    action.error = exec_result.error
                    action.result_response = validated
                return exec_result

        # ✅ Валидация пройдена
        exec_result = ExecutionResult(
            ok=True, data=result.data, response=validated, retries=attempt)
        if action:
            action.retry_count = attempt
            action.result_data = result.data
            action.result_response = validated
        return exec_result

    # Safety fallback (не должно сюда попасть)
    exec_result = ExecutionResult(
        ok=False, response=validated,
        error="max retries exceeded", retries=max_retries)
    if action:
        action.retry_count = max_retries
        action.error = exec_result.error
    return exec_result


# ═══════════════════════════════════════════════════════════════════════
#  Вспомогательные
# ═══════════════════════════════════════════════════════════════════════

def _retry_llm(
    env, context, hint: str,
    post_process: Optional[Callable] = None,
) -> Optional[str]:
    """Повторный вызов LLM с подсказкой валидатора."""
    retry_prompt = context.user_prompt + f"\n\n⚠️ {hint}"
    try:
        resp = env._call_ollama_interruptible(
            retry_prompt, system=context.system_prompt)
        if resp and not env._interrupted():
            resp = strip_think_tags(resp.strip())
            if post_process:
                resp = post_process(resp)
            return resp
    except Exception:
        pass
    return None
