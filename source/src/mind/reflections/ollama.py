"""
Koan Reflections — Mixin для вызовов Ollama LLM.

Содержит _call_ollama_interruptible (/api/generate) и
_call_ollama_chat_interruptible (/api/chat) — обе с прерыванием,
wall-clock таймаутом и прогрессом в GUI.
"""

import json
import re
import time
import threading
import requests
from typing import Optional, Dict, Any, List

from logger import log, _safe_print
from model_compat import extract_generate_parts, extract_chat_parts
from llm_provider import RateLimitError
from model_usage_owner import before_model_send, track_token_call


class OllamaMixin:
    """Mixin: вызовы Ollama с прерыванием и wall-clock таймаутом.

    Ожидает от хост-класса:
      _interrupted(), _ollama_url, _ollama_model, _ollama_options,
      _current_response, _current_mode, _push_activity(),
      STREAM_TIMEOUT, MAX_LLM_WALL_TIMEOUT
    """

    _THINKING_ACTIVITY_TOKEN_INTERVAL = 96
    _THINKING_ACTIVITY_PREVIEW_CHARS = 120

    def _push_thinking_activity(self, mode_name: str, full_text: str, token_count: int) -> None:
        """Lightweight activity ping — GUI only needs a preview, not the full stream."""
        text = (full_text or "").strip() or "Думаю..."
        preview = text[:self._THINKING_ACTIVITY_PREVIEW_CHARS]
        if len(text) > self._THINKING_ACTIVITY_PREVIEW_CHARS:
            preview += "…"
        self._push_activity(
            f"{mode_name}_thinking",
            preview,
            {"tokens": token_count},
        )

    # Flag: last LLM call returned None due to rate limit (not interrupt)
    _rate_limited: bool = False

    def _is_pool_active(self) -> bool:
        """Check if the current model comes from a pool (skip global backoff)."""
        default = getattr(self, '_default_ollama_model', '') or ''
        if default.startswith("pool:"):
            return True
        balancer = getattr(self, '_balancer', None)
        if balancer:
            mode_models = getattr(balancer, 'mode_models', {})
            current_mode = getattr(self, '_current_mode', '')
            profile = mode_models.get(current_mode, '')
            if profile.startswith("pool:"):
                return True
        return False

    # ── Live-feed: 🧠 mode · model · thinking… ─────────────────────────
    # Создаём запись при старте LLM-вызова, обновляем по ходу стрима,
    # финализируем при завершении/ошибке. Помогает видеть в фиде,
    # чем именно занят Koan прямо сейчас.

    def _llm_feed_start(self, *, api: str, tools_count: int = 0,
                        msgs_count: int = 0) -> Optional[int]:
        mode = self._current_mode or "background"
        model = self._ollama_model or "?"
        try:
            entry = self._push_feed(
                "llm_busy",
                f"🧠 {mode} · {model}",
                body="думаю…",
                data={"mode": mode, "model": model, "api": api,
                      "tools": tools_count, "msgs": msgs_count,
                      "stage": "started"},
                source="llm",
            )
            feed_id = entry.get("id") if isinstance(entry, dict) else None
            # Mirror в llm_actions (executing). Привязываем по feed_id.
            try:
                tools = getattr(self, "_tools_manager", None)
                runner = getattr(tools, "action_runner", None) if tools else None
                if runner is not None and feed_id:
                    handle = runner.start(
                        mode=mode, kind="text", source="llm",
                        goal=f"LLM call · {api}",
                        title=f"🧠 {mode} · {model}",
                    )
                    handle.mark_executing()
                    runner._update_data(handle, {"legacy_feed_managed": True,
                                                  "api": api,
                                                  "tools_count": tools_count})
                    if not hasattr(self, "_llm_action_handles"):
                        self._llm_action_handles = {}
                    self._llm_action_handles[feed_id] = handle
            except Exception:
                pass
            return feed_id
        except Exception:
            pass
        return None

    def _llm_feed_progress(self, feed_id: Optional[int], started_at: float,
                           tokens: int, preview: str = "") -> None:
        if not feed_id:
            return
        try:
            mode = self._current_mode or "background"
            model = self._ollama_model or "?"
            elapsed = time.monotonic() - started_at
            self._update_feed(
                feed_id,
                title=f"🧠 {mode} · {model} · {tokens}т · {elapsed:.0f}с",
                body=(preview or "думаю…"),
                data={"mode": mode, "model": model, "tokens": tokens,
                      "elapsed_s": round(elapsed, 1), "stage": "streaming"},
            )
        except Exception:
            pass

    def _llm_feed_done(self, feed_id: Optional[int], started_at: float,
                       tokens: int, summary: str,
                       tool_calls: int = 0) -> None:
        if not feed_id:
            return
        try:
            mode = self._current_mode or "background"
            model = self._ollama_model or "?"
            elapsed = time.monotonic() - started_at
            icon = "🛠" if tool_calls else "✓"
            body = (summary if summary else
                    (f"вызов {tool_calls} инструмент(а/ов)" if tool_calls else "пусто"))
            self._update_feed(
                feed_id,
                type="llm_done",
                title=f"{icon} {mode} · {model} · {tokens}т · {elapsed:.1f}с",
                body=body,
                data={"mode": mode, "model": model, "tokens": tokens,
                      "elapsed_s": round(elapsed, 2),
                      "tool_calls": tool_calls, "stage": "done"},
            )
        except Exception:
            pass
        # Завершить mirror-handle.
        try:
            handles = getattr(self, "_llm_action_handles", None)
            if handles and feed_id in handles:
                h = handles.pop(feed_id)
                h.complete(body_final=body, result_data={
                    "tokens": tokens, "tool_calls": tool_calls,
                })
        except Exception:
            pass

    def _llm_feed_failed(self, feed_id: Optional[int], started_at: float,
                         *, wall_timeout: bool = False) -> None:
        if not feed_id:
            return
        try:
            mode = self._current_mode or "background"
            model = self._ollama_model or "?"
            elapsed = time.monotonic() - started_at
            if wall_timeout:
                icon, reason = "⏱", "wall timeout"
            elif self._rate_limited:
                icon, reason = "⛔", "rate-limited"
            elif self._interrupted():
                icon, reason = "⏸", "прервано"
            else:
                icon, reason = "✗", "ошибка"
            self._update_feed(
                feed_id,
                type="llm_failed",
                title=f"{icon} {mode} · {model} · {elapsed:.1f}с · {reason}",
                data={"mode": mode, "model": model,
                      "elapsed_s": round(elapsed, 2),
                      "stage": "failed", "reason": reason},
            )
        except Exception:
            pass
        # Завершить mirror-handle (fail или cancel).
        try:
            handles = getattr(self, "_llm_action_handles", None)
            if handles and feed_id in handles:
                h = handles.pop(feed_id)
                if self._interrupted() and not wall_timeout:
                    h.cancel()
                else:
                    h.fail(error=reason)
        except Exception:
            pass

    @track_token_call
    def _call_ollama_interruptible(self, prompt: str, system: str = None) -> Optional[str]:
        """Вызов Ollama /api/generate с проверкой прерывания на каждом чанке.

        При interrupt() соединение обрывается принудительно через
        self._current_response.close(), чтобы GPU сразу освободился
        для пользовательского запроса.

        Wall-clock таймаут (MAX_LLM_WALL_TIMEOUT) — принудительно обрывает
        соединение если LLM не отвечает дольше N секунд (защита от зависания
        iter_lines() при частичном стриме).
        """
        self._rate_limited = False
        if self._interrupted():
            return None

        payload = {
            "model": self._ollama_model,
            "prompt": prompt,
            "stream": True,
            "options": self._ollama_options,
        }
        if system:
            payload["system"] = system

        _wall_timer = None  # threading.Timer for wall-clock timeout
        _wall_timed_out = False  # flag: wall-clock timeout fired
        _resp_holder = [None]  # mutable holder so wall timer can close resp

        # ── Wall-clock таймаут: стартует ДО generate(), покрывает и HTTP-connect ──
        def _on_wall_timeout():
            nonlocal _wall_timed_out
            _wall_timed_out = True
            log.warn("reflections",
                f"⏱ LLM wall-clock таймаут ({self.MAX_LLM_WALL_TIMEOUT}с) — обрываю соединение")
            r = _resp_holder[0]
            if r is not None:
                try:
                    r.close()
                except Exception:
                    pass
        _wall_timer = threading.Timer(self.MAX_LLM_WALL_TIMEOUT, _on_wall_timeout)
        _wall_timer.daemon = True
        _wall_timer.start()

        # ── Live feed entry ──
        _llm_feed_id = self._llm_feed_start(api="generate", msgs_count=1)
        _llm_feed_started = time.monotonic()
        _llm_feed_finalized = False

        try:
            # Use LLM provider if available, otherwise direct HTTP
            provider = getattr(self, '_llm_provider', None)
            if provider:
                resp = provider.generate(prompt, system=system, stream=True, options=self._ollama_options)
            else:
                before_model_send('ollama')
                resp = requests.post(
                    f"{self._ollama_url}/api/generate",
                    json=payload, stream=True, timeout=(10, self.STREAM_TIMEOUT),
                )
                resp.raise_for_status()

            if _wall_timed_out:
                # Таймаут сработал пока ждали generate()
                try:
                    resp.close()
                except Exception:
                    pass
                return None

            _resp_holder[0] = resp
            self._current_response = resp  # interrupt() обрывает через resp.close()

            full_response = ""
            _safe_print("\033[90m    ⏳ ", end="", flush=True)
            token_count = 0
            _repetition_aborted = False
            try:
                for line in resp.iter_lines():
                    if self._interrupted():
                        _safe_print(" (прервано)\033[0m")
                        return None
                    if line:
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        _, _, display_text, machine_text = extract_generate_parts(
                            chunk, getattr(self, "_ollama_compat", {}))
                        full_response += machine_text
                        token_count += 1
                        if token_count % 15 == 0:
                            _safe_print("·", end="", flush=True)
                        if token_count % self._THINKING_ACTIVITY_TOKEN_INTERVAL == 0:
                            mode_name = self._current_mode or "task"
                            self._push_thinking_activity(mode_name, full_response, token_count)

                        # Live feed update: каждые ~32 токена
                        if _llm_feed_id and token_count % 32 == 0:
                            self._llm_feed_progress(_llm_feed_id, _llm_feed_started,
                                                    token_count, full_response.strip())

                        # ── Детектор деградации: повторяющийся текст ──
                        if token_count % 40 == 0 and len(full_response) > 500:
                            tail = full_response[-800:]
                            for phrase_len in (80, 50, 30):
                                if len(tail) < phrase_len * 3:
                                    continue
                                phrase = tail[-phrase_len:]
                                count = tail.count(phrase)
                                if count >= 4:
                                    log.warn("reflections",
                                        f"⚠ Деградация LLM: фраза ({phrase_len} сим) "
                                        f"повторяется {count}x — обрываю стрим "
                                        f"(токенов: {token_count})")
                                    _safe_print(f" (деградация, {token_count} тк)\033[0m")
                                    _repetition_aborted = True
                                    try:
                                        resp.close()
                                    except Exception:
                                        pass
                                    break
                            if _repetition_aborted:
                                break

                            # Шаблонная деградация: модель перебирает синонимы
                            # ("Wait, I need to check if I should use 'X'..."),
                            # где идентичен только префикс строки. Считаем,
                            # сколько раз один и тот же префикс длиной 30 символов
                            # стартует строки в хвосте.
                            lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
                            if len(lines) >= 5:
                                from collections import Counter as _Counter
                                prefixes = _Counter(ln[:30] for ln in lines if len(ln) >= 30)
                                if prefixes:
                                    top_prefix, top_count = prefixes.most_common(1)[0]
                                    if top_count >= 5:
                                        log.warn("reflections",
                                            f"⚠ Деградация LLM: префикс строки "
                                            f"'{top_prefix[:40]}…' повторяется "
                                            f"{top_count}x — обрываю стрим "
                                            f"(токенов: {token_count})")
                                        _safe_print(f" (деградация-pfx, {token_count} тк)\033[0m")
                                        _repetition_aborted = True
                                        try:
                                            resp.close()
                                        except Exception:
                                            pass
                                        break
            finally:
                self._current_response = None
                if _wall_timer:
                    _wall_timer.cancel()
                try:
                    resp.close()
                except Exception:
                    pass

            # Если сработал wall-clock таймаут — возвращаем None
            if _wall_timed_out:
                _safe_print(" (wall timeout)\033[0m")
                return None

            # Деградация: обрезаем повторяющийся мусор
            if _repetition_aborted:
                if len(full_response) > 600:
                    full_response = full_response[:len(full_response) - 400]
                clean = full_response.strip()
                if clean:
                    clean += "\n\n[⚠ Ответ обрезан: деградация LLM]"
                return clean or None

            # Финальная отправка полного текста (последние токены могли не попасть в % 8)
            if full_response.strip():
                mode_name = self._current_mode or "task"
                self._push_thinking_activity(mode_name, full_response, token_count)

            _safe_print(" ✓\033[0m")
            # Live feed: финализируем запись
            self._llm_feed_done(_llm_feed_id, _llm_feed_started,
                                token_count, full_response.strip())
            _llm_feed_finalized = True
            # Token tracking
            try:
                from token_tracker import token_tracker
                _usage = getattr(resp, 'usage', None)
                token_tracker.record(
                    model=self._ollama_model,
                    provider=getattr(getattr(self, '_llm_provider', None), 'provider_type', 'ollama'),
                    context=self._current_mode or 'background',
                    prompt_text=prompt,
                    completion_text=full_response,
                    reported_usage=_usage,
                )
            except Exception:
                pass
            return full_response

        except requests.exceptions.ConnectionError:
            _safe_print("\033[0m")
            if self._interrupted() or _wall_timed_out:
                if _wall_timed_out:
                    log.warn("reflections", "LLM обрыв по wall-clock таймауту")
                return None  # Нормальный обрыв через interrupt() или wall timeout
            log.warn("reflections", "Ollama недоступен")
            return None
        except RateLimitError as e:
            _safe_print("\033[0m")
            _model = self._ollama_model or "?"
            if self._is_pool_active():
                # Mark model as rate-limited in balancer (60s cooldown)
                _profile = getattr(self, '_active_pool_profile', None)
                if _profile:
                    _cooldown = max(30.0, getattr(e, 'retry_after', 60.0))
                    self._balancer.mark_pool_model_rate_limited(
                        _profile, cooldown=_cooldown)
                    log.warn("reflections",
                        f"\u26a0 Rate limit on {_model} — "
                        f"cooldown {_cooldown:.0f}s, pool will rotate")
                else:
                    log.warn("reflections",
                        f"\u26a0 Rate limit on {_model} — pool will rotate on next cycle")
            else:
                _backoff = max(30.0, getattr(e, 'retry_after', 30.0))
                self._rate_limit_until = time.monotonic() + _backoff
                self._rate_limited = True
                log.warn("reflections",
                    f"\u26a0 Rate limit (429): backoff {_backoff:.0f}с до "
                    f"{time.strftime('%H:%M:%S', time.localtime(time.time() + _backoff))}")
            return None
        except Exception as e:
            _safe_print("\033[0m")
            if self._interrupted() or _wall_timed_out:
                if _wall_timed_out:
                    log.warn("reflections", "LLM обрыв по wall-clock таймауту")
                return None
            # Проверка на 429 в обычном HTTPError (если не через _post_with_retry)
            _resp = getattr(e, 'response', None)
            if _resp is not None and getattr(_resp, 'status_code', 0) == 429:
                self._rate_limit_until = time.monotonic() + 30.0
                self._rate_limited = True
                log.warn("reflections", "\u26a0 Rate limit (429 raw): backoff 30с")
                return None
            log.warn("reflections", f"Ошибка LLM: {e}")
            return None
        finally:
            if _wall_timer:
                _wall_timer.cancel()
            # Live feed: финализируем при ошибке/прерывании
            if _llm_feed_id is not None and not _llm_feed_finalized:
                self._llm_feed_failed(_llm_feed_id, _llm_feed_started,
                                      wall_timeout=_wall_timed_out)

    @track_token_call
    def _call_ollama_chat_interruptible(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
    ) -> Optional[Dict]:
        """Вызов Ollama /api/chat с native tool calling и проверкой прерывания.

        Args:
            messages: Список сообщений [{role, content, tool_calls?, tool_name?}]
            tools: JSON Schema инструментов для native tool calling

        Returns:
            {"content": str, "tool_calls": list} или None при ошибке/прерывании
        """
        self._rate_limited = False
        if self._interrupted():
            return None

        payload: Dict[str, Any] = {
            "model": self._ollama_model,
            "messages": messages,
            "stream": True,
            "options": self._ollama_options,
        }
        if tools:
            payload["tools"] = tools

        _wall_timer = None
        _wall_timed_out = False
        _resp_holder = [None]  # mutable holder so wall timer can close resp

        # ── Wall-clock таймаут: стартует ДО chat(), покрывает и HTTP-connect ──
        def _on_wall_timeout():
            nonlocal _wall_timed_out
            _wall_timed_out = True
            log.warn("reflections",
                f"⏱ LLM wall-clock таймаут ({self.MAX_LLM_WALL_TIMEOUT}с) — обрываю")
            r = _resp_holder[0]
            if r is not None:
                try:
                    r.close()
                except Exception:
                    pass
        _wall_timer = threading.Timer(self.MAX_LLM_WALL_TIMEOUT, _on_wall_timeout)
        _wall_timer.daemon = True
        _wall_timer.start()

        # ── Live feed entry ──
        _llm_feed_id = self._llm_feed_start(
            api="chat", tools_count=len(tools) if tools else 0,
            msgs_count=len(messages))
        _llm_feed_started = time.monotonic()
        _llm_feed_finalized = False

        try:
            # Use LLM provider if available, otherwise direct HTTP
            provider = getattr(self, '_llm_provider', None)
            if provider:
                resp = provider.chat(messages, tools=tools, stream=True, options=self._ollama_options)
            else:
                before_model_send('ollama')
                resp = requests.post(
                    f"{self._ollama_url}/api/chat",
                    json=payload, stream=True, timeout=(10, self.STREAM_TIMEOUT),
                )
                resp.raise_for_status()

            if _wall_timed_out:
                try:
                    resp.close()
                except Exception:
                    pass
                return None

            _resp_holder[0] = resp
            self._current_response = resp

            full_content = ""
            full_thinking = ""
            tool_calls_raw: List[Dict] = []
            _safe_print("\033[90m    ⏳ ", end="", flush=True)
            token_count = 0
            _repetition_aborted = False

            try:
                for line in resp.iter_lines():
                    if self._interrupted():
                        _safe_print(" (прервано)\033[0m")
                        return None
                    if line:
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        msg = chunk.get("message", {})
                        _, thinking_text, _, machine_text = extract_chat_parts(msg, getattr(self, "_ollama_compat", {}))
                        full_content += machine_text
                        full_thinking += thinking_text
                        # Собираем native tool_calls
                        if msg.get("tool_calls"):
                            tool_calls_raw.extend(msg["tool_calls"])
                        token_count += 1
                        if token_count % 15 == 0:
                            _safe_print("·", end="", flush=True)
                        if token_count % self._THINKING_ACTIVITY_TOKEN_INTERVAL == 0:
                            mode_name = self._current_mode or "task"
                            self._push_thinking_activity(mode_name, full_content, token_count)

                        # Live feed update: каждые ~32 токена обновляем body
                        if _llm_feed_id and token_count % 32 == 0:
                            _preview = re.sub(r'<think>[\s\S]*?</think>', '',
                                              full_content).strip()
                            self._llm_feed_progress(_llm_feed_id, _llm_feed_started,
                                                    token_count, _preview)

                        # ── Детектор деградации: повторяющийся текст ──
                        if token_count % 40 == 0 and len(full_content) > 500:
                            tail = full_content[-800:]
                            # Ищем фразу длиной 30-120 символов, повторяющуюся 4+ раз
                            for phrase_len in (80, 50, 30):
                                if len(tail) < phrase_len * 3:
                                    continue
                                phrase = tail[-phrase_len:]
                                count = tail.count(phrase)
                                if count >= 4:
                                    log.warn("reflections",
                                        f"⚠ Деградация LLM: фраза ({phrase_len} сим) "
                                        f"повторяется {count}x — обрываю стрим "
                                        f"(токенов: {token_count})")
                                    _safe_print(f" (деградация, {token_count} тк)\033[0m")
                                    _repetition_aborted = True
                                    try:
                                        resp.close()
                                    except Exception:
                                        pass
                                    break
                            if _repetition_aborted:
                                break
            finally:
                self._current_response = None
                if _wall_timer:
                    _wall_timer.cancel()
                try:
                    resp.close()
                except Exception:
                    pass

            if _wall_timed_out:
                _safe_print(" (wall timeout)\033[0m")
                return None

            # Деградация: обрезаем повторяющийся мусор, возвращаем усечённый ответ
            if _repetition_aborted:
                # Обрезаем до начала повторений (примерно)
                if len(full_content) > 600:
                    full_content = full_content[:len(full_content) - 400]
                clean = re.sub(r'<think>[\s\S]*?</think>', '', full_content).strip()
                if clean:
                    clean += "\n\n[⚠ Ответ обрезан: обнаружена деградация (зацикленный текст)]"
                return {"content": clean or "[Деградация LLM — ответ обрезан]", "tool_calls": tool_calls_raw}

            if full_content.strip():
                mode_name = self._current_mode or "task"
                self._push_thinking_activity(mode_name, full_content, token_count)

            _safe_print(" ✓\033[0m")

            # Убираем <think>...</think> блоки
            clean = re.sub(r'<think>[\s\S]*?</think>', '', full_content).strip()

            # Live feed: финализируем запись
            self._llm_feed_done(_llm_feed_id, _llm_feed_started,
                                token_count, clean,
                                tool_calls=len(tool_calls_raw))
            _llm_feed_finalized = True

            # Token tracking
            try:
                from token_tracker import token_tracker
                _usage = getattr(resp, 'usage', None)
                token_tracker.record(
                    model=self._ollama_model,
                    provider=getattr(getattr(self, '_llm_provider', None), 'provider_type', 'ollama'),
                    context=self._current_mode or 'background_chat',
                    prompt_messages=messages,
                    completion_text=clean,
                    reported_usage=_usage,
                )
            except Exception:
                pass

            result = {"content": clean, "tool_calls": tool_calls_raw}
            if full_thinking and getattr(provider, "echo_reasoning", False):
                result["reasoning_content"] = full_thinking
            return result

        except requests.exceptions.ConnectionError:
            _safe_print("\033[0m")
            if self._interrupted() or _wall_timed_out:
                return None
            log.warn("reflections", "Ollama недоступен")
            return None
        except RateLimitError as e:
            _safe_print("\033[0m")
            _model = self._ollama_model or "?"
            if self._is_pool_active():
                # Mark model as rate-limited in balancer (60s cooldown)
                _profile = getattr(self, '_active_pool_profile', None)
                if _profile:
                    _cooldown = max(30.0, getattr(e, 'retry_after', 60.0))
                    self._balancer.mark_pool_model_rate_limited(
                        _profile, cooldown=_cooldown)
                    log.warn("reflections",
                        f"\u26a0 Rate limit on {_model} — "
                        f"cooldown {_cooldown:.0f}s, pool will rotate")
                else:
                    log.warn("reflections",
                        f"\u26a0 Rate limit on {_model} — pool will rotate on next cycle")
            else:
                _backoff = max(30.0, getattr(e, 'retry_after', 30.0))
                self._rate_limit_until = time.monotonic() + _backoff
                self._rate_limited = True
                log.warn("reflections",
                    f"\u26a0 Rate limit (429): backoff {_backoff:.0f}с до "
                    f"{time.strftime('%H:%M:%S', time.localtime(time.time() + _backoff))}")
            return None
        except Exception as e:
            _safe_print("\033[0m")
            if self._interrupted() or _wall_timed_out:
                return None
            # Детализация HTTP-ошибок (400, 422 и т.д.)
            _detail = ""
            # Проверка на 429 в обычном HTTPError (не через _post_with_retry)
            _resp = getattr(e, 'response', None)
            if _resp is not None:
                try:
                    _detail = _resp.text[:500]
                except Exception:
                    pass
                if _resp.status_code == 429:
                    _backoff = 30.0
                    self._rate_limit_until = time.monotonic() + _backoff
                    self._rate_limited = True
                    log.warn("reflections",
                        f"\u26a0 Rate limit (429 raw): backoff {_backoff:.0f}с")
                    if _detail:
                        log.warn("reflections", f"LLM response body: {_detail}")
                    return None
            log.warn("reflections", f"Ошибка LLM chat: {e}")
            if _detail:
                log.warn("reflections", f"LLM response body: {_detail}")
            return None
        finally:
            if _wall_timer:
                _wall_timer.cancel()
            # Live feed: если запись не была финализирована (ошибка/прерывание/rate-limit)
            if _llm_feed_id is not None and not _llm_feed_finalized:
                self._llm_feed_failed(_llm_feed_id, _llm_feed_started,
                                      wall_timeout=_wall_timed_out)
