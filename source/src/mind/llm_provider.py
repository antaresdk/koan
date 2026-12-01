"""
Koan LLM Provider — абстракция для облачных и локальных LLM.

Провайдеры:
  OllamaProvider       — локальный Ollama (/api/generate + /api/chat)
  OpenAICompatProvider — OpenAI-совместимые API (xAI Grok, OpenAI, Groq, DeepSeek, …)

Каждый провайдер возвращает данные в ЕДИНОМ формате,
совместимом с extract_generate_parts / extract_chat_parts из model_compat.py:
  generate chunk: {"response": str, "thinking": str, "done": bool}
  chat chunk:     {"message": {"content": str, "thinking": str, "tool_calls": [...]}, "done": bool}

Это позволяет всему остальному коду не знать о формате конкретного API.
"""

from __future__ import annotations

import ipaddress
import json
import os
import time
import requests
import base64 as _b64_mod
from abc import ABC, abstractmethod
from contextvars import ContextVar
from contextlib import contextmanager, suppress
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
from collections import Counter, deque
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

from logger import log
from model_usage_owner import before_model_send


def ollama_origin(host: str, port: int | str) -> str:
    """Build the Ollama HTTP origin with a canonical IPv6 loopback literal."""
    if ":" in host and not host.startswith("["):
        with suppress(ipaddress.AddressValueError):
            if ipaddress.IPv6Address(host).compressed == "::1":
                host = "::1"
        host = f"[{host}]"
    return f"http://{host}:{port}"


class DetachedAdmissionDenied(RuntimeError):
    """A retained owner refused another physical attempt; never retry this."""


class DetachedSendLease(ABC):
    @abstractmethod
    def retain_transport(self, transport) -> None:
        """Keep the exact session before sending, including uncertain failures."""

    @abstractmethod
    def retain_response(self, response) -> None:
        """Keep the original response even if its caller abandons the wrapper."""

    @abstractmethod
    def finish(self) -> None:
        """Record proven response/transport completion; retain on uncertainty."""


class DetachedCallCustody(ABC):
    @abstractmethod
    def reserve_attempt(self) -> DetachedSendLease:
        """Validate the retained root/graph/generation, then release all locks."""

    @abstractmethod
    def finish(self) -> None:
        """Record call completion, not worker exit or permission to tear down."""


class DetachedAttemptAdmission(ABC):
    """Private P2 integration interface, supplied by an existing trusted owner.

    This interface grants nothing. Its owner must retain construction, backoff,
    response and actual worker custody, validate every reservation, and deny
    publication after stop. No resource lock may span I/O or retry sleeps.
    """

    @abstractmethod
    def open_call(self) -> DetachedCallCustody:
        """Retain the logical operation before constructing its request."""


_detached_call = ContextVar("detached_provider_call", default=None)
_detached_send_observer = ContextVar("detached_provider_send_observer", default=None)


@contextmanager
def observe_detached_send(callback):
    """Notify a scoped caller immediately before the detached transport sends."""
    token = _detached_send_observer.set(callback)
    try:
        yield
    finally:
        _detached_send_observer.reset(token)


class _RetainedResponse:
    """Keep original owners if drain/close raises or consumption is abandoned."""

    def __init__(self, response, owner, session=None):
        self._response, self._owner, self._session = response, owner, session
        self._finished = False

    def __getattr__(self, name):
        return getattr(self._response, name)

    def _finish(self):
        if not self._finished:
            if self._session is not None:
                self._session.close()
            self._owner.finish()
            self._finished = True

    def close(self):
        self._response.close()
        self._finish()

    def json(self, *args, **kwargs):
        value = self._response.json(*args, **kwargs)
        self.close()
        return value

    def iter_lines(self, *args, **kwargs):
        # Only normal exhaustion proves drain. Generator abandonment/failure
        # retains owners until an explicit successful close/reconciliation.
        yield from self._response.iter_lines(*args, **kwargs)
        self.close()

    def raise_for_status(self):
        try:
            self._response.raise_for_status()
        except BaseException:
            self.close()
            raise


