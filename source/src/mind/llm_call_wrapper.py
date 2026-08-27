"""llm_call_wrapper — фабрики llm_fn для AgentExecutor.

Задача модуля — изолировать всю грязь вокруг LLM-стрима (pool rotation,
стриминг токенов, разбор thinking/tool_calls, подсчёт токенов) в
фабриках, возвращающих простую callable `(messages, tools, on_token=None)
-> response_dict` для AgentExecutor.

Две фабрики:
    * make_gui_llm_fn      — chat-API (native_tool_calls=True), предпочтительно.
    * make_generate_fallback_llm_fn — generate-API (native_tool_calls=False),
                                       для старых Ollama-моделей без поддержки
                                       tools в chat-endpoint.

Формат возвращаемого dict (совместимо с AgentExecutor.parse_tool_calls):
    {
      "message": {
        "content":      str,           # видимый текст
        "thinking":     str,           # reasoning (опционально)
        "tool_calls":   [ {"function": {"name": str, "arguments": dict}} ]
      }
    }
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional


# ══════════════════════════════════════════════════════════════════════
#  Chat-API factory (preferred path)
# ══════════════════════════════════════════════════════════════════════

def make_gui_llm_fn(
    mind,
    channel: str,
    aid: int,
    bus,
    on_rotation: Optional[Callable[[str, str, str], None]] = None,
) -> Callable:
    """Build llm_fn that calls provider.chat() with pool rotation.

    Args:
        mind:        KoanConsciousness — provides llm_provider, model,
                     rotate_pool_provider, model_compat, config.
        channel:     SSE channel name (user/background/etc).
        aid:         Action id for SSE correlation.
        bus:         SSEBus instance (for rotation notices + fatal notices).
        on_rotation: Optional callback(old_model, new_model, reason) on
                     successful pool rotation.

    Returns:
        A callable `(messages, tools, on_token=None) -> dict` suitable for
        AgentExecutor constructor.
    """
    try:
        import requests.exceptions as _req_exc
    except ImportError:
        _req_exc = None

    from llm_provider import RateLimitError
    from model_compat import extract_chat_parts

    MAX_POOL_RETRIES = 5
    _retryable: tuple = (RateLimitError,)
    if _req_exc:
        _retryable = (
            RateLimitError, _req_exc.HTTPError, _req_exc.ConnectionError,
        )

    def _call_once(
        messages: List[Dict],
        tools: Optional[List],
        on_token: Optional[Callable[[str], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        """One attempt: invoke chat, consume stream, aggregate response."""
        from logger import log as _log
        provider = mind.llm_provider
        options = mind.config.get("options", {}) if hasattr(
            mind, "config") else {}

        import time as _t
        _t0 = _t.time()
        _log.data("llm_call_wrapper",
                  "chat_start",
                  f"model={getattr(mind,'model','?')} "
                  f"msgs={len(messages)} tools={len(tools) if tools else 0}")

        # Debug dump: последний GUI prompt (messages + tools) — делегируем
        # в PromptMixin._dump_last_gui_prompt (правильный слой: prompt,
        # а не транспорт). /api/last-prompt читает тот же файл.
        try:
            if hasattr(mind, "_dump_last_gui_prompt"):
                mind._dump_last_gui_prompt(messages, tools=tools)
        except Exception:
            pass

        resp = provider.chat(
            messages=messages,
            tools=tools if tools else None,
            stream=True,
            options=options,
        )

        full_content = ""
        full_thinking = ""
        tool_calls: List[Dict] = []
        compat = getattr(mind, "model_compat", {})
        _n_chunks = 0

        try:
            for line in resp.iter_lines():
                if not line:
                    continue
                _n_chunks += 1
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue

                msg = chunk.get("message") or {}

                # Extract user-visible text parts
                content_part, thinking_part, display_text, machine_text = (
                    extract_chat_parts(msg, compat))

                if machine_text:
                    full_content += machine_text
                if thinking_part:
                    full_thinking += thinking_part
                if display_text and on_token:
                    on_token(display_text)

                # Native tool_calls arrive on the last non-empty chunk
                tcs = msg.get("tool_calls") or chunk.get("tool_calls")
                if tcs:
                    for tc in tcs:
                        fn = tc.get("function", {})
                        name = fn.get("name")
                        if not name:
                            continue
                        args = fn.get("arguments") or {}
                        # Some providers return arguments as JSON string
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except Exception:
                                args = {}
                        if isinstance(args, dict):
                            args.pop("tool", None)
                            # Unwrap {"args": {...}} convention
                            if ("args" in args
                                    and isinstance(args["args"], dict)
                                    and len(args) == 1):
                                args = args["args"]
                        tool_calls.append({
                            "function": {"name": name, "arguments": args},
                        })
        finally:
            try:
                resp.close()
            except Exception:
                pass

        _log.data("llm_call_wrapper",
                  "chat_done",
                  f"elapsed={_t.time()-_t0:.1f}s chunks={_n_chunks} "
                  f"content_len={len(full_content)} "
                  f"tool_calls={len(tool_calls)}")

        # Token tracking (best-effort)
        try:
            from token_tracker import token_tracker
            token_tracker.record(
                model=getattr(mind, "model", "?"),
                provider=provider.provider_type,
                context="gui_react_chat",
                prompt_text=json.dumps(messages, ensure_ascii=False)[:8000],
                completion_text=full_content,
                reported_usage=getattr(resp, "usage", None),
            )
        except Exception:
            pass

        # thinking-only models: promote thinking to content if empty
        if not full_content and full_thinking:
            full_content = full_thinking

        return {
            "message": {
                "content": full_content,
                "thinking": full_thinking,
                "tool_calls": tool_calls,
            },
        }

    def _llm_fn(
        messages: List[Dict],
        tools: Optional[List],
        on_token: Optional[Callable[[str], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Entry point with pool rotation retry loop."""
        for attempt in range(MAX_POOL_RETRIES + 1):
            try:
                return _call_once(messages, tools, on_token=on_token)
            except _retryable as e:
                old_model = getattr(mind, "model", "?")
                is_rate = isinstance(e, RateLimitError)
                reason = "Rate limit" if is_rate else f"HTTP error ({e})"
                rotate_fn = getattr(mind, "rotate_pool_provider", None)
                if rotate_fn and rotate_fn():
                    new_model = getattr(mind, "model", "?")
                    try:
                        bus.emit_token(
                            f"\n⚠️ {reason} ({old_model}), "
                            f"переключение → {new_model}\n",
                            action_id=aid, channel=channel,
                        )
                    except Exception:
                        pass
                    if on_rotation:
                        try:
                            on_rotation(old_model, new_model, reason)
                        except Exception:
                            pass
                    continue
                # No rotation available — notify + bail out
                try:
                    bus.emit_token(
                        f"\n⚠️ {reason} ({old_model}). Попробуйте позже.\n",
                        action_id=aid, channel=channel,
                    )
                except Exception:
                    pass
                return None

        # Exhausted all rotations
        try:
            bus.emit_token(
                "\n⚠️ Все модели в пуле ограничены. Попробуйте позже.\n",
                action_id=aid, channel=channel,
            )
        except Exception:
            pass
        return None

    return _llm_fn
