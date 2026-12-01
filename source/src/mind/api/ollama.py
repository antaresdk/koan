"""
OllamaMixin — HTTP-коммуникация с Ollama API (/api/generate).

Используется вспомогательными путями consciousness (think/analyze/compile/
optimize) и планировщиком. Основной ReAct-цикл GUI-агента работает через
`llm_call_wrapper.make_gui_llm_fn` + `agent_executor_v2.AgentExecutor`.

Два метода:
    _call_ollama        — /api/generate (stream + sync + retry)
    _call_ollama_silent — /api/generate стриминг с индикатором прогресса
"""

import json
import re
import time
import requests
from typing import Optional

from logger import log, _safe_print
from model_compat import extract_generate_parts
from model_usage_owner import before_model_send, track_token_call


class OllamaMixin:
    """Ollama HTTP communication layer."""

    @track_token_call
    def _call_ollama(
            self, prompt: str, system: Optional[str] = None,
            stream: bool = False, think: Optional[bool] = None) -> Optional[str]:
        """Вызов Ollama API с retry и exponential backoff.

        Возвращает:
            str — ответ модели
            None — ошибка соединения/таймаут (вызывающий код должен обработать)
        """
        mode = "stream" if stream else "sync"
        prompt_preview = prompt[:80].replace('\n', ' ')
        log.action("ollama", f"Запрос ({mode})", prompt_preview)
        if system:
            log.data("ollama", "system", system[:60].replace('\n', ' ') + "...")

        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": stream,
            "options": self.config.get("options", {})
        }
        compat = getattr(self, "model_compat", {})
        max_retries = 3

        if system:
            payload["system"] = system

        # НЕ отправляем think — модели с thinking field отдают его автоматически
        if stream:
            # Streaming
            try:
                provider = getattr(self, 'llm_provider', None)
                if provider:
                    resp = provider.generate(prompt, system=system, stream=True, options=payload.get('options'))
                else:
                    before_model_send('ollama')
                    resp = requests.post(
                        f"{self.base_url}/api/generate",
                        json=payload,
                        stream=True,
                        timeout=300  # 5 min timeout
                    )
                    resp.raise_for_status()
                log.ok("ollama", "Стрим открыт, генерация...")
                log.response_start("ollama", "Стрим")

                full_response = ""
                try:
                    for line in resp.iter_lines():
                        if line:
                            try:
                                chunk = json.loads(line)
                            except json.JSONDecodeError:
                                log.warn("ollama", "Malformed chunk skipped")
                                continue
                            _, _, display_text, machine_text = extract_generate_parts(chunk, compat)
                            full_response += machine_text
                            if display_text:
                                _safe_print(display_text, end="", flush=True)
                                log.response_chunk(display_text)
                finally:
                    resp.close()
                _safe_print()  # Новая строка в конце
                clean = re.sub(r'<think>[\s\S]*?</think>', '', full_response).strip()
                log.response_end("ollama", len(clean))
                # Token tracking
                try:
                    from token_tracker import token_tracker
                    _usage = getattr(resp, 'usage', None)
                    token_tracker.record(
                        model=self.model,
                        provider=getattr(self, 'llm_provider', None) and self.llm_provider.provider_type or 'ollama',
                        context='generate',
                        prompt_text=prompt,
                        completion_text=clean or full_response,
                        reported_usage=_usage,
                    )
                except Exception:
                    pass
                return clean if clean else full_response.strip()
            except KeyboardInterrupt:
                _safe_print("\n")
                log.warn("ollama", "Прервано пользователем (Ctrl+C)")
                raise
            except requests.exceptions.HTTPError as e:
                log.error("ollama", f"HTTP ошибка: {e}")
                return None
            except requests.exceptions.ChunkedEncodingError:
                log.error("ollama", "Соединение прервано — модель перезагружается")
                return None
            except requests.exceptions.Timeout:
                log.error("ollama", "Таймаут (300с)")
                return None
        else:
            # Sync — retry с exponential backoff
            for attempt in range(1, max_retries + 1):
                try:
                    provider = getattr(self, 'llm_provider', None)
                    if provider:
                        data = provider.generate_sync(prompt, system=system, options=payload.get('options'))
                    else:
                        before_model_send('ollama')
                        response = requests.post(
                            f"{self.base_url}/api/generate",
                            json=payload,
                            timeout=300
                        )
                        response.raise_for_status()
                        data = response.json()
                    if "error" in data:
                        log.error("ollama", f"Ollama error: {data['error']}")
                        return None
                    _, _, _, machine_text = extract_generate_parts(data, compat)
                    result = machine_text
                    # Очистка <think> блоков
                    clean = re.sub(r'<think>[\s\S]*?</think>', '', result).strip()
                    result = clean if clean else result.strip()
                    log.ok("ollama", f"Ответ получен ({len(result)} символов)")
                    log.response_full("ollama", result)
                    # Token tracking
                    try:
                        from token_tracker import token_tracker
                        token_tracker.record(
                            model=self.model,
                            provider=(
                                getattr(self, 'llm_provider', None)
                                and self.llm_provider.provider_type or 'ollama'
                            ),
                            context='generate_sync',
                            prompt_text=prompt,
                            completion_text=result,
                            reported_usage=data.get('usage'),
                        )
                    except Exception:
                        pass
                    return result
                except KeyboardInterrupt:
                    raise
                except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                        requests.exceptions.HTTPError) as e:
                    if attempt < max_retries:
                        delay = 2 ** attempt  # 2, 4, 8 секунд
                        log.warn("ollama", f"Попытка {attempt}/{max_retries} не удалась: {e}. Повтор через {delay}с...")
                        time.sleep(delay)
                    else:
                        log.error("ollama", f"Все {max_retries} попыток исчерпаны: {e}")
                        return None
                except Exception as e:
                    log.error("ollama", f"Ошибка: {e}")
                    return None
            return None

    @track_token_call
    def _call_ollama_silent(
            self, prompt: str, system: Optional[str] = None,
            think: Optional[bool] = None) -> Optional[str]:
        """Вызов Ollama: стриминг с индикатором прогресса и retry.

        Возвращает:
            str — ответ модели
            None — ошибка соединения/таймаут
        """
        prompt_preview = prompt[:80].replace('\n', ' ')
        log.action("ollama", "Запрос (agent)", prompt_preview)

        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": True,
            "options": self.config.get("options", {})
        }

        if system:
            payload["system"] = system
        # НЕ отправляем think — opus-distil отдаёт всё в thinking field

        max_retries = 3

        for attempt in range(1, max_retries + 1):
            try:
                provider = getattr(self, 'llm_provider', None)
                if provider:
                    response = provider.generate(prompt, system=system, stream=True, options=payload.get('options'))
                else:
                    before_model_send('ollama')
                    response = requests.post(
                        f"{self.base_url}/api/generate",
                        json=payload,
                        stream=True,
                        timeout=300
                    )
                    response.raise_for_status()
                log.response_start("ollama", "Agent ответ")

                full_response = ""
                token_count = 0
                _safe_print("\033[90m    ⏳ ", end="", flush=True)
                try:
                    for line in response.iter_lines():
                        if line:
                            try:
                                chunk = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            _, _, display_text, machine_text = extract_generate_parts(
                        chunk, getattr(self, "model_compat", {}))
                            full_response += machine_text
                            log.response_chunk(display_text)
                            token_count += 1
                            if token_count % 15 == 0:
                                _safe_print("·", end="", flush=True)
                finally:
                    response.close()
                _safe_print(" ✓\033[0m")

                # Очистка <think>...</think> блоков
                clean = re.sub(r'<think>[\s\S]*?</think>', '', full_response).strip()
                log.response_end("ollama", len(clean))
                # Token tracking
                try:
                    from token_tracker import token_tracker
                    _usage = getattr(response, 'usage', None)
                    token_tracker.record(
                        model=self.model,
                        provider=getattr(self, 'llm_provider', None) and self.llm_provider.provider_type or 'ollama',
                        context='agent',
                        prompt_text=prompt,
                        completion_text=clean or full_response,
                        reported_usage=_usage,
                    )
                except Exception:
                    pass
                return clean if clean else full_response.strip()
            except KeyboardInterrupt:
                _safe_print("\033[0m")
                log.warn("ollama", "Прервано пользователем (Ctrl+C)")
                raise
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                    requests.exceptions.ChunkedEncodingError, requests.exceptions.HTTPError) as e:
                _safe_print("\033[0m")
                if attempt < max_retries:
                    delay = 2 ** attempt
                    log.warn("ollama", f"Попытка {attempt}/{max_retries} не удалась: {e}. Повтор через {delay}с...")
                    time.sleep(delay)
                else:
                    log.error("ollama", f"Все {max_retries} попыток исчерпаны: {e}")
                    return None
            except Exception as e:
                _safe_print("\033[0m")
                log.error("ollama", f"Ошибка: {e}")
                return None
        return None
