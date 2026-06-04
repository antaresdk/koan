"""
Koan LLM Provider — абстракция для облачных и локальных LLM.

Провайдеры:
  OllamaProvider       — локальный Ollama (/api/generate + /api/chat)
  OpenAICompatProvider — OpenAI-совместимые API (xAI Grok, OpenAI, Groq, …)

Каждый провайдер возвращает данные в ЕДИНОМ формате,
совместимом с extract_generate_parts / extract_chat_parts из model_compat.py:
  generate chunk: {"response": str, "thinking": str, "done": bool}
  chat chunk:     {"message": {"content": str, "thinking": str, "tool_calls": [...]}, "done": bool}

Это позволяет всему остальному коду не знать о формате конкретного API.
"""

from __future__ import annotations

import json
import os
import time
import requests
from typing import Any, Dict, List, Optional

from logger import log

import base64 as _b64_mod

def _detect_image_mime(b64_data: str) -> str:
    """Detect image MIME type from base64-encoded data."""
    try:
        header = _b64_mod.b64decode(b64_data[:32])[:4]
    except Exception:
        return "image/png"
    if header[:3] == b'\xff\xd8\xff':
        return "image/jpeg"
    if header[:4] == b'\x89PNG':
        return "image/png"
    if header[:4] in (b'RIFF', b'WEBP'):
        return "image/webp"
    if header[:3] == b'GIF':
        return "image/gif"
    return "image/png"


# ═══════════════════════════════════════════
#  Базовый провайдер
# ═══════════════════════════════════════════

