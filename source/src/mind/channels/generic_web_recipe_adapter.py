"""Runtime wrapper over the generic-web recipe plugin."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .protocol import AuthState, Capabilities, ExecuteResult, FetchedEvents, SubChannel


class GenericWebRecipeAdapter:
    """Bind one loaded generic-web recipe to the ChannelRegistry contract."""

    channel_type = "generic_web"

    def __init__(
        self,
        tools_manager: Any,
        *,
        recipe_id: str,
        root_channel_key: str = "",
        default_vars: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._tools = tools_manager
        self.recipe_id = str(recipe_id or "").strip()
        self.channel_key = str(root_channel_key or f"generic_web:{self.recipe_id}").strip()
        self._default_vars = dict(default_vars or {})

    def _call(self, action: str, **kwargs) -> Dict[str, Any]:
        caller = getattr(self._tools, "call", None)
        if not callable(caller):
            return {"success": False, "error": "tools.call unavailable"}
        result = caller(
            "channel_adapter_generic_web",
            action=action,
            recipe_id=self.recipe_id,
            **kwargs,
        )
        return dict(result or {})

    def _merged_vars(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        merged = dict(self._default_vars)
        merged.setdefault("channel_key", self.channel_key)
        merged.setdefault("recipe_id", self.recipe_id)
        for key, value in dict(extra or {}).items():
            if value is None:
                continue
            merged[str(key)] = value
        return merged

    def _entity_manager(self):
        return getattr(self._tools, "entity_manager", None) or getattr(self._tools, "entity_store", None)

    def _resource_profiles(self) -> List[Dict[str, Any]]:
        entity_manager = self._entity_manager()
        if (entity_manager is None
                or not hasattr(entity_manager, "has_type")
                or not hasattr(entity_manager, "list_entries")):
            return []
        try:
            if not entity_manager.has_type("resource_profiles"):
                return []
            result = entity_manager.list_entries("resource_profiles", fields=["*"])
        except Exception:
            return []
        return list(result.get("items", []) or [])

    @staticmethod
    def _domain_from_payload(payload: Dict[str, Any]) -> str:
        for key in ("members_page_url", "page_url", "base_url"):
            raw = str(payload.get(key) or "").strip()
            if not raw:
                continue
            hostname = (urlparse(raw).hostname or "").strip().lower()
            if hostname.startswith("www."):
                hostname = hostname[4:]
            if hostname:
                return hostname
        return ""

    def _find_member_profile(self, member_ref: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        member_ref = str(member_ref or "").strip().lower()
        if not member_ref:
            return None
        domain = self._domain_from_payload(payload)
        for item in self._resource_profiles():
            data = dict(item.get("data") or {})
            item_recipe = str(data.get("recipe_id") or "").strip().lower()
            item_domain = str(data.get("domain") or "").strip().lower()
            item_member = str(data.get("member_ref") or "").strip().lower()
            if item_recipe and item_recipe != self.recipe_id.lower():
                continue
            if domain and item_domain and item_domain != domain:
                continue
            if item_member == member_ref:
                return item
        return None

    def _enrich_members(self, members: List[Dict[str, Any]], payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        enriched: List[Dict[str, Any]] = []
        for item in members:
            member = dict(item or {})
            member_ref = str(
                member.get("id") or member.get("member_ref")
                or member.get("name") or member.get("title") or ""
            ).strip()
            member["member_ref"] = member_ref
            profile = self._find_member_profile(member_ref, payload)
            if profile:
                data = dict(profile.get("data") or {})
                member["member_profile_id"] = profile.get("id")
                member["member_settings"] = dict(data.get("member_settings") or {})
                if profile.get("description"):
                    member["member_note"] = profile.get("description")
            enriched.append(member)
        return enriched

    def _upsert_member_profile(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        entity_manager = self._entity_manager()
        if (entity_manager is None
                or not hasattr(entity_manager, "add_entry")
                or not hasattr(entity_manager, "update_entry")):
            return {"success": False, "error": "entity manager unavailable"}

        member_ref = str(payload.get("user_ref") or payload.get("member_ref") or "").strip()
        if not member_ref:
            return {"success": False, "error": "user_ref is required"}

        member_action = str(payload.get("member_action") or "note").strip() or "note"
        value = payload.get("value")
        domain = self._domain_from_payload(payload)
        existing = self._find_member_profile(member_ref, payload)
        existing_data = dict((existing or {}).get("data") or {})
        settings = dict(existing_data.get("member_settings") or {})
        if value in (None, ""):
            settings.pop(member_action, None)
        else:
            settings[member_action] = value

        data = dict(existing_data)
        data.update({
            "resource_ref": self.channel_key,
            "domain": domain,
            "status": "active",
            "recipe_id": self.recipe_id,
            "member_ref": member_ref,
            "member_settings": settings,
        })
        title = str((existing or {}).get("title") or f"{member_ref} @ {self.channel_key}")
        description = str((existing or {}).get("description") or "")
        if value not in (None, ""):
            description = f"{member_action}: {value}"

        try:
            if existing:
                entry_id = existing.get("id")
                if entry_id is None:
                    raise ValueError("resource_profiles entry is missing id")
                result = entity_manager.update_entry(
                    "resource_profiles",
                    int(entry_id),
                    title=title,
                    description=description,
                    data=data,
                )
            else:
                result = entity_manager.add_entry(
                    "resource_profiles",
                    title,
                    description=description,
                    data=data,
                )
        except Exception as exc:
            return {"success": False, "error": str(exc)}

        return {
            "success": bool(result.get("success", False)),
            "member_ref": member_ref,
            "member_action": member_action,
            "member_settings": settings,
            "profile": result.get("entry") or result,
        }

    def describe_capabilities(self) -> Capabilities:
        result = self._call("status")
        caps = dict(result.get("capabilities") or {})
        extra = caps.pop("extra", {}) if isinstance(caps.get("extra"), dict) else {}
        merged = {**caps, **extra}
        return Capabilities(
            can_fetch=bool(merged.get("can_fetch", True)),
            can_send=bool(merged.get("can_send", False)),
            can_list_sub_channels=bool(merged.get("can_list_sub_channels", False)),
            needs_auth=bool(merged.get("needs_auth", False)),
            attachments=bool(merged.get("attachments", False)),
            reactions=bool(merged.get("reactions", False)),
            threads=bool(merged.get("threads", False)),
            read_markers=bool(merged.get("read_markers", True)),
            extra={
                key: value
                for key, value in merged.items()
                if key not in {
                    "can_fetch",
                    "can_send",
                    "can_list_sub_channels",
                    "needs_auth",
                    "attachments",
                    "reactions",
                    "threads",
                    "read_markers",
                }
            },
        )

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState:
        result = self._call("auth", vars=dict(credentials or {}))
        return AuthState(
            authenticated=bool(result.get("success", False)),
            reason=str(result.get("reason") or result.get("error") or ""),
            metadata={"recipe_id": self.recipe_id},
        )

    def refresh_auth(self) -> AuthState:
        result = self._call("status")
        ok = bool(result.get("recipe_loaded", False)) and bool(result.get("playwright_available", False))
        return AuthState(
            authenticated=ok,
            reason="recipe loaded" if ok else str(result.get("error") or "recipe not ready"),
            metadata={"recipe_id": self.recipe_id},
        )

    def list_sub_channels(self) -> List[SubChannel]:
        result = self._call("channels", vars=self._merged_vars())
        out: List[SubChannel] = []
        for item in result.get("channels") or []:
            if not isinstance(item, dict):
                continue
            meta = dict(item.get("metadata") or {})
            out.append(
                SubChannel(
                    key=str(item.get("key") or meta.get("key") or ""),
                    title=str(item.get("title") or meta.get("title") or item.get("key") or ""),
                    unread=int(item.get("unread", 0) or 0),
                    icon=str(item.get("icon") or ""),
                    metadata=meta,
                )
            )
        return out

    def fetch_events(self, *, cursor: str = "", limit: int = 50) -> FetchedEvents:
        result = self._call("fetch", cursor=cursor, limit=limit, vars=self._merged_vars())
        events = list(result.get("events") or [])
        return FetchedEvents(
            events=events,
            next_cursor=str(result.get("next_cursor") or cursor or ""),
            has_more=bool(result.get("has_more", len(events) >= limit and limit > 0)),
        )

    def execute(self, command: str, args: Optional[Dict[str, Any]] = None) -> ExecuteResult:
        payload = self._merged_vars(args)
        if command == "list_members":
            result = self._call("members", vars=payload)
            members = self._enrich_members(result.get("members") or result.get("result") or [], payload)
            return ExecuteResult(
                success=bool(result.get("success", False)),
                result=members,
                error=str(result.get("error") or ""),
            )

        if command == "edit_member":
            result = self._upsert_member_profile(payload)
            return ExecuteResult(
                success=bool(result.get("success", False)),
                result=result,
                error=str(result.get("error") or ""),
            )

        result = self._call("execute", command=command, args=payload)
        return ExecuteResult(
            success=bool(result.get("success", False)),
            result=result.get("result"),
            error=str(result.get("error") or ""),
        )
