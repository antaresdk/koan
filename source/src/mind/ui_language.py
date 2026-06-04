"""UI locale codes and mapping to LLM response language names."""

from __future__ import annotations

UI_LANGUAGE_CODES: tuple[str, ...] = ("en", "ru", "zh", "ar")
DEFAULT_UI_LANGUAGE = "ru"

CODE_TO_PROMPT_NAME: dict[str, str] = {
    "en": "English",
    "ru": "Russian",
    "zh": "Chinese",
    "ar": "Arabic",
}

_LEGACY_NAME_TO_CODE: dict[str, str] = {
    "english": "en",
    "russian": "ru",
    "chinese": "zh",
    "arabic": "ar",
    "deutsch": "en",
    "german": "en",
    "french": "en",
    "spanish": "en",
    "japanese": "en",
}


def normalize_ui_language_code(value: object) -> str:
    """Return a supported UI language code from code or legacy prompt name."""
    token = str(value or "").strip().lower()
    if not token:
        return DEFAULT_UI_LANGUAGE
    if token in UI_LANGUAGE_CODES:
        return token
    if token in _LEGACY_NAME_TO_CODE:
        return _LEGACY_NAME_TO_CODE[token]
    if token in CODE_TO_PROMPT_NAME:
        return token
    return DEFAULT_UI_LANGUAGE


def prompt_name_for_code(code: str) -> str:
    """Map UI locale code to the name used in language.md."""
    normalized = normalize_ui_language_code(code)
    return CODE_TO_PROMPT_NAME.get(normalized, CODE_TO_PROMPT_NAME[DEFAULT_UI_LANGUAGE])


def resolve_ui_language(config: dict | None) -> str:
    """Resolve active UI locale from mind config."""
    cfg = config or {}
    if cfg.get("ui_language") is not None:
        return normalize_ui_language_code(cfg.get("ui_language"))
    return normalize_ui_language_code(cfg.get("response_language", DEFAULT_UI_LANGUAGE))


def parse_ui_language_request(value: object) -> str | None:
    """Parse API payload; return code or None if unsupported."""
    token = str(value or "").strip().lower()
    if not token:
        return None
    if token in UI_LANGUAGE_CODES:
        return token
    if token in _LEGACY_NAME_TO_CODE:
        return _LEGACY_NAME_TO_CODE[token]
    for code, name in CODE_TO_PROMPT_NAME.items():
        if token == name.lower():
            return code
    return None


def apply_ui_language(config: dict, code: str) -> tuple[str, str]:
    """Persist UI locale code and matching response_language prompt name."""
    parsed = parse_ui_language_request(code)
    if parsed is None:
        raise ValueError("unsupported language")
    normalized = parsed
    old_code = resolve_ui_language(config)
    old_prompt = str(config.get("response_language") or prompt_name_for_code(old_code))
    prompt_name = prompt_name_for_code(normalized)
    config["ui_language"] = normalized
    config["response_language"] = prompt_name
    return old_code, normalized
