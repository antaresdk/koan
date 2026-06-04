from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Mapping


TELEGRAM_LIVE_SMOKE_ARTIFACT = "telegram_live_smoke.json"


def utc_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time()))


class ConnectionHealthProbe:
    """User-facing channel connection health snapshot.

    The probe is read-only: it reports auth/session state and recovery hints.
    Mutating operations such as reconnect/revoke stay in GUI handlers.
    """

    def __init__(self, *, tools: Any, entity_manager: Any = None, data_root: Any = None, profile: str = "", now_fn=None) -> None:
        self.tools = tools
        self.entity_manager = entity_manager or getattr(tools, "entity_manager", None)
        self.data_root = _coerce_data_root(data_root) or _coerce_data_root(getattr(tools, "data_root", None))
        self.profile = str(profile or "")
        self.now_fn = now_fn or time.time

    def probe_all(self, *, persist: bool = False, source: str = "manual", profile: str = "") -> dict[str, Any]:
        routes = [self.probe_channel(key) for key in self._channel_keys()]
        routes.sort(key=lambda item: str(item.get("channel_key") or ""))
        active_profile = str(profile or self.profile or "")
        snapshot = {"success": True, "routes": routes, "count": len(routes), "checked_at": utc_iso(self.now_fn())}
        if active_profile:
            snapshot["profile"] = active_profile
        if persist:
            saved = self.save_snapshot(snapshot, source=source)
            if saved.get("success"):
                snapshot["persisted"] = saved
                artifact = self.write_release_artifact(snapshot, source=source, profile=active_profile)
                if artifact.get("success"):
                    snapshot["release_artifact"] = artifact
        return snapshot

    def save_snapshot(self, snapshot: Mapping[str, Any], *, source: str = "manual") -> dict[str, Any]:
        path = self._snapshot_path()
        if path is None:
            return {"success": False, "error": "data_root unavailable"}
        payload = dict(snapshot or {})
        payload["source"] = str(source or "manual")
        payload["persisted_at"] = utc_iso(self.now_fn())
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(path)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "path": str(path), "source": payload["source"], "persisted_at": payload["persisted_at"]}

    def load_snapshot(self) -> dict[str, Any]:
        path = self._snapshot_path()
        if path is None or not path.exists():
            return {"success": False, "error": "snapshot unavailable"}
        try:
            data = json.loads(path.read_text("utf-8"))
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return data if isinstance(data, dict) else {"success": False, "error": "invalid snapshot"}

    def write_release_artifact(self, snapshot: Mapping[str, Any], *, source: str = "manual", profile: str = "") -> dict[str, Any]:
        if not _is_release_probe(source=source, profile=profile or str((snapshot or {}).get("profile") or "")):
            return {"success": False, "skipped": "not_release_profile"}
        telegram_routes = _healthy_telegram_routes(snapshot)
        if not telegram_routes:
            return {"success": False, "skipped": "no_healthy_telegram_route"}
        path_root = self.data_root / "_release" if self.data_root is not None else None
        if path_root is None:
            return {"success": False, "error": "data_root unavailable"}
        created_at = utc_iso(self.now_fn())
        artifact = {
            "schema_version": "connection_health.telegram_smoke_artifact.v1",
            "kind": "telegram_smoke",
            "created_at": created_at,
            "source": str(source or "manual"),
            "profile": str(profile or (snapshot or {}).get("profile") or ""),
            "checked_at": str((snapshot or {}).get("checked_at") or ""),
            "telegram_routes": telegram_routes,
            "route_count": len(telegram_routes),
            "signature_algorithm": "sha256",
        }
        signature = _artifact_signature(artifact)
        artifact["signature"] = signature
        safe_ts = created_at.replace(":", "").replace("-", "").replace("T", "_").replace("Z", "Z")
        path = path_root / f"telegram_smoke_{safe_ts}.json"
        sig_path = path.with_suffix(path.suffix + ".sha256")
        canonical_path = path_root / TELEGRAM_LIVE_SMOKE_ARTIFACT
        canonical_sig_path = canonical_path.with_suffix(canonical_path.suffix + ".sha256")
        try:
            path_root.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(artifact, ensure_ascii=False, indent=2)
            path.write_text(payload, "utf-8")
            canonical_path.write_text(payload, "utf-8")
            sig_path.write_text(f"{signature}  {path.name}\n", "utf-8")
            canonical_sig_path.write_text(f"{signature}  {canonical_path.name}\n", "utf-8")
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "path": str(path),
            "signature_path": str(sig_path),
            "canonical_path": str(canonical_path),
            "canonical_signature_path": str(canonical_sig_path),
            "signature": signature,
            "route_count": len(telegram_routes),
        }

    def _snapshot_path(self) -> Path | None:
        if self.data_root is None:
            return None
        return self.data_root / "_connection_health.json"

    def probe_channel(self, channel_key: str) -> dict[str, Any]:
        key = str(channel_key or "").strip()
        store = getattr(self.tools, "channel_store", None)
        registry = getattr(self.tools, "channel_registry", None)
        root = self._safe_get_channel(store, key)
        adapter = self._safe_resolve(registry, key)
        caps = self._capabilities(adapter)
        auth = self._auth_state(adapter)
        metadata = (root or {}).get("data", {}).get("metadata", {}) if isinstance(root, Mapping) else {}
        route_type = key.split(":", 1)[0] if ":" in key else key
        status = self._connection_status(adapter=adapter, caps=caps, auth=auth)
        reason = str(auth.get("reason") or "").strip()
        account_label = self._account_label(metadata, auth)
        last_2fa = self._last_auth_recovery_request(key)
        mailboxes = self._mailboxes_for(store, key) if route_type == "email" else []
        route = {
            "channel_key": key,
            "route": key,
            "title": str((root or {}).get("title") or key),
            "route_type": route_type,
            "adapter": str(((root or {}).get("data") or {}).get("adapter") or caps.get("extra", {}).get("transport") or ""),
            "connection_status": status,
            "credentials_status": "ok" if auth.get("authenticated") or not caps.get("needs_auth") else "auth_required",
            "session_status": "connected" if auth.get("authenticated") else "not_connected" if adapter else "transport_missing",
            "account_identity": {"display_label": account_label} if account_label else {},
            "capabilities": caps,
            "auth": {
                "authenticated": bool(auth.get("authenticated")),
                "reason": reason,
                "expires_at": float(auth.get("expires_at") or 0),
                "metadata": self._safe_auth_metadata(auth.get("metadata")),
            },
            "read": self._cap_status(caps.get("can_fetch"), status),
            "send": "read_only" if route_type == "email" else self._cap_status(caps.get("can_send"), status),
            "verify": "unknown" if caps.get("can_fetch") else "unsupported",
            "last_checked_at": utc_iso(self.now_fn()),
            "last_error": "" if status == "ok" else reason or "adapter is not available",
            "recovery": self._recovery_text(route_type, status, reason),
            "last_2fa_attempt": last_2fa,
            "service_route_explanation": self._service_route_explanation(route_type, reason),
            "mailbox_count": len(mailboxes),
            "mailboxes": mailboxes,
            "read_only": True if route_type == "email" else None,
        }
        return {key: value for key, value in route.items() if value not in (None, [], {})}

    def create_recovery_request(self, channel_key: str) -> dict[str, Any]:
        key = str(channel_key or "").strip()
        if not key:
            return {"success": False, "error": "channel_key is required"}
        if self.entity_manager is None or not hasattr(self.entity_manager, "add_entry"):
            return {"success": False, "error": "entity manager is unavailable"}
        health = self.probe_channel(key)
        source_id = f"connection.recovery.{hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]}"
        existing = self._pending_request_by_source(source_id)
        if existing:
            return {"success": True, "request_id": str(existing.get("id") or ""), "deduped": True, "health": health}
        question = self._recovery_question(key, health)
        result = self.entity_manager.add_entry(
            "user_requests",
            "Channel connection recovery required",
            question,
            {
                "source_type": "connection_health",
                "source_id": source_id,
                "kind": "channel_auth_recovery",
                "schema_version": "channel_auth_recovery.v1",
                "question": question,
                "status": "pending",
                "channel_key": key,
                "connection_status": health.get("connection_status", ""),
                "auth_reason": (health.get("auth") or {}).get("reason", ""),
                "context": health.get("recovery", "Reconnect the channel, then retry the onboarding or connection check."),
            },
        )
        entry = result.get("entry") if isinstance(result, Mapping) else None
        return {"success": bool(result.get("success")) if isinstance(result, Mapping) else bool(result), "request_id": str((entry or {}).get("id") or ""), "deduped": False, "health": health}

    def _channel_keys(self) -> list[str]:
        keys: set[str] = set()
        registry = getattr(self.tools, "channel_registry", None)
        lister = getattr(registry, "list", None)
        if callable(lister):
            try:
                keys.update(str(item) for item in lister() if str(item or "").strip())
            except Exception:
                pass
        store = getattr(self.tools, "channel_store", None)
        channel_lister = getattr(store, "list_channels", None)
        if callable(channel_lister):
            try:
                for item in channel_lister() or []:
                    data = item.get("data", {}) if isinstance(item, Mapping) else {}
                    key = str(data.get("channel_key") or "").strip()
                    if key:
                        keys.add(key)
            except Exception:
                pass
        if not keys:
            keys.add("telegram:primary")
        return sorted(key for key in keys if not key.startswith("max:"))

    def _auth_state(self, adapter: Any) -> dict[str, Any]:
        method = getattr(adapter, "refresh_auth", None)
        if not callable(method):
            return {"authenticated": False, "reason": "refresh_auth unavailable", "expires_at": 0, "metadata": {}}
        try:
            value = method()
        except Exception as exc:
            return {"authenticated": False, "reason": str(exc), "expires_at": 0, "metadata": {}}
        if hasattr(value, "to_dict"):
            value = value.to_dict()
        return dict(value or {}) if isinstance(value, Mapping) else {"authenticated": bool(value), "reason": "", "expires_at": 0, "metadata": {}}

    def _capabilities(self, adapter: Any) -> dict[str, Any]:
        method = getattr(adapter, "describe_capabilities", None)
        if not callable(method):
            return {"can_fetch": False, "can_send": False, "can_list_sub_channels": False, "needs_auth": True, "extra": {}}
        try:
            value = method()
        except Exception as exc:
            return {"can_fetch": False, "can_send": False, "can_list_sub_channels": False, "needs_auth": True, "error": str(exc), "extra": {}}
        if hasattr(value, "to_dict"):
            value = value.to_dict()
        return dict(value or {}) if isinstance(value, Mapping) else {}

    def _connection_status(self, *, adapter: Any, caps: Mapping[str, Any], auth: Mapping[str, Any]) -> str:
        if adapter is None:
            return "transport_unavailable"
        if caps.get("needs_auth") and not auth.get("authenticated"):
            return "auth_required"
        if auth.get("authenticated") or not caps.get("needs_auth"):
            return "ok"
        return "unknown"

    def _safe_get_channel(self, store: Any, channel_key: str) -> Mapping[str, Any] | None:
        getter = getattr(store, "get_channel", None)
        if not callable(getter):
            return None
        try:
            return getter(channel_key)
        except Exception:
            return None

    def _safe_resolve(self, registry: Any, channel_key: str) -> Any:
        resolver = getattr(registry, "resolve", None)
        if not callable(resolver):
            return None
        try:
            return resolver(channel_key)
        except Exception:
            return None

    def _safe_auth_metadata(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            return {}
        out: dict[str, Any] = {}
        for key in ("user", "account", "account_label", "disabled"):
            item = value.get(key)
            if item not in (None, "", [], {}):
                if key == "disabled":
                    out[key] = item
                elif not _looks_like_raw_identifier(str(item)):
                    out[key] = str(item)[:120]
                else:
                    out[f"{key}_present"] = True
        if value.get("phone"):
            out["phone_present"] = True
        return out

    def _account_label(self, metadata: Any, auth: Mapping[str, Any]) -> str:
        meta = metadata if isinstance(metadata, Mapping) else {}
        auth_meta = auth.get("metadata") if isinstance(auth.get("metadata"), Mapping) else {}
        for value in (meta.get("account_label"), meta.get("user"), auth_meta.get("user"), auth_meta.get("account")):
            text = str(value or "").strip()
            if text and not _looks_like_raw_identifier(text):
                return text[:120]
        return ""

    def _cap_status(self, supported: Any, status: str) -> str:
        if not supported:
            return "unsupported"
        return "ok" if status == "ok" else "blocked"

    def _mailboxes_for(self, store: Any, channel_key: str) -> list[dict[str, Any]]:
        lister = getattr(store, "list_subchannels", None)
        if not callable(lister):
            return []
        try:
            items = lister(parent_channel_key=channel_key) or []
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            data = item.get("data") if isinstance(item.get("data"), Mapping) else {}
            metadata = data.get("metadata") if isinstance(data.get("metadata"), Mapping) else {}
            title = str(item.get("title") or metadata.get("folder") or data.get("channel_key") or "")
            out.append({
                "channel_key": str(data.get("channel_key") or ""),
                "title": title[:120],
                "kind": str(data.get("kind") or metadata.get("role") or "folder")[:80],
                "folder": str(metadata.get("folder") or "")[:160],
                "unread": int(data.get("unread") or 0),
            })
        return out[:50]

    def _recovery_text(self, route_type: str, status: str, reason: str) -> str:
        if status == "ok":
            return ""
        text = str(reason or "").lower()
        if route_type == "telegram" and any(token in text for token in ("needs_code", "2fa", "password", "session")):
            return "Telegram needs a login code, 2FA confirmation, or refreshed Telethon session. Complete it, then reconnect."
        if route_type == "telegram":
            return "Reconnect Telegram Monitor from the wizard or Connections panel, then refresh targets."
        if route_type == "email":
            return "Provide a read-only mailbox app password, then run a read check."
        return "Reconnect credentials for this route, then run a connection check."

    def _service_route_explanation(self, route_type: str, reason: str) -> str:
        if route_type != "telegram":
            return ""
        extra = ""
        text = str(reason or "").lower()
        if "proxy" in text or "blocked" in text:
            extra = " Current error mentions proxy/client blocking."
        return "Telegram sends use the service route, independent of the native Desktop client." + extra

    def _last_auth_recovery_request(self, channel_key: str) -> dict[str, Any]:
        if self.entity_manager is None or not hasattr(self.entity_manager, "list_entries"):
            return {}
        try:
            result = self.entity_manager.list_entries("user_requests", fields=["*"], limit=0) or {}
        except TypeError:
            try:
                result = self.entity_manager.list_entries("user_requests", fields=["*"]) or {}
            except Exception:
                return {}
        except Exception:
            return {}
        matches = []
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if not isinstance(data, Mapping):
                continue
            if data.get("kind") != "channel_auth_recovery":
                continue
            if str(data.get("channel_key") or data.get("target_ref") or "") not in {"", channel_key}:
                continue
            matches.append(item)
        if not matches:
            return {}
        latest = sorted(matches, key=lambda item: str(item.get("created_at") or item.get("created") or ""))[-1]
        data = latest.get("data") or {}
        return {
            "request_id": str(latest.get("id") or ""),
            "status": str(data.get("status") or ""),
            "question": str(data.get("question") or latest.get("title") or "")[:240],
            "created_at": str(latest.get("created_at") or latest.get("created") or ""),
        }

    def _pending_request_by_source(self, source_id: str) -> Mapping[str, Any] | None:
        if self.entity_manager is None or not hasattr(self.entity_manager, "list_entries"):
            return None
        try:
            result = self.entity_manager.list_entries("user_requests", fields=["*"]) or {}
        except Exception:
            return None
        for item in result.get("items", []) or []:
            data = item.get("data") if isinstance(item, Mapping) else None
            if isinstance(data, Mapping) and data.get("source_id") == source_id and data.get("status") == "pending":
                return item
        return None

    def _recovery_question(self, channel_key: str, health: Mapping[str, Any]) -> str:
        route_type = str(health.get("route_type") or "").strip()
        if route_type == "telegram":
            return f"Telegram: reconnect or complete 2FA for {channel_key}, then refresh targets."
        if route_type == "email":
            return f"Email: provide a read-only app password for {channel_key}, then run test read."
        return f"Reconnect credentials for {channel_key}, then run a connection check."


def _looks_like_raw_identifier(value: str) -> bool:
    text = str(value or "").strip()
    if re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
        return True
    if re.fullmatch(r"\+?\d[\d\s().-]{5,}\d", text):
        return True
    return False


class ConnectionHealthMonitor:
    """Periodic persisted connection health probe."""

    def __init__(
        self,
        *,
        tools: Any,
        entity_manager: Any = None,
        data_root: Any = None,
        profile: str = "",
        interval_seconds: float | None = None,
        now_fn=None,
    ) -> None:
        self.tools = tools
        self.entity_manager = entity_manager or getattr(tools, "entity_manager", None)
        self.data_root = _coerce_data_root(data_root) or _coerce_data_root(getattr(tools, "data_root", None))
        self.profile = str(profile or "")
        self.interval_seconds = _interval_seconds(interval_seconds)
        self.now_fn = now_fn or time.time
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.last_snapshot: dict[str, Any] = {}
        self.last_error = ""

    def start(self, *, run_immediately: bool = True) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, args=(run_immediately,), name="connection-health-monitor", daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def run_once(self, *, source: str = "background", profile: str = "") -> dict[str, Any]:
        probe = ConnectionHealthProbe(
            tools=self.tools,
            entity_manager=self.entity_manager,
            data_root=self.data_root,
            profile=profile or self.profile,
            now_fn=self.now_fn,
        )
        snapshot = probe.probe_all(persist=True, source=source, profile=profile or self.profile)
        self.last_snapshot = snapshot
        self.last_error = ""
        return snapshot

    def _loop(self, run_immediately: bool) -> None:
        if run_immediately:
            self._run_safe("startup")
        while not self._stop.wait(self.interval_seconds):
            self._run_safe("background")

    def _run_safe(self, source: str) -> None:
        try:
            self.run_once(source=source)
        except Exception as exc:
            self.last_error = str(exc)


def _coerce_data_root(value: Any) -> Path | None:
    if isinstance(value, Path):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text and text != ".":
            return Path(text)
    return None


def _interval_seconds(value: float | None) -> float:
    raw = value if value is not None else os.environ.get("KOAN_CONNECTION_HEALTH_INTERVAL_SECONDS")
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = 15 * 60
    return max(1.0, seconds)


def _is_release_probe(*, source: str, profile: str) -> bool:
    values = f"{source} {profile}".lower()
    return "release" in values


def _healthy_telegram_routes(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    routes = snapshot.get("routes") if isinstance(snapshot, Mapping) else None
    if not isinstance(routes, list):
        return []
    out: list[dict[str, Any]] = []
    for route in routes:
        if not isinstance(route, Mapping):
            continue
        if str(route.get("route_type") or "").strip() != "telegram":
            continue
        if str(route.get("connection_status") or "").strip() != "ok":
            continue
        out.append({
            "channel_key": str(route.get("channel_key") or ""),
            "read": str(route.get("read") or ""),
            "send": str(route.get("send") or ""),
            "verify": str(route.get("verify") or ""),
            "last_checked_at": str(route.get("last_checked_at") or ""),
            "session_status": str(route.get("session_status") or ""),
        })
    return out


def _artifact_signature(artifact: Mapping[str, Any]) -> str:
    payload = dict(artifact)
    payload.pop("signature", None)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = ["ConnectionHealthMonitor", "ConnectionHealthProbe", "TELEGRAM_LIVE_SMOKE_ARTIFACT", "utc_iso"]