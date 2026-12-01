"""Koan Model Compatibility -- unified model compat layer.

Tasks:
- store/restore model profiles (options + compat + provider)
- safe model switching without code changes
- unified text extraction from response/thinking fields
- support both local (Ollama) and cloud (xAI, OpenAI, ...) providers
- auto-detect vision capability of Ollama models via /api/show
"""

from __future__ import annotations

import time as _time
from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_COMPAT: Dict[str, Any] = {
    # Показывать thinking пользователю в чате/стриме
    "include_thinking_in_display": True,
    # Для машинного парсинга сначала response, иначе thinking
    "prefer_thinking_for_machine": False,
    # Нужна ли очистка <think>...</think> при структурном парсинге
    "strip_think_tags": True,
    # Модель/рантайм поддерживает native tool_calls
    "native_tool_calls": True,
    # Модель поддерживает vision (изображения)
    "supports_vision": False,
    # Ход мысли — отдельным полем: ответом считается только content,
    # а не "content, иначе thinking" на каждом чанке
    "separate_thinking": False,
}

# Паттерны имён моделей с поддержкой vision
_VISION_MODEL_PATTERNS = (
    "llava", "bakllava", "llama3.2-vision", "llama-3.2-vision",
    "qwen-vl", "qwen2-vl", "qwen2.5-vl", "qwen3-vl", "qwen3.5",
    "gpt-4o", "gpt-4-turbo", "gpt-4-vision",
    "claude-3", "claude-4",
    "gemini-2", "gemini-1.5", "gemini-pro-vision",
    "mimo-v2-omni", "minicpm-v", "internvl",
    "pixtral", "molmo", "moondream",
)

# Семейства моделей Ollama, указывающие на vision
_VISION_FAMILIES = {"clip", "mllama"}

# ── Кэш Ollama vision-детекции ──
# {model_name: (supports_vision: bool, timestamp: float)}
_ollama_vision_cache: Dict[str, Tuple[bool, float]] = {}
_OLLAMA_CACHE_TTL = 3600  # 1 час


