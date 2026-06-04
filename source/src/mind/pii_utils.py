from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from pathlib import Path

from credentials import CredentialStore


DEVICE_HMAC_KEY_SERVICE = "koan.device_hmac_key"


def get_or_create_device_key(
    *,
    credential_store: CredentialStore | None = None,
    data_root: str | Path | None = None,
) -> str:
    """Return the stable per-device HMAC key, creating it on first use."""
    if credential_store is None:
        if data_root is None:
            raise ValueError("data_root is required when credential_store is not provided")
        credential_store = CredentialStore(str(data_root))

    current = credential_store.get(DEVICE_HMAC_KEY_SERVICE)
    password = str((current or {}).get("password") or "").strip()
    if (current or {}).get("success") and password:
        return password

    device_key = secrets.token_hex(32)
    credential_store.save(
        DEVICE_HMAC_KEY_SERVICE,
        username="device",
        password=device_key,
        notes="Stable HMAC key for PII hashing",
    )
    return device_key


def hmac_value(value: str, device_key: str) -> str:
    """Compute an HMAC-SHA256 hex digest for a raw PII value."""
    raw = str(value)
    key = str(device_key)
    return hmac.new(key.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()


def redact(value: str, value_type: str) -> str:
    """Return a human-safe redacted representation for a PII value."""
    raw = str(value or "")
    kind = str(value_type or "").strip().lower()

    if not raw:
        return ""
    if kind == "phone":
        compact = _compact_phone(raw)
        if len(compact) <= 4:
            return "***"
        prefix_len = 2 if compact.startswith("+") and len(compact) > 1 else 1
        return f"{compact[:prefix_len]}***{compact[-4:]}"
    if kind == "email":
        local, sep, domain = raw.partition("@")
        if not sep or not local or not domain:
            return _redact_generic(raw)
        return f"{local[0]}***@{domain}"
    if kind == "name":
        return f"{raw[0].upper()}***"
    if kind == "handle":
        prefix = "@" if raw.startswith("@") else ""
        body = raw[1:] if prefix else raw
        if not body:
            return "***"
        return f"{prefix}{body[0]}***"
    return _redact_generic(raw)


def _compact_phone(value: str) -> str:
    chars: list[str] = []
    for index, char in enumerate(str(value).strip()):
        if char.isdigit():
            chars.append(char)
        elif char == "+" and index == 0:
            chars.append(char)
    return "".join(chars)


def _redact_generic(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    return f"{value[0]}***"


__all__ = [
    "DEVICE_HMAC_KEY_SERVICE",
    "get_or_create_device_key",
    "hmac_value",
    "redact",
]