def _retained_provider_call(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        admission = getattr(self, "_attempt_admission", None)
        if admission is None:
            return method(self, *args, **kwargs)
        active = _detached_call.get()
        if active is not None and active[0] is self:
            return method(self, *args, **kwargs)
        custody = admission.open_call()
        if not isinstance(custody, DetachedCallCustody):
            raise DetachedAdmissionDenied("invalid retained call custody")
        token = _detached_call.set((self, custody))
        try:
            result = method(self, *args, **kwargs)
        except BaseException:
            # The owner retains any unresolved send; finish is not release.
            custody.finish()
            raise
        finally:
            _detached_call.reset(token)
        if hasattr(result, "iter_lines"):
            return _RetainedResponse(result, custody)
        custody.finish()
        return result
    return call


def _provider_post(provider, url, **kwargs):
    admission = getattr(provider, "_attempt_admission", None)
    if admission is None:
        before_model_send(getattr(provider, '_budget_provider', provider.provider_type))
        if _GRAPH_SINGLE_ATTEMPT.get() and (
                provider.provider_type == "ollama" or getattr(provider, "cloud_name", None) == "local"):
            with requests.Session() as session:
                session.trust_env = False
                kwargs["allow_redirects"] = False
                return session.post(url, **kwargs)
        return requests.post(url, **kwargs)
    active = _detached_call.get()
    if active is None or active[0] is not provider:
        raise DetachedAdmissionDenied("retained logical call required")
    # Verify the concrete envelope against issuance, before reserving a send.
    fixed = urlsplit(provider._detached_endpoint)
    destination = urlsplit(url)
    payload = kwargs.get("json")
    if ((destination.scheme, destination.netloc) != (fixed.scheme, fixed.netloc)
            or destination.username is not None or destination.password is not None
            or destination.query or destination.fragment
            or type(payload) is not dict or type(payload.get("model")) is not str
            or payload["model"] != provider._detached_model):
        raise DetachedAdmissionDenied("detached endpoint/model identity changed")
    lease = active[1].reserve_attempt()
    if not isinstance(lease, DetachedSendLease):
        raise DetachedAdmissionDenied("invalid retained send lease")
    # Bound mode excludes ambient netrc/proxy credentials and redirect sends.
    # No state/resource lock is held by this module over the transport.
    try:
        session = requests.Session()
    except BaseException:
        lease.finish()  # No transport was constructed or sent.
        raise
    session.trust_env = False
    lease.retain_transport(session)
    session.mount("http://", requests.adapters.HTTPAdapter(max_retries=0))
    session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    kwargs["allow_redirects"] = False
    # Exceptions leave the exact transport retained, for owner reconciliation.
    observe = _detached_send_observer.get()
    if observe is not None:
        observe()
    response = session.post(url, **kwargs)
    lease.retain_response(response)
    retained = _RetainedResponse(response, lease, session)
    if 300 <= response.status_code < 400:
        retained.close()
        raise DetachedAdmissionDenied("detached provider redirect refused")
    return retained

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

    def chat_local_image(self, *, recipient, messages, tools=None, stream=True):
        """Send one pinned image attempt without proxy, redirects or fallback."""
        if getattr(self, "_attempt_admission", None) is not None:
            raise DetachedAdmissionDenied("detached image route unsupported")
        from body_image_delivery import _local_url
        base_url, model, options_json, keepalive = recipient
        if not _local_url(base_url):
            raise ValueError("local image recipient required")
        payload = {"model": model, "messages": messages, "stream": stream,
                   "options": json.loads(options_json)}
        if tools:
            payload["tools"] = tools
        if keepalive:
            payload["keep_alive"] = keepalive
        # Read only the immutable admitted snapshot, never mutable self fields.
        with requests.Session() as session:
            session.trust_env = False
            before_model_send(self.provider_type)
            response = session.post(base_url + "/api/chat", json=payload,
                                    stream=stream, timeout=(10, 300),
                                    allow_redirects=False)
            if 300 <= response.status_code < 400:
                response.close()
                raise ValueError("image redirect refused")
            try:
                response.raise_for_status()
            except BaseException:
                response.close()
                raise
            return response

    def chat_local_screen_text(self, *, recipient, messages, tools=None, stream=True):
        """One pinned local screen-evidence transport; no ordinary chat fallback."""
        if getattr(self, "_attempt_admission", None) is not None:
            raise DetachedAdmissionDenied("detached image route unsupported")
        from body_image_delivery import _local_url, _recipient
        if (type(self) is not OllamaProvider or type(recipient) is not tuple
                or len(recipient) != 4 or not _local_url(recipient[0])
                or _recipient(self) is None):
            raise ValueError("local screen text recipient required")
        base_url, model, options_json, keepalive = recipient
        payload = dict(model=model, messages=messages, stream=stream, options=json.loads(options_json))
        if tools:
            payload['tools'] = tools
        if keepalive:
            payload['keep_alive'] = keepalive
        try:
            with requests.Session() as session:
                session.trust_env = False
                before_model_send(self.provider_type)
                response = session.post(base_url+'/api/chat', json=payload,
                    stream=stream, timeout=(10,300), allow_redirects=False)
                if 300 <= response.status_code < 400:
                    response.close()
                    raise ValueError("local screen text redirect refused")
                try:
                    response.raise_for_status()
                except BaseException:
                    response.close()
                    raise
                return response
        except Exception:
            raise ValueError("local screen text transport failed") from None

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
        self.base_url = ollama_origin(host, port)
        self.keepalive = config.get("keepalive", "24h")

    @_retained_provider_call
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

        resp = _provider_post(self,
            f"{self.base_url}/api/generate",
            json=payload,
            stream=stream,
            timeout=(10, 300),
        )
        resp.raise_for_status()
        return resp

    @_retained_provider_call
    def generate_sync(self, prompt, system=None, options=None, images=None, *, think=None, format=None):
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

        # Request-level Ollama controls; ordinary callers retain the server defaults.
        if think is not None:
            payload["think"] = think
        if format is not None:
            payload["format"] = format

        resp = _provider_post(self,
            f"{self.base_url}/api/generate",
            json=payload,
            timeout=300,
        )
        resp.raise_for_status()
        return resp.json()

    @_retained_provider_call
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

        resp = _provider_post(self,
            f"{self.base_url}/api/chat",
            json=payload,
            stream=stream,
            timeout=(10, 300),
        )
        resp.raise_for_status()
        return resp

    @_retained_provider_call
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

        resp = _provider_post(self,
            f"{self.base_url}/api/chat",
            json=payload,
            timeout=300,
        )
        resp.raise_for_status()
        return resp.json()

    def is_alive(self) -> bool:
        if getattr(self, "_attempt_admission", None) is not None:
            raise DetachedAdmissionDenied("detached health route unsupported")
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

# Префикс пути API. DeepSeek документирует /chat/completions и /models без /v1.
_API_PATH_PREFIX = {
    "deepseek": "",
}
_DEFAULT_API_PATH_PREFIX = "/v1"

# Провайдеры, которым ход мысли возвращается в истории: без reasoning_content
# в сообщениях ассистента DeepSeek отвечает 400 на запрос с tools.
_ECHO_REASONING = {"deepseek"}

# Поля options профиля, уходящие в запрос DeepSeek как есть
_REASONING_OPTIONS = ("thinking", "reasoning_effort")

# finish_reason, при котором модель не договорила не по своей воле
_BROKEN_FINISH_REASONS = {"insufficient_system_resource", "aborted"}

# Запись ключа облака в хранилище: класс koan.*, инструментам и модели недоступен
CLOUD_KEY_SERVICE_PREFIX = "koan.llm."

# Ключ эмбеддингов хранится там же: облака у него нет, только адрес
EMBED_KEY_CLOUD = "embed"

# HTTP статусы, при которых стоит повторить запрос
_RETRY_STATUS_CODES = {429, 502, 503}

# Максимум повторов при rate-limit / server error
_MAX_RETRIES = 2  # + 1 initial = 3 total attempts
_GRAPH_SINGLE_ATTEMPT = ContextVar("graph_single_attempt", default=False)


@contextmanager
def graph_single_attempt():
    """Graph calls own each physical attempt in their durable ledger."""
    token = _GRAPH_SINGLE_ATTEMPT.set(True)
    try:
        yield
    finally:
        _GRAPH_SINGLE_ATTEMPT.reset(token)

# Базовые задержки для retry (секунды): attempt 1, attempt 2
_RETRY_DELAYS = [3, 8]

# Задержки для free-моделей при 429 (longer, rate limits need time to clear)
_FREE_RETRY_DELAYS = [30, 60]

# Free-модели (:free суффикс) — 1 retry с длинной паузой (30с)
_FREE_MODEL_SUFFIX = ":free"


@dataclass(frozen=True, slots=True)
class _DetachedCloudPolicy:
    """One private value snapshot; bound calls never reread ordinary tables."""

    api_prefix: str
    option_pairs: tuple
    reasoning_options: tuple
    retry_status_codes: frozenset
    max_retries: int
    retry_delays: tuple
    free_retry_delays: tuple
    free_model_suffix: str
    broken_finish_reasons: frozenset
    broken_message: str
    key_required: bool

    @classmethod
    def snapshot(cls, provider):
        pairs = tuple(_OLLAMA_TO_OPENAI_OPTS.items())
        targets = {"temperature", "top_p", "frequency_penalty", "presence_penalty", "max_tokens"}
        if (any(type(source) is not str or type(target) is not str or target not in targets
                for source, target in pairs)
                or len({target for _, target in pairs}) != len(pairs)):
            raise ValueError("unsafe detached option translation")
        reasoning = tuple(_REASONING_OPTIONS)
        if any(type(key) is not str or key not in ("thinking", "reasoning_effort")
               for key in reasoning):
            raise ValueError("unsafe detached reasoning options")
        prefix = _API_PATH_PREFIX.get(provider.cloud_name.strip(), _DEFAULT_API_PATH_PREFIX)
        canonical_prefix = "" if provider.cloud_name.strip() == "deepseek" else "/v1"
        codes = frozenset(_RETRY_STATUS_CODES)
        delays, free_delays = tuple(_RETRY_DELAYS), tuple(_FREE_RETRY_DELAYS)
        reasons = frozenset(_BROKEN_FINISH_REASONS)
        if (type(prefix) is not str or prefix != canonical_prefix
                or type(_FREE_MODEL_SUFFIX) is not str
                or type(_STREAM_BROKEN_MESSAGE) is not str
                or type(_MAX_RETRIES) is not int or not 0 <= _MAX_RETRIES <= 10
                or any(type(code) is not int for code in codes)
                or any(type(reason) is not str for reason in reasons)
                or not delays or not free_delays
                or any(type(delay) not in (int, float) or not 0 <= delay <= 3600
                       for delay in delays + free_delays)):
            raise ValueError("unsafe detached provider policy")
        required = (provider.cloud_name in CLOUD_API_KEY_ENV
                    and provider.base_url == CLOUD_PROVIDERS.get(provider.cloud_name, ""))
        return cls(prefix, pairs, reasoning, codes, _MAX_RETRIES, delays, free_delays,
                   _FREE_MODEL_SUFFIX, reasons, _STREAM_BROKEN_MESSAGE, required)


class RateLimitError(requests.exceptions.HTTPError):
    """Raised when all retries for 429/502/503 are exhausted.

    Carries retry_after (seconds) so callers can backoff intelligently.
    """
    def __init__(self, message: str, response=None, retry_after: float = 0):
        super().__init__(message, response=response)
        self.retry_after = retry_after


class CloudRequestError(requests.exceptions.HTTPError):
    """Отказ облака, который чинит владелец: нет ключа, ключ не принят, нет средств.

    owner_message — готовая фраза для чата. Тело ответа в неё не входит:
    сервер может повторить в нём хвост ключа.
    """
    def __init__(self, owner_message: str, response=None):
        super().__init__(owner_message, response=response)
        self.owner_message = owner_message


class StreamBrokenError(requests.exceptions.ConnectionError):
    """Поток оборвался до конца ответа: принятое — не полный ответ модели."""
    def __init__(self, owner_message: str):
        super().__init__(owner_message)
        self.owner_message = owner_message


# Читатель хранилища: ставит ядро, когда CredentialStore готов
_cloud_key_reader: Optional[Callable[[str], str]] = None


def set_cloud_key_reader(reader: Optional[Callable[[str], str]]) -> None:
    """Подключить приватный путь чтения ключей (`CredentialStore.resolve_ref`)."""
    global _cloud_key_reader
    _cloud_key_reader = reader


def cloud_key_service(cloud_name: str) -> str:
    """Имя записи хранилища с ключом облака."""
    return f"{CLOUD_KEY_SERVICE_PREFIX}{(cloud_name or '').lower().strip()}"


def resolve_cloud_api_key(cloud_name: str, explicit: str = "") -> str:
    """Ключ облака: явный из профиля > хранилище > переменная окружения."""
    if explicit:
        return explicit
    name = (cloud_name or "").lower().strip()
    if not name:
        return ""
    if _cloud_key_reader is not None:
        try:
            stored = _cloud_key_reader(cloud_key_service(name))
        except Exception:
            stored = ""
        if stored:
            return stored
    env_var = CLOUD_API_KEY_ENV.get(name, "")
    return os.environ.get(env_var, "") if env_var else ""


def cloud_api_url(cloud_name: str, base_url: str, path: str) -> str:
    """Адрес метода API с учётом префикса провайдера."""
    prefix = _API_PATH_PREFIX.get((cloud_name or "").lower().strip(),
                                  _DEFAULT_API_PATH_PREFIX)
    return f"{base_url}{prefix}/{path}"


def key_cloud_of(profile: Dict[str, Any]) -> str:
    """Чей ключ в профиле: cloud_name, у именованного провайдера — его тип."""
    name = (profile.get("cloud_name") or "").lower().strip()
    provider = (profile.get("provider") or "").lower().strip()
    return name or (provider if provider in CLOUD_PROVIDERS else "")


def open_key_places(config: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any], str]]:
    """Где конфиг держит ключ открытым текстом: (облако, словарь, поле)."""
    profiles = config.get("model_profiles") or {}
    for holder in (config, *profiles.values()):
        if isinstance(holder, dict) and holder.get("api_key"):
            yield key_cloud_of(holder), holder, "api_key"
    if config.get("embed_api_key"):
        yield EMBED_KEY_CLOUD, config, "embed_api_key"


