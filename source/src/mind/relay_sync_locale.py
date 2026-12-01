"""Publish Primary UI locale to Relay cross-device sync (U12.6)."""

from __future__ import annotations

import json
import time
from typing import Any

SYNC_CHANNEL_USER = "__user__"
SYNC_KIND_UI_LOCALE = "ui_locale"


def _relay_creds(mind: Any) -> dict[str, str]:
    """`access_token` — секрет (T-1092): публичный `get()` его прячет в
    `extra_hidden_keys`. Если `extra` из `get()` уже несёт токен (старое
    хранилище / тестовый дубль) — берём как есть; иначе достаём приватным
    `resolve_extra`, методом хранилища, мимо диспетчера."""
    credential_store = getattr(mind, "credential_store", None)
    if credential_store is None or not hasattr(credential_store, "get"):
        return {}
    try:
        result = credential_store.get("sangha_relay")
    except Exception:
        return {}
    if not isinstance(result, dict) or not result.get("success"):
        return {}
    extra = result.get("extra") or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except Exception:
            return {}
    if not isinstance(extra, dict):
        return {}
    if not extra.get("access_token"):
        resolver = getattr(credential_store, "resolve_extra", None)
        if callable(resolver):
            try:
                full_extra = resolver(result.get("credential_ref") or "sangha_relay")
            except Exception:
                full_extra = None
            if isinstance(full_extra, dict) and full_extra.get("access_token"):
                extra = full_extra
    relay_url = str(extra.get("relay_url") or "").strip()
    access_token = str(extra.get("access_token") or "").strip()
    device_id = str(extra.get("device_id") or "").strip()
    if not relay_url or not access_token or not device_id:
        return {}
    return {
        "relay_url": relay_url.rstrip("/"),
        "access_token": access_token,
        "device_id": device_id,
    }


def publish_ui_locale_to_relay(mind: Any, locale_code: str) -> dict[str, Any]:
    """POST ui_locale to Relay when sangha_relay credentials exist."""
    from ui_language import normalize_ui_language_code

    creds = _relay_creds(mind)
    if not creds:
        return {"ok": False, "skipped": True, "reason": "no_relay_credentials"}

    code = normalize_ui_language_code(locale_code)
    if code not in ("en", "ru", "zh", "ar"):
        return {"ok": False, "skipped": True, "reason": "relay_locale_unsupported"}

    from instruments_path import ensure_instruments_on_path
    ensure_instruments_on_path()
    from base_plugins.relay_connect_helpers import _api_post_auth

    url = creds["relay_url"] + "/api/v1/sync/state"
    body = {
        "device_id": creds["device_id"],
        "channel_id": SYNC_CHANNEL_USER,
        "kind": SYNC_KIND_UI_LOCALE,
        "value": code,
        "lamport_ts": int(time.time() * 1000),
    }
    result = _api_post_auth(url, creds["access_token"], body)
    if not isinstance(result, dict):
        return {"ok": False, "error": "relay_sync_failed"}
    status = str(result.get("status") or "")
    if status not in ("applied", "superseded"):
        return {
            "ok": False,
            "error": result.get("reason") or status or "relay_sync_rejected",
            "relay": result,
        }
    return {"ok": True, "locale": code, "relay": result}
