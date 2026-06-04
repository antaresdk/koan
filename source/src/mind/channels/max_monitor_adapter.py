"""Adapter wrapper over the relay-backed max_monitor tool."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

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
    text = re.sub(r"[^\w@+-]+", "_", text)
    return text.strip("_") or "chat"


_DISABLED_REASON = "disabled"
_DISABLED_ERROR = "MAX adapter is temporarily disabled"
_DISABLED_HINT = "MAX data collection is disabled at the adapter boundary."


class MaxMonitorAdapter(ChannelAdapterMixin):
    """Adapter that exposes MAX chats via max_monitor."""

    channel_type = "max"

    def __init__(
        self,
        tools_manager: Any,
        *,
        root_channel_key: str = "max:primary",
        default_channel_key: str = "",
        default_chat_ref: str = "",
        default_metadata: Optional[Dict[str, Any]] = None,
        enabled: bool = False,
    ) -> None:
        self._tools = tools_manager
        self._root_channel_key = root_channel_key
        self._default_channel_key = str(default_channel_key or "").strip()
        self._default_chat_ref = str(default_chat_ref or "").strip()
        self._default_metadata = dict(default_metadata or {})
        self._enabled = bool(enabled)

    @property
    def channel_key(self) -> str:
        return self._root_channel_key

    def _stored_root_metadata(self) -> Dict[str, Any]:
        store = getattr(self._tools, "channel_store", None)
        getter = getattr(store, "get_channel", None)
        if not callable(getter):
            return {}
        item = getter(self.channel_key)
        data = (item or {}).get("data", {}) or {}
        return dict(data.get("metadata") or {})

    def _preferred_target_device_id(self, metadata: Optional[Dict[str, Any]] = None) -> str:
        candidates: List[str] = []

        for source in (metadata or {}, self._default_metadata, self._stored_root_metadata()):
            device_id = str(source.get("target_device_id") or source.get("device_id") or "").strip()
            if device_id:
                candidates.append(device_id)

        store = getattr(self._tools, "channel_store", None)
        lister = getattr(store, "list_subchannels", None)
        if callable(lister):
            for item in lister(parent_channel_key=self.channel_key, limit=8) or []:
                data = (item or {}).get("data", {}) or {}
                sub_meta = dict(data.get("metadata") or {})
                device_id = str(sub_meta.get("target_device_id") or sub_meta.get("device_id") or "").strip()
                if device_id:
                    candidates.append(device_id)

        return candidates[0] if candidates else ""

    def _monitor_kwargs(self, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        target_device_id = self._preferred_target_device_id(metadata)
        if target_device_id:
            payload["target_device_id"] = target_device_id
        return payload

    def _diagnostic_metadata(self, result: Dict[str, Any]) -> Dict[str, Any]:
        reason = str(result.get("reason") or "").strip()
        title = "MAX unavailable"
        if reason == _DISABLED_REASON:
            title = "MAX disabled"
        elif reason == "accessibility_unavailable":
            title = "MAX needs Accessibility"
        elif reason == "accessibility_offline":
            title = "Satellite Accessibility offline"
        return {
            "chat_ref": "",
            "kind": "system",
            "title": title,
            "system_notice": str(result.get("error") or "MAX is unavailable"),
            "hint": str(result.get("hint") or ""),
            "reason": reason,
            "guarded": bool(result.get("guarded", False)),
            "recoverable": bool(result.get("recoverable", False)),
            "device_id": str(result.get("device_id") or ""),
            "device_name": str(result.get("device_name") or ""),
            "capabilities": {"can_send": False, "can_reply": False},
        }

    def _disabled_result(self) -> Dict[str, Any]:
        return {
            "success": False,
            "error": _DISABLED_ERROR,
            "hint": _DISABLED_HINT,
            "reason": _DISABLED_REASON,
            "guarded": False,
            "recoverable": False,
        }

    def _disabled_metadata(self) -> Dict[str, Any]:
        return self._diagnostic_metadata(self._disabled_result())

    def _diagnostic_subchannel(self, result: Dict[str, Any]) -> SubChannel:
        metadata = self._diagnostic_metadata(result)
        return SubChannel(
            key=f"{self.channel_key}:__status__",
            title=str(metadata.get("title") or "MAX unavailable"),
            unread=0,
            icon="⚠️",
            metadata=metadata,
        )

    def _diagnostic_text(self, metadata: Dict[str, Any]) -> str:
        lines = [str(metadata.get("system_notice") or "MAX is unavailable").strip()]
        hint = str(metadata.get("hint") or "").strip()
        if hint:
            lines.append(hint)
        return "\n\n".join(line for line in lines if line)

    def _diagnostic_messages(self, metadata: Dict[str, Any], *, channel_key: str) -> List[Dict[str, Any]]:
        description = self._diagnostic_text(metadata)
        title = str(metadata.get("title") or "MAX unavailable")
        return [
            {
                "id": 0,
                "title": title,
                "description": description,
                "created_at": "",
                "data": {
                    "channel_key": channel_key,
                    "direction": "sys",
                    "sender": "system",
                    "external_id": "",
                    "read": True,
                    "attachments": [],
                    "received_at": 0.0,
                    "guarded": bool(metadata.get("guarded", False)),
                    "reason": str(metadata.get("reason") or ""),
                    "hint": str(metadata.get("hint") or ""),
                },
            }
        ]

    def describe_capabilities(self) -> Capabilities:
        if not self._enabled:
            return Capabilities(
                can_fetch=False,
                can_send=False,
                can_list_sub_channels=False,
                needs_auth=False,
                threads=False,
                read_markers=False,
                extra={"transport": "max_monitor", "disabled": True},
            )
        return Capabilities(
            can_fetch=True,
            can_send=True,
            can_list_sub_channels=True,
            needs_auth=True,
            threads=True,
            read_markers=False,
            extra={"transport": "max_monitor"},
        )

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState:
        return self.refresh_auth()

    def refresh_auth(self) -> AuthState:
        if not self._enabled:
            return AuthState(authenticated=False, reason=_DISABLED_ERROR, metadata={"disabled": True})
        result = self._tools.call("max_monitor", action="status", **self._monitor_kwargs())
        if result.get("success") and result.get("connected"):
            return AuthState(
                authenticated=True,
                reason="ok",
                metadata={
                    "device_id": result.get("device_id") or "",
                    "device_name": result.get("device_name") or "",
                },
            )
        return AuthState(authenticated=False, reason=str(result.get("error") or "max_monitor not connected"))

    def list_sub_channels(self) -> List[SubChannel]:
        if not self._enabled:
            return [self._diagnostic_subchannel(self._disabled_result())]
        result = self._tools.call("max_monitor", action="chats", limit=100, **self._monitor_kwargs())
        if not result.get("success"):
            return [self._diagnostic_subchannel(result)]
        out: List[SubChannel] = []
        for row in result.get("chats", []) or []:
            title = str(row.get("title") or row.get("chat_ref") or "").strip()
            if not title:
                continue
            kind = str(row.get("kind") or "chat")
            sub_key = f"{self.channel_key}:{_slug(row.get('chat_ref') or title)}"
            out.append(
                SubChannel(
                    key=sub_key,
                    title=title,
                    unread=int(row.get("unread", 0) or 0),
                    icon="📢" if kind == "channel" else "👥" if kind == "group" else "💬",
                    metadata={
                        "chat_ref": str(row.get("chat_ref") or title),
                        "kind": kind,
                        "last_message": str(row.get("last_message") or ""),
                        "last_message_at": float(row.get("last_message_at", 0) or 0.0),
                        "node_resource_id": str(row.get("node_resource_id") or ""),
                        "chat_bounds": str(row.get("chat_bounds") or ""),
                        "pinned": bool(row.get("pinned", False)),
                        "device_id": str(result.get("device_id") or ""),
                        "device_name": str(result.get("device_name") or ""),
                        "capabilities": {"can_send": True, "can_reply": True},
                    },
                )
            )
        return out

    def fetch_events(self, *, cursor: str = "", limit: int = 50) -> FetchedEvents:
        return FetchedEvents(events=[], next_cursor=cursor or "", has_more=False)

    def list_messages(self, *, limit: int = 50, before_id: int = 0) -> List[Dict[str, Any]]:
        if not self._enabled:
            channel_key = self._default_channel_key or self.channel_key
            return self._diagnostic_messages(self._disabled_metadata(), channel_key=channel_key)
        chat_ref, metadata = self._resolve_chat_context({"channel_key": self._default_channel_key})
        channel_key = self._default_channel_key or self.channel_key
        if self._default_chat_ref:
            chat_ref = self._default_chat_ref
        if metadata.get("kind") == "system" and metadata.get("system_notice"):
            return self._diagnostic_messages(metadata, channel_key=channel_key)
        if not chat_ref:
            status = self._tools.call("max_monitor", action="chats", limit=100)
            if not status.get("success"):
                return self._diagnostic_messages(self._diagnostic_metadata(status), channel_key=channel_key)
            return []
        result = self._tools.call(
            "max_monitor",
            action="read",
            chat=chat_ref,
            limit=max(int(limit or 0), 1),
            **self._command_metadata(metadata),
        )
        if not result.get("success"):
            error = str(result.get("error") or "MAX read failed")
            return [
                {
                    "id": 0,
                    "title": error,
                    "description": error,
                    "created_at": "",
                    "data": {
                        "channel_key": channel_key,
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
            direction = str(row.get("direction") or "in")
            time_text = str(row.get("time") or "")
            projected.append(
                {
                    "id": msg_id,
                    "title": text.splitlines()[0][:120] if text else str(row.get("sender") or chat_ref),
                    "description": text,
                    "created_at": time_text,
                    "data": {
                        "channel_key": self._default_channel_key or self.channel_key,
                        "direction": direction,
                        "sender": str(row.get("sender") or ("You" if direction == "out" else chat_ref)),
                        "external_id": str(msg_id) if msg_id else "",
                        "read": True,
                        "attachments": [],
                        "received_at": float(msg_id),
                        "time": time_text,
                    },
                }
            )
        if limit and len(projected) > limit:
            projected = projected[-limit:]
        return projected

    def execute(self, command: str, args: Optional[Dict[str, Any]] = None) -> ExecuteResult:
        args = dict(args or {})
        if not self._enabled:
            return ExecuteResult(success=False, error=self._diagnostic_text(self._disabled_metadata()))
        chat_ref, metadata = self._resolve_chat_context(args)
        metadata.update(self._default_metadata)
        if metadata.get("kind") == "system" and metadata.get("system_notice"):
            return ExecuteResult(success=False, error=self._diagnostic_text(metadata))
        if command in {"send", "reply"}:
            text = str(args.get("text") or args.get("body") or "").strip()
            if not chat_ref:
                return ExecuteResult(success=False, error="chat_ref not resolved")
            if not text:
                return ExecuteResult(success=False, error="text required")
            result = self._tools.call(
                "max_monitor",
                action="send",
                chat=chat_ref,
                message=text,
                **self._command_metadata(metadata),
            )
            return ExecuteResult(success=bool(result.get("success")), result=result, error=str(result.get("error") or ""))
        if command in {"read", "fetch"}:
            if not chat_ref:
                return ExecuteResult(success=False, error="chat_ref not resolved")
            result = self._tools.call(
                "max_monitor",
                action="read",
                chat=chat_ref,
                limit=int(args.get("limit", 20) or 20),
                **self._command_metadata(metadata),
            )
            return ExecuteResult(success=bool(result.get("success")), result=result, error=str(result.get("error") or ""))
        return ExecuteResult(success=False, error=f"unsupported command: {command}")

    def _resolve_chat_context(self, args: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        direct = str(args.get("chat") or args.get("chat_ref") or "").strip()
        if direct:
            return direct, dict(self._default_metadata)
        channel_key = str(args.get("channel_key") or self._default_channel_key or "").strip()
        if not channel_key:
            return self._default_chat_ref, dict(self._default_metadata)
        store = getattr(self._tools, "channel_store", None)
        getter = getattr(store, "get_subchannel", None)
        if not callable(getter):
            return self._default_chat_ref, dict(self._default_metadata)
        item = getter(channel_key)
        data = (item or {}).get("data", {}) or {}
        metadata = dict(data.get("metadata") or {})
        return str(metadata.get("chat_ref") or metadata.get("title") or "").strip(), metadata

    def _command_metadata(self, metadata: Dict[str, Any]) -> Dict[str, Any]:
        payload = self._monitor_kwargs(metadata)
        resource_id = str(metadata.get("node_resource_id") or "").strip()
        bounds = str(metadata.get("chat_bounds") or "").strip()
        if resource_id:
            payload["node_resource_id"] = resource_id
        if bounds:
            payload["chat_bounds"] = bounds
        return payload