def move_open_keys_to_vault(
    config: Dict[str, Any],
    read_stored: Callable[[str], str],
    write_stored: Callable[[str, str], bool],
) -> Dict[str, List[str]]:
    """Перенести открытые ключи конфига в хранилище.

    Для облака берётся то, что уже лежит в хранилище, иначе самый частый ключ
    конфига. Из конфига уходит только значение, которое точно есть в хранилище:
    другой ключ того же облака и ключ без облака остаются на месте и работают
    как раньше. Повторный запуск ничего не меняет. В ответе только имена облаков.
    """
    places_by_cloud: Dict[str, list] = {}
    for cloud, holder, field in open_key_places(config):
        places_by_cloud.setdefault(cloud, []).append((holder, field))

    moved: List[str] = []
    kept: List[str] = []
    for cloud, places in places_by_cloud.items():
        if not cloud:
            kept.append("без имени облака")
            continue
        service = cloud_key_service(cloud)
        value = read_stored(service)
        if not value:
            value = Counter(holder[field] for holder, field in places).most_common(1)[0][0]
            if not write_stored(service, value):
                kept.append(cloud)
                continue
        for holder, field in places:
            if holder[field] == value:
                holder[field] = ""
        moved.append(cloud)
        if any(holder[field] for holder, field in places):
            kept.append(cloud)
    return {"moved": moved, "kept": kept}


