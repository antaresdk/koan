"""Telegram adapter wrapper over the existing telegram_monitor tool.

This keeps Telegram integration on top of the already working base plugin
instead of duplicating Telethon session handling in a second place.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from runtime_scope import call_through_runtime_probe

from .protocol import (
    AuthState,
    Capabilities,
    ChannelAdapterMixin,
    ExecuteResult,
    FetchedEvents,
    SubChannel,
)


def _slug(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9_@+-]+", "_", text)
    return text.strip("_") or "chat"


def _identity_sighting_hints(row: Dict[str, Any], *, chat_ref: Any, title: str) -> List[Dict[str, Any]]:
    hints: List[Dict[str, Any]] = []
    recipient = str(chat_ref or "").strip()
    if recipient:
        hints.append({
            "role_hint": "recipient",
            "identifier_type": "telegram_peer",
            "raw_value": recipient,
            "value_kind": "handle",
            "confidence": 0.75,
        })
    display_name = str(row.get("display_name") or row.get("name") or title or "").strip()
    if display_name and display_name != recipient:
        hints.append({
            "role_hint": "display_name",
            "identifier_type": "display_name",
            "raw_value": display_name,
            "value_kind": "name",
            "confidence": 0.55,
        })
    sender = str(row.get("last_sender") or row.get("sender") or "").strip()
    if sender:
        hints.append({
            "role_hint": "sender",
            "identifier_type": "telegram_peer" if sender.startswith("@") or sender.lstrip("-").isdigit() else "display_name",
            "raw_value": sender,
            "value_kind": "handle" if sender.startswith("@") or sender.lstrip("-").isdigit() else "name",
            "confidence": 0.6,
        })
    return hints


class TelegramMonitorAdapter(ChannelAdapterMixin):
    """Adapter that proxies Telegram operations to the telegram_monitor tool."""

    channel_type = "telegram"

    def __init__(
        self,
        tools_manager: Any,
        *,
        root_channel_key: str = "telegram:primary",
        default_channel_key: str = "",
        default_chat_ref: Any = None,
    ) -> None:
        self._tools = tools_manager
        self._root_channel_key = root_channel_key
        self._default_channel_key = str(default_channel_key or "").strip()
        self._default_chat_ref = default_chat_ref

    @property
    def channel_key(self) -> str:
        return self._root_channel_key

    def _call(self, **kwargs: Any) -> Dict[str, Any]:
        """Dispatch ``telegram_monitor`` from inside a runtime probe scope.

        Phase 4 slice 4b: the underlying plugin is classified as
        ``internal/raw_executor``. Once ``graph_internal_only_enforced`` flips
        on, only callers that declare a runtime/gateway scope may reach it.
        This adapter is a legitimate runtime executor, so it always wraps the
        dispatch in :func:`runtime_scope.runtime_probe_scope` to make that
        explicit and consistent across every call site.
        """
        return call_through_runtime_probe(self._tools, "telegram_monitor", **kwargs)

    def describe_capabilities(self) -> Capabilities:
        return Capabilities(
            can_fetch=True,
            can_send=True,
            can_list_sub_channels=True,
            needs_auth=True,
            threads=True,
            read_markers=False,
            extra={"transport": "telegram_monitor"},
        )

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState:
        code = str(credentials.get("code") or credentials.get("phone_code") or "").strip()
        password = str(credentials.get("password") or credentials.get("two_factor_password") or "").strip()
        if code:
            result = self._call(action="verify", code=code, password=password)
            if result.get("success"):
                return AuthState(authenticated=True, reason="ok", metadata={"user": result.get("user", "")})
            if result.get("needs_2fa"):
                return AuthState(authenticated=False, reason="needs_2fa", metadata={"needs_2fa": True})
            return AuthState(authenticated=False, reason=result.get("error") or "verify failed")

        status = self.refresh_auth()
        if status.authenticated:
            return status

        api_id = str(credentials.get("api_id") or "").strip()
        api_hash = str(credentials.get("api_hash") or "").strip()
        phone = str(credentials.get("phone") or "").strip()
        if not (api_id and api_hash and phone):
            return AuthState(authenticated=False, reason="telegram_monitor not connected")

        result = self._call(
            action="connect",
            api_id=api_id,
            api_hash=api_hash,
            phone=phone,
            password=password,
        )
        if result.get("success") and result.get("authorized"):
            return AuthState(authenticated=True, reason="ok", metadata={"user": result.get("user", "")})
        if result.get("success") and result.get("needs_code"):
            return AuthState(authenticated=False, reason="needs_code", metadata={"phone": phone})
        return AuthState(authenticated=False, reason=result.get("error") or "connect failed")

    def refresh_auth(self) -> AuthState:
        result = self._call(action="status")
        if result.get("success") and result.get("connected"):
            return AuthState(authenticated=True, reason="ok", metadata={"user": result.get("user", "")})
        return AuthState(authenticated=False, reason=result.get("error") or "not connected")

    def list_sub_channels(self) -> List[SubChannel]:
        result = self._call(action="chats", limit=100)
        if not result.get("success"):
            return []

        out: List[SubChannel] = []
        for row in result.get("chats", []) or []:
            chat_type = str(row.get("type") or "").lower()
            is_megagroup = bool(row.get("megagroup", False))
            is_broadcast = bool(row.get("broadcast", False))
            username = row.get("username")
            chat_ref = username or row.get("id")
            sub_key = f"{self.channel_key}:{_slug(username or row.get('id') or row.get('name'))}"
            title = str(row.get("name") or chat_ref or sub_key)
            if chat_type == "channel":
                kind = "group" if is_megagroup and not is_broadcast else "channel"
            elif chat_type == "chat":
                kind = "group"
            else:
                kind = "dm"
            out.append(SubChannel(
                key=sub_key,
                title=title,
                unread=int(row.get("unread", 0) or 0),
                icon="📢" if kind == "channel" else "👥" if kind == "group" else "💬",
                metadata={
                    "chat_ref": chat_ref,
                    "kind": kind,
                    "chat_type": chat_type,
                    "username": username,
                    "chat_id": row.get("id"),
                    "megagroup": is_megagroup,
                    "broadcast": is_broadcast,
                    "pinned": bool(row.get("pinned", False)),
                    "last_message": row.get("last_message") or "",
                    "last_message_at": float(row.get("last_message_at", 0) or 0.0),
                    "last_message_date": row.get("last_message_date") or "",
                    "last_sender": row.get("last_sender") or "",
                    "identity_sightings": _identity_sighting_hints(row, chat_ref=chat_ref, title=title),
                    "capabilities": {
                        "can_send": True,
                        "can_reply": True,
                    },
                },
            ))
        return out

    def fetch_events(self, *, cursor: str = "", limit: int = 50) -> FetchedEvents:
        return FetchedEvents(events=[], next_cursor=cursor or "", has_more=False)

    def list_messages(self, *, limit: int = 50, before_id: int = 0) -> List[Dict[str, Any]]:
        chat_ref = self._default_chat_ref or self._resolve_chat_ref({"channel_key": self._default_channel_key})
        if not chat_ref:
            return []

        read_limit = max(int(limit or 0), 1)
        if before_id:
            read_limit = max(read_limit * 2, 100)

        result = self._call(
            action="read",
            chat=chat_ref,
            limit=read_limit,
        )
        if not result.get("success"):
            error = str(result.get("error") or "telegram read failed")
            return [
                {
                    "id": 0,
                    "title": error,
                    "description": error,
                    "created_at": "",
                    "data": {
                        "channel_key": self._default_channel_key or self.channel_key,
                        "direction": "sys",
                        "sender": "system",
                        "external_id": "",
                        "read": True,
                        "attachments": [],
                        "received_at": 0.0,
                    },
                }
            ]

        projected: List[Dict[str, Any]] = []
        for row in result.get("messages", []) or []:
            msg_id = int(row.get("id", 0) or 0)
            if before_id and msg_id >= int(before_id):
                continue
            text = str(row.get("text") or "")
            is_out = bool(row.get("out"))
            sender = str(row.get("sender") or ("You" if is_out else "telegram"))
            received_at = 0.0
            date_raw = row.get("date")
            if isinstance(date_raw, str) and date_raw:
                try:
                    from datetime import datetime

                    received_at = datetime.fromisoformat(date_raw).timestamp()
                except ValueError:
                    received_at = 0.0
            media = str(row.get("media") or "").strip()
            attachments = list(row.get("attachments") or [])
            if not attachments and media:
                attachments = [{"type": media}]
            projected.append(
                {
                    "id": msg_id,
                    "title": text.splitlines()[0][:120] if text else sender,
                    "description": text,
                    "created_at": str(date_raw or ""),
                    "data": {
                        "channel_key": self._default_channel_key or self.channel_key,
                        "direction": "out" if is_out else "in",
                        "sender": sender,
                        "external_id": str(msg_id) if msg_id else "",
                        "read": True,
                        "attachments": attachments,
                        "received_at": received_at,
                        "reply_to": row.get("reply_to") or None,
                        "is_forwarded": bool(row.get("is_forwarded")),
                        "media": media,
                        "edited_at": str(row.get("edit_date") or ""),
                        "views": int(row.get("views", 0) or 0),
                    },
                }
            )

        if limit and len(projected) > limit:
            projected = projected[-limit:]
        return projected

    def execute(self, command: str, args: Optional[Dict[str, Any]] = None) -> ExecuteResult:
        args = dict(args or {})
        chat_ref = self._resolve_chat_ref(args)
        if command in {"send", "reply"}:
            text = str(args.get("text") or args.get("body") or "").strip()
            if not chat_ref:
                return ExecuteResult(success=False, error="chat_ref not resolved")
            if not text:
                return ExecuteResult(success=False, error="text required")
            result = self._call(action="send", chat=chat_ref, message=text)
            return ExecuteResult(success=bool(result.get("success")), result=result, error=result.get("error", ""))
        if command in {"read", "fetch"}:
            if not chat_ref:
                return ExecuteResult(success=False, error="chat_ref not resolved")
            result = self._call(
                action="read", chat=chat_ref,
                limit=int(args.get("limit", 20) or 20))
            return ExecuteResult(success=bool(result.get("success")), result=result, error=result.get("error", ""))
        if command == "list_members":
            return ExecuteResult(success=False, error="telegram_monitor does not expose member listing yet")
        if command in {"delete", "pin", "archive"}:
            return ExecuteResult(success=False,
                                 error=f"command '{command}' not implemented for telegram_monitor adapter")
        return ExecuteResult(success=False, error=f"unsupported command: {command}")

    def _resolve_chat_ref(self, args: Dict[str, Any]) -> Any:
        direct = args.get("chat") or args.get("chat_ref")
        if direct:
            return direct
        channel_key = str(args.get("channel_key") or "").strip()
        if not channel_key:
            return None
        store = getattr(self._tools, "channel_store", None)
        getter = getattr(store, "get_subchannel", None)
        if not callable(getter):
            return None
        item = getter(channel_key)
        data = (item or {}).get("data", {}) or {}
        metadata = data.get("metadata", {}) or {}
        direct = metadata.get("chat_ref") or metadata.get("username") or metadata.get("chat_id")
        if direct:
            return direct
        pii_ref = str(metadata.get("route_pii_ref") or metadata.get("pii_ref") or "").strip()
        getter = getattr(getattr(self._tools, "pii_store", None), "get", None)
        if pii_ref and callable(getter):
            try:
                raw = getter(pii_ref)
            except Exception:
                raw = None
            if raw:
                return raw
        if channel_key.startswith(f"{self.channel_key}:"):
            return channel_key[len(self.channel_key) + 1:]
        return None