def query_ollama_model_info(model: str, host: str = "localhost",
                            port: int = 11434, timeout: int = 5) -> Optional[Dict]:
    """Запросить метаданные модели через Ollama /api/show.

    Returns:
        dict с ключами: capabilities, details.families, model_info и пр.
        None при ошибке или если Ollama недоступен.
    """
    import requests
    try:
        url = f"http://{host}:{port}/api/show"
        resp = requests.post(url, json={"name": model}, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return None


def check_ollama_vision(model: str, host: str = "localhost",
                        port: int = 11434) -> bool:
    """Определить поддерживает ли Ollama-модель vision.

    Проверяет:
    1. Кэш (TTL 1 час)
    2. /api/show → capabilities (массив, ищем "vision")
    3. /api/show → details.families (ищем clip/mllama)
    4. Паттерны имени модели как fallback

    Returns:
        True если модель поддерживает vision.
    """
    now = _time.monotonic()

    # Кэш
    cached = _ollama_vision_cache.get(model)
    if cached and (now - cached[1]) < _OLLAMA_CACHE_TTL:
        return cached[0]

    result = False

    # Запрос к Ollama
    info = query_ollama_model_info(model, host, port)
    if info:
        # 1. capabilities: ["completion", "tools", "vision", ...]
        caps = info.get("capabilities") or []
        if "vision" in caps:
            result = True
        else:
            # 2. details.families: ["llama", "clip"] → clip = vision
            details = info.get("details") or {}
            families = set(details.get("families") or [])
            if families & _VISION_FAMILIES:
                result = True

        # 3. model_info: ключи вида "*.vision.*" → vision-архитектура
        if not result:
            mi = info.get("model_info") or {}
            if any(".vision." in k for k in mi):
                result = True

    # 3. Fallback: паттерны имени
    if not result:
        m = model.lower()
        if any(p in m for p in _VISION_MODEL_PATTERNS):
            result = True

    _ollama_vision_cache[model] = (result, now)
    return result


def list_ollama_vision_models(host: str = "localhost",
                              port: int = 11434) -> List[str]:
    """Получить список ВСЕХ Ollama-моделей с поддержкой vision.

    Запрашивает /api/tags, затем проверяет каждую через check_ollama_vision().

    Returns:
        Список имён vision-capable моделей. Пустой если Ollama недоступен.
    """
    import requests
    try:
        url = f"http://{host}:{port}/api/tags"
        resp = requests.get(url, timeout=5)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []

    vision_models = []
    for m in data.get("models", []):
        name = m.get("name", "")
        if not name:
            continue

        # Быстрая проверка: families из /api/tags
        details = m.get("details") or {}
        families = set(details.get("families") or [])
        if families & _VISION_FAMILIES:
            vision_models.append(name)
            _ollama_vision_cache[name] = (True, _time.monotonic())
            continue

        # Полная проверка через /api/show
        if check_ollama_vision(name, host, port):
            vision_models.append(name)

    return vision_models


def infer_model_compat(model: str, explicit: Optional[Dict[str, Any]] = None,
                       *,  ollama_host: str = "", ollama_port: int = 0) -> Dict[str, Any]:
    """Построить compat-профиль для модели (heuristic + explicit override).

    Если ollama_host задан — дополнительно проверяет vision через Ollama API.
    """
    m = (model or "").lower()
    compat = deepcopy(DEFAULT_COMPAT)

    # Модели, где часто полезно показывать thinking в UI
    if any(k in m for k in ("gpt-oss", "opus-distil", "deepseek-r1", "qwq")):
        compat["include_thinking_in_display"] = True

    # Осторожный режим: у части кодовых моделей thinking отсутствует
    if any(k in m for k in ("codellama", "starcoder", "phi", "mistral")):
        compat["include_thinking_in_display"] = False

    # Cloud reasoning models (Grok, GPT-4o, Claude) — thinking в reasoning_content
    if any(k in m for k in ("grok-4", "grok-3", "o1", "o3", "o4")):
        compat["include_thinking_in_display"] = True
        compat["strip_think_tags"] = False  # cloud модели не используют <think> tags

    # Yandex модели (yandexgpt, aliceai, deepseek-v32 на Yandex)
    if any(k in m for k in ("yandexgpt", "aliceai", "gpt://")):
        compat["include_thinking_in_display"] = True
        compat["strip_think_tags"] = False

    # DeepSeek reasoning (V3.2 thinking mode, R1)
    if any(k in m for k in ("deepseek-v32", "deepseek-reasoner")):
        compat["include_thinking_in_display"] = True
        compat["strip_think_tags"] = False

    # DeepSeek официального API: мышление включено по умолчанию, ход мысли идёт
    # отдельным reasoning_content и в ответ и в чат попадать не должен
    if any(k in m for k in ("deepseek-flash", "deepseek-v4")):
        compat["include_thinking_in_display"] = False
        compat["strip_think_tags"] = False
        compat["separate_thinking"] = True

    # OpenRouter models (Claude, MiMo, Solar, etc.) — cloud, no <think> tags
    if any(k in m for k in ("anthropic/", "claude", "xiaomi/", "mimo", "upstage/", "solar")):
        compat["include_thinking_in_display"] = True
        compat["strip_think_tags"] = False
        compat["native_tool_calls"] = True

    if explicit:
        compat.update(explicit)

    # Vision: автодетекция по имени модели
    if not compat.get("supports_vision"):
        if any(k in m for k in _VISION_MODEL_PATTERNS):
            compat["supports_vision"] = True

    # Vision: проверка через Ollama API (если доступен)
    if not compat.get("supports_vision") and ollama_host:
        try:
            if check_ollama_vision(model, ollama_host, ollama_port or 11434):
                compat["supports_vision"] = True
        except Exception:
            pass

    return compat


# Профили моделей, которые поставляются с проектом. Здесь только провайдер,
# адрес и параметры — никаких ключей. Ключ живёт в зашифрованном vault машины
# (credentials.py), поэтому профиль можно версионировать, а секрет — нет.
SHIPPED_MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
    "openrouter/free": {
        "model": "openrouter/free",
        "provider": "openai_compat",
        "cloud_name": "openrouter",
        "cloud_base_url": "https://openrouter.ai/api/v1",
        "api_key": "",
        "folder_id": "",
        "options": {"max_tokens": 4096, "temperature": 0.4},
        "compat": {
            "include_thinking_in_display": True,
            "prefer_thinking_for_machine": False,
            "strip_think_tags": True,
            "native_tool_calls": True,
            "supports_vision": False,
        },
        "updated_at": "2026-12-01T00:00:00Z",
    },
}