def public_profiles(profiles: Dict[str, Any]) -> Dict[str, Any]:
    """Профили для браузера: признак ключа вместо значения."""
    public = {}
    for name, profile in profiles.items():
        entry = {field: value for field, value in profile.items() if field != "api_key"}
        entry["api_key_set"] = bool(
            resolve_cloud_api_key(key_cloud_of(profile), profile.get("api_key", "")))
        public[name] = entry
    return public


class OpenAICompatProvider(LLMProvider):
    """Провайдер для OpenAI-совместимых API (xAI Grok, OpenAI, Groq, и т.д.).

    Принимает запросы в формате Ollama, преобразует в OpenAI format,
    возвращает ответ в формате Ollama (для совместимости с extract_*).
    """

    provider_type = "openai_compat"

    def __init__(self, config: Dict[str, Any], *, _fixed_api_key=None):
        super().__init__(config)
        self._fixed_credential_mode = _fixed_api_key is not None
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
        if self.cloud_name == 'local':
            from graph_model_policy import _profile_kind
            profile = dict(config, provider=self.provider_type, cloud_base_url=raw_url)
            if _profile_kind(profile) == 'local_vision_api':
                self._budget_provider = 'local_vision_api'

        # API key: явный > хранилище > env переменная
        self._explicit_api_key = config.get("api_key", "")
        self.api_key = (_fixed_api_key if self._fixed_credential_mode else
                        resolve_cloud_api_key(self.cloud_name, self._explicit_api_key))

        # Yandex folder_id (для моделей gpt://folder_id/model_name/latest)
        self.folder_id = config.get("folder_id", "")

        # Схема авторизации: "Bearer" (стандарт) или "Api-Key" (Yandex)
        self.auth_scheme = _AUTH_SCHEME.get(self.cloud_name, "Bearer")

        # Вернуть ход мысли в истории (см. _ECHO_REASONING)
        self.echo_reasoning = self.cloud_name in _ECHO_REASONING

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

    def _sync_api_key(self) -> None:
        """Взять актуальный ключ: провайдер живёт дольше формы настроек.

        Основной провайдер создаётся раньше CredentialStore, а ключ можно
        заменить, пока провайдер лежит в кэше.
        """
        if self._fixed_credential_mode:
            return
        key = resolve_cloud_api_key(self.cloud_name, self._explicit_api_key)
        if key == self.api_key:
            return
        self.api_key = key
        if key:
            self.headers["Authorization"] = f"{self.auth_scheme} {key}"
        else:
            self.headers.pop("Authorization", None)

    def _api_url(self, path: str) -> str:
        policy = getattr(self, "_detached_policy", None)
        if policy is not None:
            return f"{self.base_url}{policy.api_prefix}/{path}"
        return cloud_api_url(self.cloud_name, self.base_url, path)

    def credentials_available(self) -> bool:
        """Check the current key without contacting the provider."""
        self._sync_api_key()
        policy = getattr(self, "_detached_policy", None)
        if policy is not None:
            return bool(self.api_key) or not policy.key_required
        return (bool(self.api_key) or self.cloud_name not in CLOUD_API_KEY_ENV or
                self.base_url != CLOUD_PROVIDERS.get(self.cloud_name, ""))

    def _require_api_key(self) -> None:
        """Без ключа на адрес известного облака не ходим: ответ заранее ясен."""
        if self.credentials_available():
            return
        if getattr(self, "_detached_policy", None) is not None:
            raise CloudRequestError("Нет фиксированного API-ключа провайдера.")
        raise CloudRequestError(
            f"Нет API-ключа {self.cloud_name}: добавьте его в Настройках → Провайдеры."
        )

    def _owner_error(self, status: int, response) -> Optional[CloudRequestError]:
        """Отказ, который не лечится повтором, — фразой для владельца."""
        if status in (401, 403):
            return CloudRequestError(
                f"{self.cloud_name or 'API'} не принял ключ (HTTP {status}): "
                "проверьте его в Настройках → Провайдеры.",
                response=response,
            )
        if status == 402:
            return CloudRequestError(
                f"На счёте {self.cloud_name or 'API'} закончились средства (HTTP 402).",
                response=response,
            )
        return None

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
        self._require_api_key()
        _timeout = timeout or (15, self.timeout)
        last_exc: Optional[Exception] = None
        last_status = 0
        policy = getattr(self, "_detached_policy", None)
        max_retries = policy.max_retries if policy is not None else _MAX_RETRIES
        if _GRAPH_SINGLE_ATTEMPT.get():
            max_retries = 0
        retry_codes = policy.retry_status_codes if policy is not None else _RETRY_STATUS_CODES
        retry_delays = policy.retry_delays if policy is not None else _RETRY_DELAYS
        free_delays = policy.free_retry_delays if policy is not None else _FREE_RETRY_DELAYS
        free_suffix = policy.free_model_suffix if policy is not None else _FREE_MODEL_SUFFIX
        is_free = self.model.endswith(free_suffix)
        _pool_mode = getattr(self, 'pool_mode', False)

        # Pool mode: no 429 retries at all — fail fast, let executor rotate
        # Free-модели: 1 retry с длинной паузой для 429, обычные для 502/503
        if _pool_mode:
            max_retries_429 = 0
        else:
            max_retries_429 = 1 if is_free else max_retries

        for attempt in range(max_retries + 1):  # 0, 1, 2 = 3 attempts
            try:
                graph_kwargs = {"allow_redirects": False} if _GRAPH_SINGLE_ATTEMPT.get() else {}
                resp = _provider_post(self,
                    url, json=json, headers=self.headers,
                    stream=stream, timeout=_timeout, **graph_kwargs,
                )
                if _GRAPH_SINGLE_ATTEMPT.get() and 300 <= resp.status_code < 400:
                    raise requests.exceptions.HTTPError("graph_redirect_refused", response=resp)
                resp.raise_for_status()
                return resp
            except requests.exceptions.HTTPError as e:
                last_exc = e
                last_status = e.response.status_code if e.response is not None else 0

                if last_status not in retry_codes:
                    owner_error = self._owner_error(last_status, e.response)
                    if owner_error is not None:
                        raise owner_error from e
                    raise  # Не retryable — пробрасываем сразу

                # Для 429: free-модели — сразу bail
                _max = max_retries_429 if last_status == 429 else max_retries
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
                delay = max(retry_after, retry_delays[min(attempt, len(retry_delays) - 1)])

                # Free-модели: используем длинные задержки
                if is_free and last_status == 429:
                    delay = max(retry_after, free_delays[min(attempt, len(free_delays) - 1)])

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
                msg = f"Rate limit: {self.model} ({max_retries + 1} attempts exhausted)"
            raise RateLimitError(msg, response=_ra_resp, retry_after=_ra_val)
        # 502/503 — обычный HTTPError
        raise last_exc  # type: ignore[misc]

    def _translate_options(self, options: Optional[Dict]) -> Dict[str, Any]:
        """Преобразовать Ollama options в OpenAI параметры."""
        opts = options or self.options or {}
        result = {}
        policy = getattr(self, "_detached_policy", None)
        pairs = policy.option_pairs if policy is not None else _OLLAMA_TO_OPENAI_OPTS.items()
        for ollama_key, openai_key in pairs:
            if ollama_key in opts:
                val = opts[ollama_key]
                # repeat_penalty → frequency_penalty (Ollama 1.0=нет, OpenAI 0.0=нет)
                if ollama_key == "repeat_penalty":
                    val = max(0.0, min(2.0, val - 1.0))
                result[openai_key] = val
        # Защита: max_tokens не должен превышать разумный лимит для cloud API
        if "max_tokens" in result and result["max_tokens"] > 16384:
            result["max_tokens"] = 8192
        if self.echo_reasoning:
            for key in (policy.reasoning_options if policy is not None else _REASONING_OPTIONS):
                if key in opts:
                    result[key] = opts[key]
        if "response_format" in opts:
            result["response_format"] = deepcopy(opts["response_format"])
        return result

    # ── generate (prompt → response) ──
    # OpenAI не имеет /api/generate, конвертируем в chat

    @_retained_provider_call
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

    @_retained_provider_call
    def generate_sync(self, prompt, system=None, options=None, images=None, *, format=None):
        if format is not None:
            options = dict(options or self.options or {})
            options["response_format"] = ({"type": "json_object"} if format == "json" else
                {"type": "json_schema", "json_schema": {"name": "graph_response", "strict": True, "schema": format}})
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
    def _convert_messages(cls, messages: list, *, echo_reasoning: bool = False) -> list:
        """Ollama-style messages → OpenAI-compatible messages.

        Ollama agent code uses:
          assistant: {"tool_calls": [{"function": {"name": ..., "arguments": dict}}]}
          tool:      {"role": "tool", "tool_name": "xxx", "content": "..."}

        OpenAI API requires:
          assistant: {"tool_calls": [{"id": "call-N", "type": "function",
                      "function": {"name": ..., "arguments": str}}]}
          tool:      {"role": "tool", "tool_call_id": "call-N", "content": "..."}

        Каждому tool_call нужен свой ответ: два вызова одного инструмента за шаг
        разбираются по очереди, а вызов, до которого шаг не дошёл, закрывается
        заглушкой — иначе строгое API отвечает 400.

        echo_reasoning: каждое сообщение ассистента несёт reasoning_content,
        пустой, если ход мысли не сохранился (см. _ECHO_REASONING).
        """
        converted = []
        _tc_id_counter = 0
        _open_calls: Dict[str, Deque[str]] = {}  # tool_name → ids без ответа

        def _close_open_calls():
            for ids in _open_calls.values():
                while ids:
                    converted.append({
                        "role": "tool",
                        "tool_call_id": ids.popleft(),
                        "content": "skipped: the step ended before this call ran",
                    })

        for msg in messages:
            role = msg.get("role", "")
            out = dict(msg)

            # Ollama represents user images as base64 strings beside content;
            # OpenAI-compatible chat uses image_url parts in the user content.
            if role == "user" and "images" in out:
                images = out.pop("images")
                if not isinstance(images, list):
                    raise ValueError("invalid image list")
                content = out.get("content", "")
                parts = list(content) if isinstance(content, list) else [
                    {"type": "text", "text": content}]
                for encoded in images:
                    if not isinstance(encoded, str) or len(encoded) > 6 * 1024 * 1024:
                        raise ValueError("invalid image")
                    try:
                        _b64_mod.b64decode(encoded, validate=True)
                    except Exception as exc:
                        raise ValueError("invalid image") from exc
                    mime = _detect_image_mime(encoded)
                    parts.append({"type": "image_url", "image_url": {
                        "url": f"data:{mime};base64,{encoded}"}})
                out["content"] = parts

            if role != "tool":
                _close_open_calls()

            if role == "assistant":
                if echo_reasoning:
                    out["reasoning_content"] = out.get("reasoning_content") or ""
                else:  # пул сменил поставщика посреди шага: чужое поле не отправляем
                    out.pop("reasoning_content", None)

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
                    _open_calls.setdefault(name, deque()).append(tc_id)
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
                waiting = _open_calls.get(san_name)
                if "tool_call_id" in out:
                    if waiting and out["tool_call_id"] in waiting:
                        waiting.remove(out["tool_call_id"])
                else:
                    out["tool_call_id"] = waiting.popleft() if waiting else f"call-{san_name}"

            converted.append(out)
        _close_open_calls()
        return converted

    @_retained_provider_call
    def chat(self, messages, tools=None, stream=True, options=None):
        """OpenAI chat completions со стримингом.

        Возвращает fake Response-like объект, iter_lines() которого
        выдаёт JSON-строки в формате Ollama для совместимости.
        """
        payload = {
            "model": self.model,
            "messages": self._convert_messages(messages, echo_reasoning=self.echo_reasoning),
            "stream": stream,
        }
        payload.update(self._translate_options(options))

        if tools:
            # Ollama tools → OpenAI tools format
            payload["tools"] = self._convert_tools(tools)

        resp = self._post_with_retry(
            self._api_url("chat/completions"),
            json=payload,
            stream=stream,
            timeout=(15, self.timeout),
        )

        if stream:
            # Оборачиваем в адаптер, который конвертирует SSE → Ollama JSON lines
            return _OpenAIStreamAdapter(resp, _detached_policy=getattr(self, "_detached_policy", None))
        else:
            data = resp.json()
            return self._normalize_chat_response(data)

    @_retained_provider_call
    def chat_sync(self, messages, tools=None, options=None):
        payload = {
            "model": self.model,
            "messages": self._convert_messages(messages, echo_reasoning=self.echo_reasoning),
            "stream": False,
        }
        payload.update(self._translate_options(options))

        if tools:
            payload["tools"] = self._convert_tools(tools)

        resp = self._post_with_retry(
            self._api_url("chat/completions"),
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
        policy = getattr(self, "_detached_policy", None)
        reasons = policy.broken_finish_reasons if policy is not None else _BROKEN_FINISH_REASONS
        if choice.get("finish_reason") in reasons:
            raise StreamBrokenError(_broken_finish_message(choice["finish_reason"]))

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
        if thinking and self.echo_reasoning:
            ollama_msg["reasoning_content"] = thinking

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
        if getattr(self, "_attempt_admission", None) is not None:
            raise DetachedAdmissionDenied("detached health route unsupported")
        self._sync_api_key()
        if not self.api_key:
            return False
        try:
            r = requests.get(
                self._api_url("models"),
                headers=self.headers,
                timeout=10,
            )
            return r.status_code == 200
        except Exception:
            return False

    def describe(self):
        self._sync_api_key()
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

_STREAM_BROKEN_MESSAGE = "Поток ответа оборвался, ответ неполный."


def _broken_finish_message(finish_reason: str) -> str:
    return f"Модель не договорила ответ ({finish_reason})."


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

    def __init__(self, response: requests.Response, *, _detached_policy=None):
        self._response = response
        self._closed = False
        self._detached_policy = _detached_policy
        self._broken_message = (_detached_policy.broken_message if _detached_policy is not None
                                else None)
        self._broken_reasons = (_detached_policy.broken_finish_reasons if _detached_policy is not None
                                else None)
        self.usage = None  # Captured from final SSE chunk

    def _raw_lines(self):
        """Строки ответа; сетевой обрыв становится StreamBrokenError."""
        try:
            yield from self._response.iter_lines()
        except (requests.exceptions.ChunkedEncodingError,
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            if not self._closed:
                raise StreamBrokenError(self._broken_message if self._detached_policy is not None
                                        else _STREAM_BROKEN_MESSAGE) from e

    @staticmethod
    def _done_chunk(tool_calls_buffer: Dict[int, Dict]) -> bytes:
        """Финальный чанк: собранные tool_calls из буфера."""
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
        return json.dumps(done_chunk).encode("utf-8")

    def iter_lines(self):
        """Итерировать SSE-поток и конвертировать в Ollama JSON lines."""
        tool_calls_buffer: Dict[int, Dict] = {}  # index → partial tool call
        finished = False  # сервер назвал finish_reason

        for raw_line in self._raw_lines():
            if self._closed:
                return
            if not raw_line:
                continue

            line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line

            # SSE format: "data: {...}" или "data: [DONE]"
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                yield self._done_chunk(tool_calls_buffer)
                return

            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue

            # Capture usage from stream chunk (OpenRouter sends it in final chunk)
            if data.get("usage"):
                self.usage = data["usage"]

            choice = (data.get("choices") or [{}])[0]
            delta = choice.get("delta", {})
            finish_reason = choice.get("finish_reason")
            reasons = (self._broken_reasons if self._detached_policy is not None
                       else _BROKEN_FINISH_REASONS)
            if finish_reason in reasons:
                raise StreamBrokenError(_broken_finish_message(finish_reason))
            if finish_reason:
                finished = True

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

        # Поток кончился без [DONE]: с finish_reason ответ полон, без него — обрыв
        if self._closed:
            return
        if not finished:
            raise StreamBrokenError(self._broken_message if self._detached_policy is not None
                                    else _STREAM_BROKEN_MESSAGE)
        yield self._done_chunk(tool_calls_buffer)

    def close(self):
        """Закрыть стрим."""
        if self._detached_policy is not None:
            # Bound close must expose uncertainty to its outer logical custody.
            self._response.close()
            self._closed = True
            return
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

def create_detached_provider(config, *, fixed_api_key, attempt_admission):
    """Private unwired construction seam; never infer credentials or authority.

    Only explicit concrete configs and fixed string credentials (including "")
    are supported. Bound transport refuses redirects and ambient auth/proxies.
    Its trusted admission owner must retain unresolved calls/sends and actual
    worker exit. Ordinary create_provider and unbound transport are unchanged.
    """
    from body_bound_graph import _detached_provider_config
    config = _detached_provider_config(config)
    if type(fixed_api_key) is not str:
        raise TypeError("explicit fixed credential string required")
    if not isinstance(attempt_admission, DetachedAttemptAdmission):
        raise TypeError("trusted retained attempt admission required")
    if config["provider"] == "ollama":
        if fixed_api_key:
            raise ValueError("Ollama credential mode unsupported")
        provider = OllamaProvider(config)
    else:
        provider = OpenAICompatProvider(config, _fixed_api_key=fixed_api_key)
        provider._detached_policy = _DetachedCloudPolicy.snapshot(provider)
    provider._attempt_admission = attempt_admission
    provider._detached_endpoint = provider.base_url
    provider._detached_model = provider.model
    return provider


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

    # Ключ из параметра, потом из хранилища и env
    api_key = resolve_cloud_api_key(cloud_name, api_key)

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
        r = requests.get(cloud_api_url(cloud_name, base_url, "models"),
                         headers=headers, timeout=10)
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