class LLMProvider:
    """Базовый интерфейс LLM-провайдера."""

    provider_type: str = "base"

    def __init__(self, config: Dict[str, Any]):
        self.model = config.get("model", "")
        self.options = config.get("options", {}) or {}

    # ── /api/generate-like ──

    def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        stream: bool = True,
        options: Optional[Dict] = None,
        images: Optional[List[str]] = None,
    ) -> requests.Response:
        """Текстовая генерация (prompt → response).

        Args:
            images: список base64-encoded изображений (без data: prefix).

        Returns:
            requests.Response с включённым стримингом.
            Каждая строка — JSON-объект в формате Ollama:
              {"response": "...", "thinking": "...", "done": false}
        """
        raise NotImplementedError

    def generate_sync(
        self,
        prompt: str,
        system: Optional[str] = None,
        options: Optional[Dict] = None,
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Синхронная текстовая генерация.

        Returns:
            dict в формате Ollama: {"response": "...", "thinking": "...", "done": true}
        """
        raise NotImplementedError

    # ── /api/chat-like ──

    def chat(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
        stream: bool = True,
        options: Optional[Dict] = None,
    ) -> requests.Response:
        """Chat-генерация с tool calling.

        Returns:
            requests.Response с включённым стримингом.
            Каждая строка — JSON в формате Ollama:
              {"message": {"content": "...", "thinking": "...", "tool_calls": [...]}, "done": false}
        """
        raise NotImplementedError

    def chat_sync(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
        options: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        """Синхронный chat.

        Returns:
            dict: {"message": {"content": "...", "tool_calls": [...]}, "done": true}
        """
        raise NotImplementedError

    # ── Health check ──

    def is_alive(self) -> bool:
        """Проверить доступность провайдера."""
        raise NotImplementedError

    def describe(self) -> Dict[str, Any]:
        """Краткое описание провайдера для UI."""
        return {
            "provider": self.provider_type,
            "model": self.model,
        }


# ═══════════════════════════════════════════
#  Ollama Provider (локальный)
# ═══════════════════════════════════════════

class OllamaProvider(LLMProvider):
    """Провайдер для локального Ollama."""

    provider_type = "ollama"

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        # Pool-модели должны оборачиваться PoolProvider, а не передаваться
        # в Ollama как имя модели. Это регрессия-guard.
        if isinstance(self.model, str) and self.model.startswith("pool:"):
            raise ValueError(
                f"OllamaProvider cannot wrap pool model '{self.model}'. "
                "Use create_provider() — pools are served by PoolProvider."
            )
        host = config.get("host", "127.0.0.1")
        port = config.get("port", 11434)
        self.base_url = f"http://{host}:{port}"
        self.keepalive = config.get("keepalive", "24h")

    def generate(self, prompt, system=None, stream=True, options=None, images=None):
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": stream,
            "options": options or self.options,
        }
        if system:
            payload["system"] = system
        if self.keepalive:
            payload["keep_alive"] = self.keepalive
        if images:
            payload["images"] = images  # Ollama native vision support

        resp = requests.post(
            f"{self.base_url}/api/generate",
            json=payload,
            stream=stream,
            timeout=(10, 300),
        )
        resp.raise_for_status()
        return resp

    def generate_sync(self, prompt, system=None, options=None, images=None):
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": options or self.options,
        }
        if system:
            payload["system"] = system
        if self.keepalive:
            payload["keep_alive"] = self.keepalive
        if images:
            payload["images"] = images

        resp = requests.post(
            f"{self.base_url}/api/generate",
            json=payload,
            timeout=300,
        )
        resp.raise_for_status()
        return resp.json()

    def chat(self, messages, tools=None, stream=True, options=None):
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "options": options or self.options,
        }
        if tools:
            payload["tools"] = tools
        if self.keepalive:
            payload["keep_alive"] = self.keepalive

        resp = requests.post(
            f"{self.base_url}/api/chat",
            json=payload,
            stream=stream,
            timeout=(10, 300),
        )
        resp.raise_for_status()
        return resp

    def chat_sync(self, messages, tools=None, options=None):
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": options or self.options,
        }
        if tools:
            payload["tools"] = tools
        if self.keepalive:
            payload["keep_alive"] = self.keepalive

        resp = requests.post(
            f"{self.base_url}/api/chat",
            json=payload,
            timeout=300,
        )
        resp.raise_for_status()
        return resp.json()

    def is_alive(self) -> bool:
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=5)
            return r.status_code == 200
        except Exception:
            return False

    def describe(self):
        return {
            "provider": self.provider_type,
            "model": self.model,
            "base_url": self.base_url,
            "local": True,
        }


# ═══════════════════════════════════════════
#  OpenAI-Compatible Provider (xAI, OpenAI, Groq, …)
# ═══════════════════════════════════════════

# Маппинг Ollama options → OpenAI параметры
_OLLAMA_TO_OPENAI_OPTS = {
    "temperature": "temperature",
    "top_p": "top_p",
    # num_ctx — размер контекста, НЕ длина ответа. НЕ маппим в max_tokens.
    "repeat_penalty": "frequency_penalty",
    "presence_penalty": "presence_penalty",  # прямой проброс
    "max_tokens": "max_tokens",              # явный лимит вывода (не num_ctx!)
}

# Известные cloud-провайдеры: (name → default base_url)
CLOUD_PROVIDERS = {
    "xai":        "https://api.x.ai",
    "grok":       "https://api.x.ai",
    "openai":     "https://api.openai.com",
    "groq":       "https://api.groq.com/openai",
    "together":   "https://api.together.xyz",
    "deepseek":   "https://api.deepseek.com",
    "mistral":    "https://api.mistral.ai",
    "yandex":     "https://ai.api.cloud.yandex.net",
    "openrouter": "https://openrouter.ai/api",
    # Alibaba Cloud DashScope (Qwen3.5-Flash 2.5₽/1M, Qwen3-Max 31₽/1M)
    "alibaba":    "https://dashscope.aliyuncs.com/compatible-mode",
    "dashscope":  "https://dashscope.aliyuncs.com/compatible-mode",
    # GitHub Models (бесплатно, 150 req/day, для тестирования)
    "github":     "https://models.inference.ai.azure.com",
}

# Маппинг провайдер → переменная среды для API key
CLOUD_API_KEY_ENV = {
    "xai":        "XAI_API_KEY",
    "grok":       "XAI_API_KEY",
    "openai":     "OPENAI_API_KEY",
    "groq":       "GROQ_API_KEY",
    "together":   "TOGETHER_API_KEY",
    "deepseek":   "DEEPSEEK_API_KEY",
    "mistral":    "MISTRAL_API_KEY",
    "yandex":     "YANDEX_AI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "alibaba":    "DASHSCOPE_API_KEY",
    "dashscope":  "DASHSCOPE_API_KEY",
    "github":     "GITHUB_TOKEN",
}

# Провайдеры с нестандартной авторизацией (Api-Key вместо Bearer)
_AUTH_SCHEME = {
    "yandex": "Api-Key",
}

# HTTP статусы, при которых стоит повторить запрос
_RETRY_STATUS_CODES = {429, 502, 503}

# Максимум повторов при rate-limit / server error
_MAX_RETRIES = 2  # + 1 initial = 3 total attempts

# Базовые задержки для retry (секунды): attempt 1, attempt 2
_RETRY_DELAYS = [3, 8]

# Задержки для free-моделей при 429 (longer, rate limits need time to clear)
_FREE_RETRY_DELAYS = [30, 60]

# Free-модели (:free суффикс) — 1 retry с длинной паузой (30с)
_FREE_MODEL_SUFFIX = ":free"


class RateLimitError(requests.exceptions.HTTPError):
    """Raised when all retries for 429/502/503 are exhausted.

    Carries retry_after (seconds) so callers can backoff intelligently.
    """
    def __init__(self, message: str, response=None, retry_after: float = 0):
        super().__init__(message, response=response)
        self.retry_after = retry_after


class OpenAICompatProvider(LLMProvider):
    """Провайдер для OpenAI-совместимых API (xAI Grok, OpenAI, Groq, и т.д.).

    Принимает запросы в формате Ollama, преобразует в OpenAI format,
    возвращает ответ в формате Ollama (для совместимости с extract_*).
    """

    provider_type = "openai_compat"

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        self.cloud_name = config.get("cloud_name", "").lower()  # xai, openai, groq, yandex…

        # Base URL: явный > из cloud_name > из base_url конфига
        raw_url = (
            config.get("cloud_base_url")
            or CLOUD_PROVIDERS.get(self.cloud_name, "")
            or config.get("base_url", "")
        ).rstrip("/")
        # Strip trailing /v1 — code always appends /v1/chat/completions
        if raw_url.endswith("/v1"):
            raw_url = raw_url[:-3]
        self.base_url = raw_url

        # API key: явный > из env переменной
        self.api_key = config.get("api_key", "") or self._env_api_key()

        # Yandex folder_id (для моделей gpt://folder_id/model_name/latest)
        self.folder_id = config.get("folder_id", "")

        # Схема авторизации: "Bearer" (стандарт) или "Api-Key" (Yandex)
        self.auth_scheme = _AUTH_SCHEME.get(self.cloud_name, "Bearer")

        # Заголовки
        self.headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            self.headers["Authorization"] = f"{self.auth_scheme} {self.api_key}"

        # OpenRouter: рекомендуемые доп. заголовки для идентификации приложения
        if self.cloud_name == "openrouter":
            self.headers["HTTP-Referer"] = "https://github.com/koan-ai"
            self.headers["X-OpenRouter-Title"] = "Koan AI"

        # Таймаут (cloud может быть медленнее — OpenRouter иногда думает >120с)
        self.timeout = config.get("timeout", 180)

        # Для Yandex: автоматически строим полное имя модели
        if self.cloud_name == "yandex" and self.model and not self.model.startswith("gpt://"):
            if self.folder_id:
                self.model = f"gpt://{self.folder_id}/{self.model}/latest"
            # Если folder_id нет — попробуем извлечь из ответа /v1/models позже

    def _env_api_key(self) -> str:
        """Попытка получить API key из переменной окружения."""
        env_var = CLOUD_API_KEY_ENV.get(self.cloud_name, "")
        if env_var:
            return os.environ.get(env_var, "")
        return ""

    def _sleep_for_retry(self, delay: float) -> None:
        """Isolate retry backoff sleeps so tests can patch a single provider instance."""
        time.sleep(delay)

    # ── Retry с exponential backoff для 429/502/503 ──

    def _post_with_retry(self, url: str, *, json: dict, stream: bool = False,
                         timeout=None) -> requests.Response:
        """POST с автоматическим retry для retryable HTTP ошибок.

        Retryable: 429 (rate limit), 502 (bad gateway), 503 (unavailable).
        Уважает заголовок Retry-After от сервера.
        При исчерпании попыток бросает RateLimitError (для 429)
        или обычный HTTPError (для 502/503).

        Для free-моделей (:free суффикс) 429 — 1 retry с длинной паузой (30с),
        т.к. rate-limit upstream обычно снимается за 30-60 секунд.

        Pool mode (pool_mode=True): 429 бросает RateLimitError НЕМЕДЛЕННО
        без retry — rotation будет на уровне executor.
        """
        _timeout = timeout or (15, self.timeout)
        last_exc: Optional[Exception] = None
        last_status = 0
        is_free = self.model.endswith(_FREE_MODEL_SUFFIX)
        _pool_mode = getattr(self, 'pool_mode', False)

        # Pool mode: no 429 retries at all — fail fast, let executor rotate
        # Free-модели: 1 retry с длинной паузой для 429, обычные для 502/503
        if _pool_mode:
            max_retries_429 = 0
        else:
            max_retries_429 = 1 if is_free else _MAX_RETRIES

        for attempt in range(_MAX_RETRIES + 1):  # 0, 1, 2 = 3 attempts
            try:
                resp = requests.post(
                    url, json=json, headers=self.headers,
                    stream=stream, timeout=_timeout,
                )
                resp.raise_for_status()
                return resp
            except requests.exceptions.HTTPError as e:
                last_exc = e
                last_status = e.response.status_code if e.response is not None else 0

                if last_status not in _RETRY_STATUS_CODES:
                    raise  # Не retryable — пробрасываем сразу

                # Для 429: free-модели — сразу bail
                _max = max_retries_429 if last_status == 429 else _MAX_RETRIES
                if attempt >= _max:
                    break  # Выходим в raise ниже

                # Определяем задержку: Retry-After header > default
                retry_after = 0.0
                if e.response is not None:
                    ra = e.response.headers.get("Retry-After", "")
                    if ra:
                        try:
                            retry_after = float(ra)
                        except ValueError:
                            pass
                delay = max(retry_after, _RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)])

                # Free-модели: используем длинные задержки
                if is_free and last_status == 429:
                    delay = max(retry_after, _FREE_RETRY_DELAYS[min(attempt, len(_FREE_RETRY_DELAYS) - 1)])

                log.warn("llm_provider",
                    f"HTTP {last_status} от {self.cloud_name or 'api'} — "
                    f"retry {attempt + 1}/{_max} через {delay:.0f}с "
                    f"(модель: {self.model})")
                self._sleep_for_retry(delay)

        # Все попытки исчерпаны
        if last_status == 429:
            _ra_resp = getattr(last_exc, 'response', None)
            _ra_val = 60.0
            if _ra_resp is not None:
                try:
                    _ra_val = max(float(_ra_resp.headers.get("Retry-After", "60")), 10.0)
                except (ValueError, TypeError):
                    _ra_val = 60.0
            if _pool_mode:
                msg = f"Rate limit: {self.model} (pool mode, no retry)"
            elif is_free:
                msg = f"Rate limit: {self.model} (free, 1 retry)"
            else:
                msg = f"Rate limit: {self.model} ({_MAX_RETRIES + 1} attempts exhausted)"
            raise RateLimitError(msg, response=_ra_resp, retry_after=_ra_val)
        # 502/503 — обычный HTTPError
        raise last_exc  # type: ignore[misc]

    def _translate_options(self, options: Optional[Dict]) -> Dict[str, Any]:
        """Преобразовать Ollama options в OpenAI параметры."""
        opts = options or self.options or {}
        result = {}
        for ollama_key, openai_key in _OLLAMA_TO_OPENAI_OPTS.items():
            if ollama_key in opts:
                val = opts[ollama_key]
                # repeat_penalty → frequency_penalty (Ollama 1.0=нет, OpenAI 0.0=нет)
                if ollama_key == "repeat_penalty":
                    val = max(0.0, min(2.0, val - 1.0))
                result[openai_key] = val
        # Защита: max_tokens не должен превышать разумный лимит для cloud API
        if "max_tokens" in result and result["max_tokens"] > 16384:
            result["max_tokens"] = 8192
        return result

    # ── generate (prompt → response) ──
    # OpenAI не имеет /api/generate, конвертируем в chat

    def generate(self, prompt, system=None, stream=True, options=None, images=None):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        # For vision: attach images to user message
        if images:
            content_parts = [{"type": "text", "text": prompt}]
            for img_b64 in images:
                # Ensure proper data URI format
                if not img_b64.startswith("data:"):
                    mime = _detect_image_mime(img_b64)
                    img_url = f"data:{mime};base64,{img_b64}"
                else:
                    img_url = img_b64
                content_parts.append({"type": "image_url", "image_url": {"url": img_url}})
            messages.append({"role": "user", "content": content_parts})
        else:
            messages.append({"role": "user", "content": prompt})
        return self.chat(messages, tools=None, stream=stream, options=options)

    def generate_sync(self, prompt, system=None, options=None, images=None):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        if images:
            content_parts = [{"type": "text", "text": prompt}]
            for img_b64 in images:
                if not img_b64.startswith("data:"):
                    mime = _detect_image_mime(img_b64)
                    img_url = f"data:{mime};base64,{img_b64}"
                else:
                    img_url = img_b64
                content_parts.append({"type": "image_url", "image_url": {"url": img_url}})
            messages.append({"role": "user", "content": content_parts})
        else:
            messages.append({"role": "user", "content": prompt})
        return self.chat_sync(messages, tools=None, options=options)

    # ── chat ──

    @classmethod
    def _convert_messages(cls, messages: list) -> list:
        """Ollama-style messages → OpenAI-compatible messages.

        Ollama agent code uses:
          assistant: {"tool_calls": [{"function": {"name": ..., "arguments": dict}}]}
          tool:      {"role": "tool", "tool_name": "xxx", "content": "..."}

        OpenAI API requires:
          assistant: {"tool_calls": [{"id": "call-N", "type": "function",
                      "function": {"name": ..., "arguments": str}}]}
          tool:      {"role": "tool", "tool_call_id": "call-N", "content": "..."}
        """
        converted = []
        # Map: tool_name → last tool_call_id assigned to it
        _tc_id_counter = 0
        _name_to_id: Dict[str, str] = {}  # tool_name → last call id

        for msg in messages:
            role = msg.get("role", "")
            out = dict(msg)

            if role == "assistant" and "tool_calls" in out:
                # Ensure each tool_call has id + type + arguments as string
                fixed_tcs = []
                for tc in out["tool_calls"]:
                    fn = tc.get("function", {})
                    tc_id = tc.get("id", "")
                    if not tc_id:
                        _tc_id_counter += 1
                        tc_id = f"call-{_tc_id_counter}"
                    name = cls._sanitize_tool_name(fn.get("name", ""))
                    args = fn.get("arguments", {})
                    if isinstance(args, dict):
                        args = json.dumps(args, ensure_ascii=False)
                    _name_to_id[name] = tc_id
                    fixed_tcs.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": args,
                        },
                    })
                out["tool_calls"] = fixed_tcs
                # OpenAI: assistant with tool_calls should have content=null or empty
                if not out.get("content"):
                    out["content"] = None

            elif role == "tool":
                # Ollama uses "tool_name", OpenAI uses "tool_call_id"
                tool_name = out.pop("tool_name", "")
                san_name = cls._sanitize_tool_name(tool_name)
                if "tool_call_id" not in out:
                    out["tool_call_id"] = _name_to_id.get(san_name, f"call-{san_name}")

            converted.append(out)
        return converted

    def chat(self, messages, tools=None, stream=True, options=None):
        """OpenAI chat completions со стримингом.

        Возвращает fake Response-like объект, iter_lines() которого
        выдаёт JSON-строки в формате Ollama для совместимости.
        """
        payload = {
            "model": self.model,
            "messages": self._convert_messages(messages),
            "stream": stream,
        }
        payload.update(self._translate_options(options))

        if tools:
            # Ollama tools → OpenAI tools format
            payload["tools"] = self._convert_tools(tools)

        resp = self._post_with_retry(
            f"{self.base_url}/v1/chat/completions",
            json=payload,
            stream=stream,
            timeout=(15, self.timeout),
        )

        if stream:
            # Оборачиваем в адаптер, который конвертирует SSE → Ollama JSON lines
            return _OpenAIStreamAdapter(resp)
        else:
            data = resp.json()
            return self._normalize_chat_response(data)

    def chat_sync(self, messages, tools=None, options=None):
        payload = {
            "model": self.model,
            "messages": self._convert_messages(messages),
            "stream": False,
        }
        payload.update(self._translate_options(options))

        if tools:
            payload["tools"] = self._convert_tools(tools)

        resp = self._post_with_retry(
            f"{self.base_url}/v1/chat/completions",
            json=payload,
            timeout=self.timeout,
        )
        return self._normalize_chat_response(resp.json())

    # ── Санитизация имён инструментов ──
    # OpenAI API требует ^[a-zA-Z0-9_-]{1,64}$ — двоеточие запрещено.
    # Внутри Koan плагины именуются plugin:name — конвертируем на границе.

    @staticmethod
    def _sanitize_tool_name(name: str) -> str:
        """plugin:web_search → plugin__web_search"""
        return name.replace(":", "__")

    @staticmethod
    def _restore_tool_name(name: str) -> str:
        """plugin__web_search → plugin:web_search"""
        return name.replace("plugin__", "plugin:")

    def _convert_tools(self, ollama_tools: List[Dict]) -> List[Dict]:
        """Ollama tool format → OpenAI tool format с санитизацией имён."""
        converted = []
        for tool in ollama_tools:
            t = dict(tool)
            fn = t.get("function")
            if fn and "name" in fn:
                fn = dict(fn)
                fn["name"] = self._sanitize_tool_name(fn["name"])
                t["function"] = fn
            converted.append(t)
        return converted

    def _normalize_chat_response(self, data: Dict) -> Dict:
        """Преобразовать OpenAI chat response в формат Ollama."""
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message", {})

        # OpenAI reasoning models могут иметь reasoning_content
        thinking = msg.get("reasoning_content", "") or ""
        content = msg.get("content", "") or ""

        # Tool calls: OpenAI → Ollama format
        tool_calls = []
        for tc in (msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            args_raw = fn.get("arguments", "{}")
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            except json.JSONDecodeError:
                args = {}
            tool_calls.append({
                "function": {
                    "name": self._restore_tool_name(fn.get("name", "")),
                    "arguments": args,
                }
            })

        ollama_msg = {
            "role": "assistant",
            "content": content,
            "thinking": thinking,
        }
        if tool_calls:
            ollama_msg["tool_calls"] = tool_calls

        result = {
            "message": ollama_msg,
            "done": True,
        }

        # Для generate-совместимости: добавляем response/thinking на верхнем уровне
        result["response"] = content
        result["thinking"] = thinking

        # Сохраняем usage если есть
        if "usage" in data:
            result["usage"] = data["usage"]

        return result

    def is_alive(self) -> bool:
        """Проверить доступность cloud API."""
        if not self.api_key:
            return False
        try:
            r = requests.get(
                f"{self.base_url}/v1/models",
                headers=self.headers,
                timeout=10,
            )
            return r.status_code == 200
        except Exception:
            return False

    def describe(self):
        return {
            "provider": self.provider_type,
            "cloud_name": self.cloud_name,
            "model": self.model,
            "base_url": self.base_url,
            "has_api_key": bool(self.api_key),
            "local": False,
        }


# ═══════════════════════════════════════════
#  Stream adapter: OpenAI SSE → Ollama JSON lines
# ═══════════════════════════════════════════

class _OpenAIStreamAdapter:
    """Обёртка над OpenAI SSE-стримом, выдающая Ollama-совместимые JSON-строки.

    OpenAI streaming format:
      data: {"choices": [{"delta": {"content": "Hello"}}]}
      data: [DONE]

    Ollama streaming format:
      {"response": "Hello", "thinking": "", "done": false}
      {"response": "", "thinking": "", "done": true}

    Для /api/chat формат:
      {"message": {"content": "Hello", "thinking": "", "tool_calls": []}, "done": false}
    """

    def __init__(self, response: requests.Response):
        self._response = response
        self._closed = False
        self.usage = None  # Captured from final SSE chunk

    def iter_lines(self):
        """Итерировать SSE-поток и конвертировать в Ollama JSON lines."""
        tool_calls_buffer: Dict[int, Dict] = {}  # index → partial tool call

        for raw_line in self._response.iter_lines():
            if self._closed:
                break
            if not raw_line:
                continue

            line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line

            # SSE format: "data: {...}" или "data: [DONE]"
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                # Финальный чанк
                # Собираем tool_calls из буфера
                final_tc = []
                for idx in sorted(tool_calls_buffer.keys()):
                    tc = tool_calls_buffer[idx]
                    fn = tc.get("function", {})
                    args_str = fn.get("arguments", "")
                    try:
                        args = json.loads(args_str) if args_str else {}
                    except json.JSONDecodeError:
                        args = {}
                    # Восстанавливаем оригинальные имена (plugin__ → plugin:)
                    raw_name = fn.get("name", "")
                    restored_name = raw_name.replace("plugin__", "plugin:")
                    final_tc.append({
                        "id": tc.get("id", f"call-{idx}"),
                        "function": {
                            "name": restored_name,
                            "arguments": args,
                        }
                    })

                done_chunk = {
                    "response": "",
                    "thinking": "",
                    "done": True,
                    "message": {
                        "content": "",
                        "thinking": "",
                        "role": "assistant",
                    },
                }
                if final_tc:
                    done_chunk["message"]["tool_calls"] = final_tc
                    done_chunk["tool_calls"] = final_tc
                yield json.dumps(done_chunk).encode("utf-8")
                break

            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue

            # Capture usage from stream chunk (OpenRouter sends it in final chunk)
            if "usage" in data:
                self.usage = data["usage"]

            choice = (data.get("choices") or [{}])[0]
            delta = choice.get("delta", {})

            content = delta.get("content", "") or ""
            thinking = delta.get("reasoning_content", "") or ""

            # Накопление streaming tool_calls
            for tc in (delta.get("tool_calls") or []):
                idx = tc.get("index", 0)
                fn = tc.get("function", {})
                if idx not in tool_calls_buffer:
                    tool_calls_buffer[idx] = {
                        "id": tc.get("id", f"call-{idx}"),
                        "function": {"name": "", "arguments": ""},
                    }
                elif tc.get("id"):
                    tool_calls_buffer[idx]["id"] = tc["id"]
                buf = tool_calls_buffer[idx]["function"]
                if fn.get("name"):
                    buf["name"] += fn["name"]
                if fn.get("arguments"):
                    buf["arguments"] += fn["arguments"]

            # Ollama-совместимый чанк
            ollama_chunk = {
                "response": content,
                "thinking": thinking,
                "done": False,
                "message": {
                    "content": content,
                    "thinking": thinking,
                    "role": "assistant",
                },
            }
            yield json.dumps(ollama_chunk).encode("utf-8")

    def close(self):
        """Закрыть стрим."""
        self._closed = True
        try:
            self._response.close()
        except Exception:
            pass

    @property
    def status_code(self):
        return self._response.status_code

    def raise_for_status(self):
        self._response.raise_for_status()


# ═══════════════════════════════════════════
#  Pool Provider (логический пул моделей)
# ═══════════════════════════════════════════

class PoolProvider(LLMProvider):
    """Пул моделей — резолв в конкретный провайдер на каждый вызов.

    Пул независим от провайдера: может содержать Ollama-модели, OpenAI-compat
    cloud-модели (OpenRouter, Groq, xAI …) или их комбинацию. Решение какую
    именно модель использовать принимает `resolver(pool_name) → (profile_key,
    timeout)` (обычно round-robin балансировщик). Конкретный LLM-провайдер для
    выбранного профиля создаёт `factory(profile_key) → (provider, model_name,
    compat, options)` — с кэшированием на стороне фабрики.

    PoolProvider не обращается к API напрямую: всё делегирует вложенному
    провайдеру. Привязка к resolver/factory делается через `bind()` после того
    как балансировщик создан (см. `KoanConsciousness._bind_pool_runtime`).
    До привязки любой вызов бросает `RuntimeError` с понятным сообщением.
    """

    provider_type = "pool"

    def __init__(self, config: Dict[str, Any]):
        super().__init__(config)
        raw = config.get("model", "") or ""
        if not isinstance(raw, str):
            raw = str(raw)
        self.pool_name = raw[5:] if raw.startswith("pool:") else raw
        # Для диагностики (describe, логи)
        self._pool_label = f"pool:{self.pool_name}"
        # Заполняется bind(); до этого любой вызов → RuntimeError.
        self._resolver = None   # type: ignore[assignment]
        self._factory = None    # type: ignore[assignment]
        # Поддержка pool_mode-флага у вложенного провайдера
        # (executor проверяет getattr(provider, 'pool_mode', False))
        self.pool_mode = True
        # base_url PoolProvider не имеет своего
        self.base_url = ""

    def bind(self, resolver, factory) -> None:
        """Подключить resolver и фабрику провайдеров.

        Args:
            resolver: callable(pool_name) -> (profile_key, timeout) | None
            factory:  callable(profile_key) -> (provider, model, compat, options) | None
        """
        self._resolver = resolver
        self._factory = factory

    def is_bound(self) -> bool:
        return self._resolver is not None and self._factory is not None

    def _pick(self) -> LLMProvider:
        """Выбрать конкретный провайдер на текущий вызов."""
        if not self.is_bound():
            raise RuntimeError(
                f"PoolProvider '{self._pool_label}' is not wired: "
                "bind(resolver, factory) must be called before use"
            )
        resolved = self._resolver(self.pool_name)  # type: ignore[misc]
        if not resolved:
            raise RuntimeError(
                f"Pool '{self._pool_label}' is empty, unknown or all models "
                "are rate-limited"
            )
        profile_key, _timeout = resolved
        entry = self._factory(profile_key)  # type: ignore[misc]
        if not entry:
            raise RuntimeError(
                f"Pool '{self._pool_label}' profile '{profile_key}' cannot be "
                "instantiated (missing in model_profiles?)"
            )
        provider, model_name, _compat, _opts = entry
        # Pool mode: вложенный провайдер должен fail-fast при 429 —
        # rotation делает executor/caller.
        try:
            provider.pool_mode = True  # type: ignore[attr-defined]
        except Exception:
            pass
        # Отражаем текущую модель наверх для телеметрии.
        self.model = model_name
        return provider

    # ── делегирование ──

    def generate(self, prompt, system=None, stream=True, options=None, images=None):
        return self._pick().generate(
            prompt, system=system, stream=stream, options=options, images=images)

    def generate_sync(self, prompt, system=None, options=None, images=None):
        return self._pick().generate_sync(
            prompt, system=system, options=options, images=images)

    def chat(self, messages, tools=None, stream=True, options=None):
        return self._pick().chat(
            messages, tools=tools, stream=stream, options=options)

    def chat_sync(self, messages, tools=None, options=None):
        return self._pick().chat_sync(
            messages, tools=tools, options=options)

    def is_alive(self) -> bool:
        if not self.is_bound():
            return False
        try:
            return self._pick().is_alive()
        except Exception:
            return False

    def describe(self):
        return {
            "provider": self.provider_type,
            "pool_name": self.pool_name,
            "model": self._pool_label,
            "bound": self.is_bound(),
            "local": False,
        }


# ═══════════════════════════════════════════
#  Фабрика провайдеров
# ═══════════════════════════════════════════

def create_provider(config: Dict[str, Any]) -> LLMProvider:
    """Создать LLM-провайдер по конфигу.

    config может содержать:
      provider: "ollama" | "openai_compat" | "xai" | "openai" | "groq" | ...
      model: str
      host, port: (для Ollama)
      cloud_name, cloud_base_url, api_key: (для cloud)
      options: dict

    Если provider не указан — определяем по наличию api_key или host.
    """
    provider_type = (config.get("provider") or "").lower().strip()

    # Pool: model="pool:<name>" или provider="pool"
    model_str = str(config.get("model", "") or "")
    if provider_type == "pool" or model_str.startswith("pool:"):
        return PoolProvider(config)

    # Auto-detect: если есть api_key или cloud_name → cloud, иначе Ollama
    if not provider_type:
        if config.get("api_key") or config.get("cloud_name") or config.get("cloud_base_url"):
            provider_type = "openai_compat"
        else:
            provider_type = "ollama"

    # Для именованных cloud-провайдеров (xai, openai, groq) → openai_compat
    if provider_type in CLOUD_PROVIDERS:
        cloud_config = dict(config)
        cloud_config["cloud_name"] = provider_type
        if not cloud_config.get("cloud_base_url"):
            cloud_config["cloud_base_url"] = CLOUD_PROVIDERS[provider_type]
        return OpenAICompatProvider(cloud_config)

    if provider_type == "openai_compat":
        return OpenAICompatProvider(config)

    # Default: Ollama
    return OllamaProvider(config)


def check_cloud_access(cloud_name: str, api_key: str = "") -> Dict[str, Any]:
    """Проверить доступность cloud-провайдера.

    Returns:
        {
            "reachable": bool,       # эндпоинт отвечает
            "authenticated": bool,   # ключ валиден
            "models": [...],         # доступные модели (если authenticated)
            "error": str,            # текст ошибки (если есть)
        }
    """
    cloud_name = cloud_name.lower().strip()
    base_url = CLOUD_PROVIDERS.get(cloud_name, "")
    if not base_url:
        return {"reachable": False, "authenticated": False, "error": f"Неизвестный провайдер: {cloud_name}"}

    # Попробовать ключ из параметра, потом из env
    if not api_key:
        env_var = CLOUD_API_KEY_ENV.get(cloud_name, "")
        if env_var:
            api_key = os.environ.get(env_var, "")

    headers = {"Content-Type": "application/json"}
    if api_key:
        auth_scheme = _AUTH_SCHEME.get(cloud_name, "Bearer")
        headers["Authorization"] = f"{auth_scheme} {api_key}"

    result = {
        "reachable": False,
        "authenticated": False,
        "models": [],
        "error": "",
        "cloud_name": cloud_name,
        "base_url": base_url,
        "env_var": CLOUD_API_KEY_ENV.get(cloud_name, ""),
    }

    try:
        r = requests.get(f"{base_url}/v1/models", headers=headers, timeout=10)
        result["reachable"] = True

        if r.status_code == 200:
            result["authenticated"] = True
            data = r.json()
            models = data.get("data", [])
            result["models"] = [m.get("id", "") for m in models if m.get("id")]
            # Include pricing/context details for GUI model picker
            details = []
            for m in models:
                mid = m.get("id", "")
                if not mid:
                    continue
                entry = {"id": mid, "context_length": m.get("context_length", 0)}
                pricing = m.get("pricing")
                if pricing:
                    entry["pricing"] = {
                        "prompt": float(pricing.get("prompt", 0) or 0),
                        "completion": float(pricing.get("completion", 0) or 0),
                    }
                details.append(entry)
            result["model_details"] = details
        elif r.status_code in (401, 403):
            result["error"] = "API ключ отсутствует или невалиден"
        else:
            result["error"] = f"HTTP {r.status_code}: {r.text[:200]}"
    except requests.exceptions.ConnectionError:
        result["error"] = f"Не удалось подключиться к {base_url}"
    except requests.exceptions.Timeout:
        result["error"] = f"Таймаут подключения к {base_url}"
    except Exception as e:
        result["error"] = str(e)

    return result
