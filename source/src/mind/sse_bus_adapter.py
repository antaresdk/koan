"""SSEBusAdapter — соединяет AgentExecutor callbacks с SSEBus + GUI-UX.

Извлечено из executor.py __react_loop_inner для унификации GUI и фонового
агентского цикла вокруг единого AgentExecutor.

Что делает адаптер:
    * Маршрутизирует hooks AgentExecutor в события SSEBus (token/tool_call/
      tool_result/iteration/done).
    * Реализует GUI-специфичные эвристики:
        - repeat detection (повторяющийся текст в стриме)
        - force-retry на шаге 1 при отсутствии tool_calls
        - intent-signal retry (модель «собирается» но не делает)
        - пост-шаговый hint «продолжай или дай финальный ответ»
    * Копит screenshots из результатов инструментов для последующей feed-карточки.
    * Накопляет _accumulated_log для human-readable журнала в ленте.

Что НЕ делает:
    * Сам LLM-вызов (это делает llm_fn wrapper + AgentExecutor).
    * Построение system prompt (это делает executor._build_react_system).
    * Anti-loop и max_steps (это делает AgentExecutor).
    * Финализацию feed entry (это делает executor._finalize_react).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional


# ── Параметры GUI-эвристик (совпадают с __react_loop_inner) ──

REPEAT_DETECT_MIN_BUFFER = 500   # начинаем искать после 500 символов
REPEAT_DETECT_TAIL = 2000        # окно поиска — последние 2000 символов
REPEAT_PATTERN_LENGTHS = (100, 80, 60, 40, 30)
REPEAT_THRESHOLD = 4             # паттерн должен повториться 4+ раз
MAX_THINKING_RETRIES = 2         # макс ретраев на intent-signal

INTENT_WORDS = (
    "let's ", "давай", "нужно", "вызов",
    "plugin_edit", "replace", "write_file", "read_file",
)

SCREENSHOT_EXT = (".png", ".jpg", ".jpeg", ".webp")
SCREENSHOT_KEYS = (
    "screenshot_path", "screenshot",
    "screenshot_before", "screenshot_after", "path",
)


class SSEBusAdapter:
    """Адаптер между AgentExecutor hooks и SSEBus + GUI heuristics.

    Создаётся один раз на одну ReAct-сессию в executor.py, передаётся в
    AgentExecutor.execute() как набор колбэков.
    """

    __slots__ = (
        "_bus", "_mind", "_feed", "_action", "_channel", "_aid",
        "_max_steps",
        # state собираемое в процессе работы
        "_current_step",
        "_repeat_buf",
        "_repeat_broken",
        "_thinking_retries",
        "_accumulated_log",
        "_feed_steps",
        "_collected_screenshots",
        "_collected_screenshot_contexts",
        "_last_content",
    )

    def __init__(
        self,
        bus,                    # SSEBus
        mind,                   # KoanConsciousness
        feed,                   # FeedManager | None
        action,                 # ActionItem
        channel: str,
        aid: int,
        max_steps: int,
    ):
        self._bus = bus
        self._mind = mind
        self._feed = feed
        self._action = action
        self._channel = channel
        self._aid = aid
        self._max_steps = max_steps

        self._current_step = 0
        self._repeat_buf = ""
        self._repeat_broken = False
        self._thinking_retries = 0
        self._accumulated_log: List[str] = []
        self._feed_steps: List[Dict[str, Any]] = []
        self._collected_screenshots: List[str] = []
        self._collected_screenshot_contexts: List[Dict[str, str]] = []
        self._last_content = ""

    # ─────────────────────────────────────
    # Read-only accessors (для финализации)
    # ─────────────────────────────────────

    @property
    def accumulated_log(self) -> List[str]:
        return self._accumulated_log

    @property
    def feed_steps(self) -> List[Dict[str, Any]]:
        return self._feed_steps

    @property
    def collected_screenshots(self) -> List[str]:
        return self._collected_screenshots

    @property
    def collected_screenshot_contexts(self) -> List[Dict[str, str]]:
        return self._collected_screenshot_contexts

    @property
    def last_content(self) -> str:
        return self._last_content

    @property
    def repeat_broken(self) -> bool:
        return self._repeat_broken

    # ─────────────────────────────────────
    # AgentExecutor hooks
    # ─────────────────────────────────────

    def on_step(self, step: int, status: str) -> None:
        """Called at start of each step. 1-indexed."""
        self._current_step = step
        self._repeat_buf = ""   # сбрасываем буфер на каждый новый шаг
        self._bus.emit("iteration", {
            "n": step, "max": self._max_steps,
        }, channel=self._channel, action_id=self._aid)

    def on_token(self, chunk: str) -> None:
        """Stream one piece of display text to SSE + run repeat detection."""
        if not chunk:
            return
        self._bus.emit_token(chunk, action_id=self._aid, channel=self._channel)
        # Если уже сработала детекция повтора — просто пропускаем дальнейшие
        # проверки (но сам токен форвардим, чтобы llm_fn сам дострим/прервал).
        if self._repeat_broken:
            return
        self._repeat_buf += chunk
        if len(self._repeat_buf) > REPEAT_DETECT_MIN_BUFFER:
            tail = self._repeat_buf[-REPEAT_DETECT_TAIL:]
            for plen in REPEAT_PATTERN_LENGTHS:
                if len(tail) < plen * 3:
                    continue
                pat = tail[-plen:]
                if tail.count(pat) >= REPEAT_THRESHOLD:
                    self._repeat_broken = True
                    # Вывод notice идёт отдельным токеном
                    self._bus.emit_token(
                        "\n\n⚠️ *Обнаружен повтор текста — "
                        "генерация прервана.*",
                        action_id=self._aid, channel=self._channel,
                    )
                    # Дальше llm_fn должен уметь прервать стрим,
                    # но в худшем случае просто дочитает до конца.
                    return

    def on_tool_call(self, name: str, args: Dict) -> None:
        """Emit tool_call SSE + log entry."""
        self._bus.emit_tool_call(
            name, args, action_id=self._aid, channel=self._channel)
        try:
            args_str = json.dumps(args, ensure_ascii=False, default=str)[:200]
        except Exception:
            args_str = str(args)[:200]
        self._accumulated_log.append(f"🔧 {name}({args_str})")

    def on_tool_result(self, name: str, result: Any, ok: bool) -> None:
        """Emit tool_result SSE + collect screenshots + log + step entry."""
        # Сериализация для SSE и лога
        try:
            from agent_base import serialize_result, truncate_result
            result_str = truncate_result(serialize_result(result))
        except Exception:
            result_str = str(result)[:1000]

        self._bus.emit_tool_result(
            name, result_str, action_id=self._aid, channel=self._channel)
        self._accumulated_log.append(f"→ {result_str[:300]}")

        # Step entry для feed
        try:
            from agent_base import build_step_entry
            step_entry = build_step_entry(
                self._current_step, name,
                {},  # args уже в on_tool_call; здесь не дублируем
                result, result_str,
            )
            self._feed_steps.append(step_entry)
        except Exception:
            pass

        # Сбор скриншотов из результата
        if isinstance(result, dict):
            desc_seed = ""
            for meta_key in ("description", "vision_response",
                             "screen_description", "context_text"):
                meta_val = result.get(meta_key)
                if isinstance(meta_val, str) and meta_val.strip():
                    desc_seed = meta_val.strip()
                    break
            for key in SCREENSHOT_KEYS:
                val = result.get(key)
                if (val and isinstance(val, str)
                        and Path(val).suffix.lower() in SCREENSHOT_EXT):
                    self._collected_screenshots.append(val)
                    title = desc_seed
                    if not title:
                        try:
                            describer = getattr(
                                getattr(self._mind, "tools", None),
                                "_vision_describer", None)
                            if describer is not None:
                                title = str(describer.describe(image_path=val) or "").strip()
                        except Exception:
                            title = ""
                    if title and not any(
                        c.get("ref") == val for c in self._collected_screenshot_contexts
                    ):
                        self._collected_screenshot_contexts.append({
                            "type": "screenshot",
                            "ref": val,
                            "title": title,
                        })

    def on_content(self, content: str) -> None:
        """Called when LLM produces final text content (natural stop)."""
        self._last_content = content
        # `emit("done", ...)` эмитится из executor после execute() завершается,
        # здесь мы только запоминаем финальный content.

    def on_before_llm(
        self,
        step: int,
        messages: List[Dict],
        tools: Optional[List],
    ) -> Optional[List]:
        """Inject post-step hint. Returns tools unchanged (no vision logic)."""
        # Post-step hint — после первого шага просим модель продолжать/финализировать
        if step > 1 and messages:
            # Добавляем user-hint, если его ещё нет
            last = messages[-1]
            if (last.get("role") == "tool"
                    or (last.get("role") == "user" and step > 1)):
                # Уже есть tool-result или user-nudge — не дублируем
                pass
            # Не трогаем messages здесь; hint полезен только при отсутствии
            # tool_calls (см. on_no_tool_calls). На фазе «после tool result»
            # модель сама решит.
        return tools

    def on_no_tool_calls(
        self,
        step: int,
        content: str,
        messages: List[Dict],
    ) -> Optional[str]:
        """Force-retry on step 1 + intent-signal retry.

        Args:
            step: 1-indexed current step number from AgentExecutor
            content: text content returned by LLM (no tool calls)
            messages: conversation so far

        Returns:
            Nudge string to continue the loop, or None to accept natural stop.
        """
        stripped = content.strip()

        # Шаг 1: всегда пробуем ещё раз если не было tool_call
        # (модель может просто рассуждать, а нам нужно действие)
        if step == 1:
            plugin_hint = ""
            try:
                names = self._mind.tools.plugin_loader.names
                if names:
                    top = [f"plugin:{n}" for n in names[:10]]
                    plugin_hint = "\nПЛАГИНЫ: " + ", ".join(top)
            except Exception:
                pass
            return (
                "⚠️ Ты НЕ вызвал ни одного инструмента! "
                "Задача требует ДЕЙСТВИЙ. ДЕЙСТВУЙ.\n"
                '{"tool": "имя_инструмента", "args": {...}}\n'
                "Доступные: process_list, shell, read_file, "
                "list_dir, tree, credential_get."
                + plugin_hint
            )

        # Intent-signal: модель «собирается» что-то сделать, но не делает
        if (step < self._max_steps
                and len(stripped) > 50
                and self._thinking_retries < MAX_THINKING_RETRIES):
            lower = stripped.lower()
            if any(w in lower for w in INTENT_WORDS):
                self._thinking_retries += 1
                return (
                    "⚠️ Ты описал план, но НЕ вызвал инструмент! "
                    "НЕ рассуждай — ДЕЙСТВУЙ.\n"
                    '{"tool": "имя", "args": {...}}'
                )

        # Естественная остановка
        return None