def ensure_model_profiles(config: Dict[str, Any]) -> Dict[str, Any]:
    """Гарантировать структуру model_profiles в конфиге."""
    if "model_profiles" not in config or not isinstance(config.get("model_profiles"), dict):
        config["model_profiles"] = {}

    for profile_key, profile in SHIPPED_MODEL_PROFILES.items():
        config["model_profiles"].setdefault(profile_key, deepcopy(profile))

    model = config.get("model", "")
    options = config.get("options", {}) or {}
    compat = infer_model_compat(model, config.get("compat"))

    if model and model not in config["model_profiles"]:
        config["model_profiles"][model] = {
            "model": model,
            "provider": config.get("provider", "ollama"),
            "cloud_name": config.get("cloud_name", ""),
            "cloud_base_url": config.get("cloud_base_url", ""),
            "api_key": config.get("api_key", ""),
            "folder_id": config.get("folder_id", ""),
            "options": deepcopy(options),
            "compat": deepcopy(compat),
            "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }

    if "active_profile" not in config:
        config["active_profile"] = model

    if "compat" not in config or not isinstance(config.get("compat"), dict):
        config["compat"] = compat

    return config


def remember_model_profile(
    config: Dict[str, Any],
    model: str,
    options: Optional[Dict[str, Any]] = None,
    compat: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Сохранить текущие параметры модели в model_profiles."""
    ensure_model_profiles(config)
    model = model or config.get("model", "")
    if not model:
        return config

    # Определяем provider: если модель содержит "/" — это облачная (openai_compat),
    # если нет — берём из конфига (обычно ollama для локальных)
    _provider = config.get("provider", "ollama")
    if "/" in model and _provider == "ollama":
        _provider = "openai_compat"

    entry = {
        "model": model,
        "provider": _provider,
        "cloud_name": config.get("cloud_name", ""),
        "cloud_base_url": config.get("cloud_base_url", ""),
        "api_key": config.get("api_key", ""),
        "folder_id": config.get("folder_id", ""),
        "options": deepcopy(options if options is not None else (config.get("options", {}) or {})),
        "compat": infer_model_compat(model, compat if compat is not None else config.get("compat")),
        "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    config["model_profiles"][model] = entry
    return config


def activate_model_profile(config: Dict[str, Any], target: str) -> Dict[str, Any]:
    """Переключить активный профиль на target (имя модели или профиль)."""
    ensure_model_profiles(config)
    target = (target or "").strip()
    if not target:
        target = config.get("active_profile") or config.get("model", "")

    profile = config["model_profiles"].get(target)

    # Если профиля ещё нет — создаём из текущих options + inferred compat
    if profile is None:
        profile = {
            "model": target,
            "options": deepcopy(config.get("options", {}) or {}),
            "compat": infer_model_compat(target),
            "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }
        config["model_profiles"][target] = profile

    config["active_profile"] = target
    config["model"] = profile.get("model", target)
    config["options"] = deepcopy(profile.get("options", {}) or {})
    config["compat"] = infer_model_compat(config["model"], profile.get("compat"))
    # Восстанавливаем provider-поля из профиля
    config["provider"] = profile.get("provider", "ollama")
    config["cloud_name"] = profile.get("cloud_name", "")
    config["cloud_base_url"] = profile.get("cloud_base_url", "")
    config["api_key"] = profile.get("api_key", "")
    config["folder_id"] = profile.get("folder_id", "")
    return deepcopy(profile)


def extract_generate_parts(chunk: Dict[str, Any], compat: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str, str]:
    """Вернуть (response, thinking, display_text, machine_text) для /api/generate chunk."""
    compat = compat or DEFAULT_COMPAT
    response_text = (chunk or {}).get("response", "") or ""
    thinking_text = (chunk or {}).get("thinking", "") or ""

    separate = compat.get("separate_thinking", False)

    if compat.get("include_thinking_in_display", True):
        display_text = f"{thinking_text}{response_text}"
    elif separate:
        display_text = response_text
    else:
        display_text = response_text or thinking_text

    if compat.get("prefer_thinking_for_machine", False):
        machine_text = thinking_text or response_text
    elif separate:
        machine_text = response_text
    else:
        machine_text = response_text or thinking_text

    return response_text, thinking_text, display_text, machine_text


def extract_chat_parts(message: Dict[str, Any], compat: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str, str]:
    """Вернуть (content, thinking, display_text, machine_text) для /api/chat message."""
    compat = compat or DEFAULT_COMPAT
    content_text = (message or {}).get("content", "") or ""
    thinking_text = (message or {}).get("thinking", "") or ""

    separate = compat.get("separate_thinking", False)

    if compat.get("include_thinking_in_display", True):
        display_text = f"{thinking_text}{content_text}"
    elif separate:
        display_text = content_text
    else:
        display_text = content_text or thinking_text

    if compat.get("prefer_thinking_for_machine", False):
        machine_text = thinking_text or content_text
    elif separate:
        machine_text = content_text
    else:
        machine_text = content_text or thinking_text

    return content_text, thinking_text, display_text, machine_text


# ── Preferred default model (qwen3.5:9b) ─────────────────────────────────────

PREFERRED_DEFAULT_OLLAMA_MODEL = "qwen3.5:9b"
PREFERRED_DEFAULT_CANDIDATES = (
    "qwen3.5:9b",
    "qwen3.5:9b-instruct",
    "qwen3.5",
    "qwen3.5:latest",
)
_LEGACY_SHIPPED_DEFAULT_MODELS = frozenset({
    "gpt-oss:20b",
    "gpt-oss:20b:latest",
    "gpt-oss",
    "gpt-oss:latest",
})


def is_legacy_shipped_default_model(name: str) -> bool:
    """True для заводского gpt-oss и пустых псевдонимов."""
    token = str(name or "").strip().lower()
    if not token:
        return False
    if token in _LEGACY_SHIPPED_DEFAULT_MODELS:
        return True
    return token.startswith("gpt-oss")


def pick_preferred_default_model(
    config: Dict[str, Any],
    *,
    installed_models: Optional[List[str]] = None,
) -> str:
    """Выбрать лучший локальный профиль qwen3.5 для дефолта."""
    ensure_model_profiles(config)
    candidates: List[str] = []
    for key in (config.get("model_profiles") or {}):
        if str(key).lower().startswith("qwen3.5"):
            candidates.append(str(key))
    for item in PREFERRED_DEFAULT_CANDIDATES:
        if item not in candidates:
            candidates.append(item)
    if installed_models:
        installed = {str(m).strip() for m in installed_models if m}
        for candidate in candidates:
            if candidate in installed:
                return candidate
        for model in installed:
            if "qwen3.5" in model.lower():
                return model
    return PREFERRED_DEFAULT_OLLAMA_MODEL


def remap_legacy_model_reference(value: str, target: str) -> str:
    """Заменить gpt-oss профиль/модель на target; pool: и пустые не трогаем."""
    token = str(value or "").strip()
    if not token or token.startswith("pool:"):
        return token
    if is_legacy_shipped_default_model(token):
        return target
    return token


def _migrate_contour_policy_models(data_root: Any, target: str) -> bool:
    try:
        from pathlib import Path
        import json as _json
        from koan_contour import _resolve_policy_path

        path = _resolve_policy_path(Path(str(data_root)))
        if not path.is_file():
            return False
        raw = _json.loads(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return False
        changed = False
        for section in ("conscious", "subconscious"):
            block = raw.get(section)
            if not isinstance(block, dict):
                continue
            model = str(block.get("model") or "").strip()
            if is_legacy_shipped_default_model(model):
                block["model"] = target
                changed = True
        if changed:
            path.write_text(_json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return changed
    except Exception:
        return False


def apply_preferred_default_model(
    config: Dict[str, Any],
    *,
    reflections: Any = None,
    data_root: Any = None,
    installed_models: Optional[List[str]] = None,
) -> bool:
    """Перевести глобальный дефолт и привязки режимов с gpt-oss на qwen3.5:9b."""
    ensure_model_profiles(config)
    target = pick_preferred_default_model(config, installed_models=installed_models)
    changed = False

    needs_global = any(
        is_legacy_shipped_default_model(config.get(field))
        for field in ("model", "pinned_model", "active_profile")
    )
    if needs_global:
        activate_model_profile(config, target)
        config["pinned_model"] = config.get("model", target)
        changed = True

    remember_model_profile(
        config,
        model=config.get("model", target),
        options=config.get("options", {}),
        compat=config.get("compat"),
    )

    if data_root:
        changed = _migrate_contour_policy_models(data_root, target) or changed

    balancer = getattr(reflections, "_balancer", None) if reflections is not None else None
    if balancer is not None:
        balancer_changed = False
        for mode, profile in list(getattr(balancer, "mode_models", {}).items()):
            new_value = remap_legacy_model_reference(profile, target)
            if new_value != profile:
                balancer.mode_models[mode] = new_value
                balancer_changed = True
        for group, profile in list(getattr(balancer, "group_models", {}).items()):
            new_value = remap_legacy_model_reference(profile, target)
            if new_value != profile:
                balancer.group_models[group] = new_value
                balancer_changed = True
        for pool in (getattr(balancer, "model_pools", {}) or {}).values():
            if not isinstance(pool, dict):
                continue
            models = pool.get("models")
            if not isinstance(models, list):
                continue
            new_models = [remap_legacy_model_reference(m, target) for m in models]
            if new_models != models:
                pool["models"] = new_models
                balancer_changed = True
        if balancer_changed and hasattr(balancer, "save"):
            balancer.save()
            changed = True

        default = getattr(reflections, "_default_ollama_model", None)
        if is_legacy_shipped_default_model(default):
            reflections._default_ollama_model = config.get("model", target)
            reflections._ollama_model = reflections._default_ollama_model
            changed = True

    if changed:
        config["preferred_default_model"] = target
    return changed
