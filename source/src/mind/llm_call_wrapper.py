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
from model_usage_owner import track_token_call


def make_bound_llm_fn(host, binding):
    """Consume only the retained graph; no Mind/provider/pool/Tools readers.

    The logical-call owner remains active across stream consumption. Concrete
    provider retries obtain separate reservations; this wrapper never rotates.
    Every streamed token and returned result is revalidated before publication.
    """
    from model_compat import extract_chat_parts
    graph = host.graph(binding)
    admission = host._delivery_policy._graph_admission

    def llm_fn(messages, tools, on_token=None, body_image_session=None,
               body_screen_text_session=None):
        if body_image_session is not None or body_screen_text_session is not None:
            raise ValueError('bound private delivery unavailable')
        if host.graph(binding) is not graph or tools != graph.schemas():
            raise ValueError('bound schema unavailable')
        content, thinking, tool_calls = '', '', []
        compat = graph.compat()
        with admission.scope(binding):
            response = graph.chat(messages, stream=True)
            try:
                for line in response.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    message = chunk.get('message') or {}
                    _, part_thinking, display, machine = extract_chat_parts(message, compat)
                    host.graph(binding)
                    content += machine or ''
                    thinking += part_thinking or ''
                    if display and on_token:
                        host.publication(binding, on_token)(display)
                    for tc in message.get('tool_calls') or chunk.get('tool_calls') or []:
                        fn = tc.get('function') or {}
                        args = fn.get('arguments')
                        if type(args) is str:
                            args = json.loads(args)
                        if fn.get('name') != 'body_request':
                            raise ValueError('bound tool unavailable')
                        # Validate even before offering a call to AgentExecutor.
                        args = graph.validate_arguments(args)
                        tool_calls.append({'function': {'name': 'body_request', 'arguments': args}})
            finally:
                # Do not swallow uncertain close: provider retains its exact
                # call/send owners until a later proven completion.
                response.close()
        host.graph(binding)
        if not content and thinking and not tool_calls:
            content = thinking
        return {'message': {'content': content, 'thinking': thinking, 'tool_calls': tool_calls}}

    return llm_fn


# ══════════════════════════════════════════════════════════════════════
#  Chat-API factory (preferred path)
# ══════════════════════════════════════════════════════════════════════

def make_gui_llm_fn(
    mind,
    channel: str,
    aid: int,
    bus,
    on_rotation: Optional[Callable[[str, str, str], None]] = None,
    user_image_lease=None,
    *, _continuation_invoke=None,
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

    @track_token_call
    def _call_once(
        messages: List[Dict],
        tools: Optional[List],
        on_token: Optional[Callable[[str], None]] = None,
        body_image_session=None,
        body_screen_text_session=None,
        user_image_attempt=False,
    ) -> Optional[Dict[str, Any]]:
        """One attempt: invoke chat, consume stream, aggregate response."""
        from logger import log as _log
        provider = mind.llm_provider
        options = mind.config.get("options", {}) if hasattr(
            mind, "config") else {}
        image_attempt = (body_image_session.prepare(
            provider, getattr(mind, "config", None), messages)
            if body_image_session is not None else None)

        text_attempt = (body_screen_text_session.prepare(provider, getattr(mind, "config", None), messages)
                        if body_screen_text_session is not None else None)
        if image_attempt is not None and text_attempt is not None:
            body_image_session.close()
            body_screen_text_session.close()
            raise ValueError("private delivery conflict")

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

        if user_image_attempt:
            resp = user_image_lease.send(messages, tools=tools if tools else None)
        elif text_attempt is not None:
            resp = text_attempt.send(tools=tools if tools else None, stream=True)
        elif image_attempt is not None:
            resp = image_attempt.send(tools=tools if tools else None, stream=True)
        else:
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
                    if text_attempt is not None:
                        raise ValueError("local screen text delivery failed") from None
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
                            if name != "body_request":
                                args.pop("tool", None)
                            # Unwrap {"args": {...}} convention
                            if ("args" in args
                                    and isinstance(args["args"], dict)
                                    and len(args) == 1):
                                args = args["args"]
                        tool_calls.append({
                            "function": {"name": name, "arguments": args},
                        })
        except Exception:
            # The private attempt is consumed when send starts. A streamed
            # transport failure must not escape into the ordinary pool retry.
            if text_attempt is not None:
                raise ValueError("local screen text delivery failed") from None
            raise
        finally:
            try:
                resp.close()
            except Exception:
                if text_attempt is not None:
                    raise ValueError("local screen text delivery failed") from None

        _log.data("llm_call_wrapper",
                  "chat_done",
                  f"elapsed={_t.time()-_t0:.1f}s chunks={_n_chunks} "
                  f"content_len={len(full_content)} "
                  f"tool_calls={len(tool_calls)}")

        # Token tracking (best-effort)
        try:
            from token_tracker import token_tracker
            guarded(lambda: token_tracker.record(
                model=getattr(mind, "model", "?"),
                provider=provider.provider_type,
                context="gui_react_chat",
                prompt_text=json.dumps(messages, ensure_ascii=False)[:8000],
                completion_text=full_content,
                reported_usage=getattr(resp, "usage", None),
            ))
        except Exception:
            pass

        # thinking-only models: promote thinking to content if empty.
        # Шаг с tool_calls без текста — не такой случай: ход мысли не ответ.
        if not full_content and full_thinking and not tool_calls:
            full_content = full_thinking

        message = {
            "content": full_content,
            "thinking": full_thinking,
            "tool_calls": tool_calls,
        }
        if full_thinking and getattr(provider, "echo_reasoning", False):
            message["reasoning_content"] = full_thinking

        return {"message": message}

    def guarded(call):
        # Private factory injection from the exact trusted host binding. Model
        # kwargs never reach this seam. Legacy callers keep identical behavior.
        return call() if _continuation_invoke is None else _continuation_invoke(call)

    user_image_attempted = False

    def _llm_fn(
        messages: List[Dict],
        tools: Optional[List],
        on_token: Optional[Callable[[str], None]] = None,
        body_image_session=None,
        body_screen_text_session=None,
    ) -> Optional[Dict[str, Any]]:
        """Entry point with pool rotation retry loop."""
        nonlocal user_image_attempted
        if user_image_lease is not None and not user_image_attempted:
            user_image_attempted = True
            if body_image_session is not None or body_screen_text_session is not None:
                user_image_lease.close()
                if body_image_session is not None: body_image_session.close()
                if body_screen_text_session is not None: body_screen_text_session.close()
                from user_image_ingress import UserImageError
                raise UserImageError(403, "image_routes_conflict")
            # Outside rotation: even an unknown send outcome is final.
            return _call_once(messages, tools, on_token=on_token,
                              user_image_attempt=True)
        for attempt in range(MAX_POOL_RETRIES + 1):
            try:
                return guarded(lambda: _call_once(messages, tools, on_token=on_token,
                                  body_image_session=body_image_session,
                                  body_screen_text_session=body_screen_text_session))
            except _retryable as e:
                if body_image_session is not None:
                    body_image_session.note_retry(messages)
                old_model = getattr(mind, "model", "?")
                is_rate = isinstance(e, RateLimitError)
                owner_message = getattr(e, "owner_message", "")
                reason = "Rate limit" if is_rate else (
                    owner_message or f"HTTP error ({e})")
                rotate_fn = getattr(mind, "rotate_pool_provider", None)
                if rotate_fn and guarded(rotate_fn):
                    new_model = getattr(mind, "model", "?")
                    try:
                        guarded(lambda: bus.emit_token(
                            f"\n⚠️ {reason} ({old_model}), "
                            f"переключение → {new_model}\n",
                            action_id=aid, channel=channel,
                        ))
                    except Exception:
                        pass
                    if on_rotation:
                        try:
                            guarded(lambda: on_rotation(old_model, new_model, reason))
                        except Exception:
                            pass
                    continue
                # No rotation available — notify + bail out
                try:
                    notice = (f"{owner_message} ({old_model})" if owner_message
                              else f"{reason} ({old_model}). Попробуйте позже.")
                    guarded(lambda: bus.emit_token(
                        f"\n⚠️ {notice}\n",
                        action_id=aid, channel=channel,
                    ))
                except Exception:
                    pass
                return None

        # Exhausted all rotations
        try:
            guarded(lambda: bus.emit_token(
                "\n⚠️ Все модели в пуле ограничены. Попробуйте позже.\n",
                action_id=aid, channel=channel,
            ))
        except Exception:
            pass
        return None

    return _llm_fn
