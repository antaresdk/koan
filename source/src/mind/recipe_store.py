"""Хранит и генерирует рецепты выполнения capabilities для ресурсов.
Модуль управляет жизненным циклом рецептов через `RecipeStore`, обеспечивая фильтрацию и upsert записей.
Главные точки входа: `RecipeStore.find_recipe` и `RecipeStore.list_recipes`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from capability_registry import Capability
from resource_orchestrator import AccessPoint


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n"}:
        return False
    return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _slug(value: str) -> str:
    safe = []
    for char in str(value or "").lower():
        if char.isalnum():
            safe.append(char)
        elif char in {"-", "_", "."}:
            safe.append(char)
        elif char in {"@", ":", "/", "\\", " "}:
            safe.append("_")
    return "".join(safe).strip("_")


@dataclass(slots=True, frozen=True)
class Recipe:
    recipe_id: str
    title: str
    capability_id: str
    runtime_mode: str
    action_type: str = "runtime_delegate"
    resource_id: int = 0
    transport: str = ""
    client: str = ""
    start_surface: str = "unknown"
    enabled: bool = True
    steps: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def to_record(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "title": self.title,
            "capability_id": self.capability_id,
            "runtime_mode": self.runtime_mode,
            "action_type": self.action_type,
            "resource_id": self.resource_id,
            "transport": self.transport,
            "client": self.client,
            "start_surface": self.start_surface,
            "enabled": self.enabled,
            "steps": [dict(step) for step in self.steps],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "Recipe":
        data = record.get("data") if isinstance(record.get("data"), dict) else record
        steps = data.get("steps") or ()
        if isinstance(steps, list):
            steps = tuple(dict(step) if isinstance(step, Mapping) else {"type": str(step)} for step in steps)
        return cls(
            recipe_id=str(data.get("recipe_id") or record.get("title") or ""),
            title=str(data.get("title") or record.get("title") or ""),
            capability_id=str(data.get("capability_id") or ""),
            runtime_mode=str(data.get("runtime_mode") or ""),
            action_type=str(data.get("action_type") or "runtime_delegate"),
            resource_id=_as_int(data.get("resource_id"), 0),
            transport=str(data.get("transport") or ""),
            client=str(data.get("client") or ""),
            start_surface=str(data.get("start_surface") or "unknown"),
            enabled=_as_bool(data.get("enabled"), True),
            steps=tuple(steps),
            metadata=dict(data.get("metadata") or {}),
        )


class RecipeStore:
    TYPE_ID = "recipes"

    def __init__(self, entity_manager):
        self._em = entity_manager

    def list_recipes(self, *, resource: Mapping[str, Any] | None = None,
                     access_point: Mapping[str, Any] | AccessPoint | None = None,
                     capability_id: str = "") -> list[dict[str, Any]]:
        point = access_point if isinstance(access_point, AccessPoint) else AccessPoint.from_record(access_point or {})
        resource = dict(resource or {})
        defaults = self.ensure_default_recipes(resource=resource, access_point=point, capability_id=capability_id)
        if not self._em or not self._em.has_type(self.TYPE_ID):
            return [recipe.to_record() for recipe in defaults]

        items = self._em.list_entries(self.TYPE_ID, limit=500, fields=["*"]).get("items", [])
        recipes = [Recipe.from_record(item) for item in items]
        filtered = self._filter(recipes, resource=resource, access_point=point, capability_id=capability_id)
        return [recipe.to_record() for recipe in filtered]

    def find_recipe(self, *, resource: Mapping[str, Any] | None = None,
                    access_point: Mapping[str, Any] | AccessPoint | None = None,
                    capability: Capability | None = None,
                    capability_id: str = "") -> Optional[Recipe]:
        resolved_id = capability_id or (capability.capability_id if capability else "")
        point = access_point if isinstance(access_point, AccessPoint) else AccessPoint.from_record(access_point or {})
        recipes = [
            Recipe.from_record(item)
            for item in self.list_recipes(
                resource=resource,
                access_point=point,
                capability_id=resolved_id,
            )
        ]
        if not recipes:
            return None
        recipes.sort(key=lambda recipe: self._sort_key(recipe, point))
        return recipes[0]

    def ensure_default_recipes(self, *, resource: Mapping[str, Any] | None,
                               access_point: AccessPoint,
                               capability_id: str = "") -> list[Recipe]:
        defaults = [
            recipe for recipe in self._default_recipes(resource=resource or {}, access_point=access_point)
            if not capability_id or recipe.capability_id == capability_id
        ]
        if not self._em or not self._em.has_type(self.TYPE_ID):
            return defaults
        for recipe in defaults:
            self._upsert(recipe)
        return defaults

    def _filter(self, recipes: list[Recipe], *, resource: Mapping[str, Any],
                access_point: AccessPoint, capability_id: str) -> list[Recipe]:
        resource_id = _as_int(resource.get("id"), 0)
        filtered = []
        for recipe in recipes:
            if not recipe.enabled:
                continue
            if capability_id and recipe.capability_id != capability_id:
                continue
            if resource_id and recipe.resource_id not in {0, resource_id}:
                continue
            if recipe.transport and access_point.transport and recipe.transport != access_point.transport:
                continue
            if recipe.client and access_point.client and recipe.client != access_point.client:
                continue
            filtered.append(recipe)
        return filtered

    def _sort_key(self, recipe: Recipe, access_point: AccessPoint) -> tuple[int, int, int, str]:
        return (
            0 if recipe.resource_id else 1,
            0 if recipe.transport == access_point.transport else 1,
            0 if recipe.client == access_point.client else 1,
            recipe.recipe_id,
        )

    def _find_entry(self, recipe_id: str) -> Optional[dict[str, Any]]:
        if not self._em or not self._em.has_type(self.TYPE_ID):
            return None
        items = self._em.list_entries(self.TYPE_ID, limit=500, fields=["*"]).get("items", [])
        for item in items:
            data = item.get("data") or {}
            if data.get("recipe_id") == recipe_id or item.get("title") == recipe_id:
                return item
        return None

    def _upsert(self, recipe: Recipe) -> dict[str, Any]:
        existing = self._find_entry(recipe.recipe_id)
        payload = recipe.to_record()
        if existing is None:
            return self._em.add_entry(
                self.TYPE_ID,
                title=recipe.recipe_id,
                description=f"{recipe.capability_id} via {recipe.transport or 'any'}/{recipe.client or 'any'}",
                data=payload,
            )
        return self._em.update_entry(
            self.TYPE_ID,
            existing["id"],
            title=recipe.recipe_id,
            description=f"{recipe.capability_id} via {recipe.transport or 'any'}/{recipe.client or 'any'}",
            data=payload,
        )

    def _default_recipes(self, *, resource: Mapping[str, Any], access_point: AccessPoint) -> list[Recipe]:
        resource_id = _as_int(resource.get("id"), 0)
        resource_key = _slug(str(resource.get("domain") or resource_id or "resource")) or "resource"
        transport = access_point.transport or "web"
        client = access_point.client or "playwright"
        recipe_scope = f"{resource_key}:{transport}:{client}"
        resource_label = str(resource.get("label") or resource.get("domain") or "resource")
        access_point_id = access_point.access_point_id

        def _recipe(capability_id: str, runtime_mode: str, start_surface: str, steps: list[dict[str, Any]]) -> Recipe:
            recipe_id = f"recipe:{recipe_scope}:{capability_id}"
            return Recipe(
                recipe_id=recipe_id,
                title=f"{resource_label}: {capability_id}",
                capability_id=capability_id,
                runtime_mode=runtime_mode,
                resource_id=resource_id,
                transport=transport,
                client=client,
                start_surface=start_surface,
                steps=tuple(dict(step) for step in steps),
                metadata={
                    "access_point_id": access_point_id,
                    "resource_label": resource_label,
                    "source": "orchestration_default",
                },
            )

        base_recipes = [
            _recipe(
                "probe_session",
                "check",
                "unknown",
                [
                    {"type": "resolve_target"},
                    {"type": "runtime_check"},
                    {"type": "detect_surface"},
                    {"type": "sync_session_state"},
                ],
            ),
            _recipe(
                "connect_session",
                "connect",
                "login_form",
                [
                    {"type": "resolve_target"},
                    {"type": "runtime_connect"},
                    {"type": "detect_surface"},
                    {"type": "sync_session_state"},
                ],
            ),
            _recipe(
                "fetch_content",
                "fetch",
                "content_surface",
                [
                    {"type": "resolve_target"},
                    {"type": "runtime_fetch"},
                    {"type": "detect_surface"},
                    {"type": "build_observation"},
                ],
            ),
            _recipe(
                "refresh_session",
                "refresh",
                "unknown",
                [
                    {"type": "resolve_target"},
                    {"type": "runtime_check"},
                    {"type": "detect_surface"},
                    {"type": "sync_session_state"},
                ],
            ),
        ]
        return [
            *base_recipes,
            *self._business_recipes(
                resource=resource,
                access_point=access_point,
                recipe_factory=_recipe,
            ),
        ]

    def _business_recipes(self, *, resource: Mapping[str, Any], access_point: AccessPoint,
                          recipe_factory) -> list[Recipe]:
        profile = self._profile_key(resource=resource, access_point=access_point)
        if profile == "telegram":
            return self._telegram_recipes(access_point=access_point, recipe_factory=recipe_factory)
        if profile == "max":
            return self._max_recipes(access_point=access_point, recipe_factory=recipe_factory)
        if profile == "admin_site":
            return self._admin_site_recipes(recipe_factory=recipe_factory)
        if profile == "generic_web":
            return self._generic_web_recipes(recipe_factory=recipe_factory)
        if profile == "desktop_app":
            return self._desktop_app_recipes(recipe_factory=recipe_factory)
        if profile == "android_app":
            return self._android_app_recipes(recipe_factory=recipe_factory)
        return []

    def _profile_key(self, *, resource: Mapping[str, Any], access_point: AccessPoint) -> str:
        domain_blob = " ".join(
            str(part or "")
            for part in (
                resource.get("domain"),
                resource.get("credential_service"),
                resource.get("label"),
                access_point.client,
                access_point.transport,
            )
        ).lower()
        padded_domain_blob = f" {domain_blob} "
        service_type = str(resource.get("service_type") or "").lower()
        if "telegram" in domain_blob:
            return "telegram"
        if (
            service_type in {"messenger", "social"}
            and (
                "max.ru" in domain_blob
                or "ru.oneme" in domain_blob
                or " oneme " in padded_domain_blob
                or " max " in padded_domain_blob
            )
        ):
            return "max"
        if service_type == "web_service":
            if "admin" in domain_blob:
                return "admin_site"
            return "generic_web"
        if service_type in {"news", "social", "code_hosting", "other"}:
            return "generic_web"
        if access_point.transport == "web":
            return "generic_web"
        if access_point.transport == "desktop_app":
            return "desktop_app"
        if access_point.transport == "android_app":
            return "android_app"
        return ""

    def _telegram_recipes(self, *, access_point: AccessPoint, recipe_factory) -> list[Recipe]:
        bridge_mode = access_point.transport == "api" or access_point.client == "bridge"
        if bridge_mode:
            return self._telegram_bridge_recipes(recipe_factory=recipe_factory)
        if access_point.transport == "desktop_app":
            return self._telegram_desktop_recipes(recipe_factory=recipe_factory)
        if access_point.transport == "android_app":
            return self._telegram_android_recipes(recipe_factory=recipe_factory)
        return self._telegram_web_recipes(recipe_factory=recipe_factory)

    def _max_recipes(self, *, access_point: AccessPoint, recipe_factory) -> list[Recipe]:
        if access_point.transport == "desktop_app":
            return self._telegram_desktop_recipes(recipe_factory=recipe_factory)
        if access_point.transport == "android_app":
            return self._telegram_android_recipes(recipe_factory=recipe_factory)
        return []

    def _telegram_bridge_recipes(self, *, recipe_factory) -> list[Recipe]:
        return [
                recipe_factory(
                    "read_channel",
                    "fetch",
                    "chat_list",
                    [
                        {"type": "bridge_list_chats"},
                        {"type": "bridge_fetch_messages"},
                        {"type": "detect_surface", "surface": "thread_view"},
                    ],
                ),
                recipe_factory(
                    "send_message",
                    "action",
                    "thread_view",
                    [
                        {"type": "bridge_open_thread"},
                        {"type": "bridge_send_message"},
                        {"type": "detect_surface", "surface": "thread_view"},
                    ],
                ),
                recipe_factory(
                    "react_to_message",
                    "action",
                    "thread_view",
                    [
                        {"type": "bridge_open_thread"},
                        {"type": "bridge_apply_reaction"},
                        {"type": "detect_surface", "surface": "thread_view"},
                    ],
                ),
                recipe_factory(
                    "open_thread",
                    "navigate",
                    "chat_list",
                    [
                        {"type": "bridge_list_chats"},
                        {"type": "bridge_open_thread"},
                        {"type": "wait_surface", "surface": "thread_view"},
                    ],
                ),
                recipe_factory(
                    "fetch_notifications",
                    "fetch",
                    "chat_list",
                    [
                        {"type": "bridge_list_chats"},
                        {"type": "bridge_collect_unread"},
                        {"type": "detect_surface", "surface": "chat_list"},
                    ],
                ),
            ]

    def _telegram_web_recipes(self, *, recipe_factory) -> list[Recipe]:
        return [
            recipe_factory(
                "read_channel",
                "fetch",
                "chat_list",
                [
                    {"type": "ensure_surface", "surface": "chat_list"},
                    {"type": "open_thread"},
                    {"type": "collect_messages"},
                    {"type": "detect_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "send_message",
                "action",
                "thread_view",
                [
                    {"type": "ensure_surface", "surface": "thread_view"},
                    {"type": "input_message"},
                    {"type": "submit_message"},
                    {"type": "detect_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "react_to_message",
                "action",
                "thread_view",
                [
                    {"type": "ensure_surface", "surface": "thread_view"},
                    {"type": "focus_message"},
                    {"type": "open_reaction_picker"},
                    {"type": "choose_reaction"},
                ],
            ),
            recipe_factory(
                "open_thread",
                "navigate",
                "chat_list",
                [
                    {"type": "ensure_surface", "surface": "chat_list"},
                    {"type": "select_chat"},
                    {"type": "wait_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "fetch_notifications",
                "fetch",
                "chat_list",
                [
                    {"type": "ensure_surface", "surface": "chat_list"},
                    {"type": "collect_unread_badges"},
                    {"type": "collect_notifications"},
                ],
            ),
        ]

    def _admin_site_recipes(self, *, recipe_factory) -> list[Recipe]:
        return [
            recipe_factory(
                "open_dashboard",
                "navigate",
                "dashboard",
                [
                    {"type": "open_entrypoint"},
                    {"type": "wait_surface", "surface": "dashboard"},
                    {"type": "detect_surface", "surface": "dashboard"},
                ],
            ),
            recipe_factory(
                "list_users",
                "fetch",
                "users_table",
                [
                    {"type": "open_dashboard"},
                    {"type": "navigate", "path": "/users"},
                    {"type": "wait_surface", "surface": "users_table"},
                    {"type": "extract_table"},
                ],
            ),
            recipe_factory(
                "edit_user_role",
                "action",
                "users_table",
                [
                    {"type": "open_dashboard"},
                    {"type": "navigate", "path": "/users"},
                    {"type": "find_row", "by": "user_id"},
                    {"type": "click", "target": "button.edit-user"},
                    {"type": "wait_surface", "surface": "edit_user_modal"},
                    {"type": "select", "target": "select.role"},
                    {"type": "submit", "target": "button.save-user"},
                ],
            ),
            recipe_factory(
                "download_report",
                "fetch",
                "report_page",
                [
                    {"type": "open_dashboard"},
                    {"type": "navigate", "path": "/reports"},
                    {"type": "wait_surface", "surface": "report_page"},
                    {"type": "trigger_download"},
                ],
            ),
            recipe_factory(
                "publish_post",
                "action",
                "dashboard",
                [
                    {"type": "open_dashboard"},
                    {"type": "navigate", "path": "/posts/new"},
                    {"type": "fill_form"},
                    {"type": "submit", "target": "button.publish"},
                ],
            ),
        ]

    def _generic_web_recipes(self, *, recipe_factory) -> list[Recipe]:
        return [
            recipe_factory(
                "open_page",
                "navigate",
                "content_surface",
                [
                    {"type": "open_entrypoint"},
                    {"type": "wait_surface", "surface": "content_surface"},
                ],
            ),
            recipe_factory(
                "read_page",
                "fetch",
                "content_surface",
                [
                    {"type": "open_page"},
                    {"type": "capture_dom"},
                    {"type": "extract_content"},
                ],
            ),
            recipe_factory(
                "submit_form",
                "action",
                "content_surface",
                [
                    {"type": "open_page"},
                    {"type": "detect_form"},
                    {"type": "fill_known_fields"},
                    {"type": "submit_form"},
                ],
            ),
            recipe_factory(
                "list_records",
                "fetch",
                "content_surface",
                [
                    {"type": "open_page"},
                    {"type": "detect_table"},
                    {"type": "extract_rows"},
                ],
            ),
            recipe_factory(
                "fetch_updates",
                "fetch",
                "content_surface",
                [
                    {"type": "open_page"},
                    {"type": "extract_updates"},
                    {"type": "build_observation"},
                ],
            ),
        ]

    def _telegram_desktop_recipes(self, *, recipe_factory) -> list[Recipe]:
        # Declarative recipes for Telegram Desktop (ui_automation client).
        # Step executor does not yet implement ui_automation primitives, so these
        # recipes trigger the LLM navigator fallback in execute_capability,
        # which persists learned transitions + draft recipes on demand.
        return [
            recipe_factory(
                "read_channel",
                "fetch",
                "chat_list",
                [
                    {"type": "ensure_window", "surface": "chat_list"},
                    {"type": "select_chat"},
                    {"type": "collect_messages"},
                    {"type": "detect_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "send_message",
                "action",
                "thread_view",
                [
                    {"type": "ensure_window", "surface": "thread_view"},
                    {"type": "focus_input"},
                    {"type": "type_text"},
                    {"type": "press_enter"},
                ],
            ),
            recipe_factory(
                "open_thread",
                "navigate",
                "chat_list",
                [
                    {"type": "ensure_window", "surface": "chat_list"},
                    {"type": "select_chat"},
                    {"type": "wait_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "fetch_notifications",
                "fetch",
                "chat_list",
                [
                    {"type": "ensure_window", "surface": "chat_list"},
                    {"type": "collect_unread_badges"},
                    {"type": "collect_notifications"},
                ],
            ),
        ]

    def _telegram_android_recipes(self, *, recipe_factory) -> list[Recipe]:
        # Declarative recipes for Telegram Android via satellite accessibility.
        # Executed through _satellite_resource_action delegation; step-level
        # primitives fall to LLM navigator which records surface transitions.
        return [
            recipe_factory(
                "read_channel",
                "fetch",
                "chat_list",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_select_chat"},
                    {"type": "satellite_inspect_ui"},
                    {"type": "detect_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "send_message",
                "action",
                "thread_view",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_select_chat"},
                    {"type": "satellite_focus_input"},
                    {"type": "satellite_type_text"},
                    {"type": "satellite_tap_send"},
                ],
            ),
            recipe_factory(
                "open_thread",
                "navigate",
                "chat_list",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_select_chat"},
                    {"type": "wait_surface", "surface": "thread_view"},
                ],
            ),
            recipe_factory(
                "fetch_notifications",
                "fetch",
                "chat_list",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_inspect_ui"},
                    {"type": "collect_notifications"},
                ],
            ),
        ]

    def _desktop_app_recipes(self, *, recipe_factory) -> list[Recipe]:
        # Generic Windows desktop app via ui_automation client.
        return [
            recipe_factory(
                "open_window",
                "navigate",
                "main_window",
                [
                    {"type": "launch_app"},
                    {"type": "wait_surface", "surface": "main_window"},
                ],
            ),
            recipe_factory(
                "read_window",
                "fetch",
                "main_window",
                [
                    {"type": "ensure_window", "surface": "main_window"},
                    {"type": "capture_ui_tree"},
                    {"type": "build_observation"},
                ],
            ),
            recipe_factory(
                "submit_form",
                "action",
                "main_window",
                [
                    {"type": "ensure_window", "surface": "main_window"},
                    {"type": "focus_input"},
                    {"type": "type_text"},
                    {"type": "click", "target": "button.submit"},
                ],
            ),
        ]

    def _android_app_recipes(self, *, recipe_factory) -> list[Recipe]:
        # Generic Android app via satellite accessibility client.
        return [
            recipe_factory(
                "open_app",
                "navigate",
                "main_screen",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "wait_surface", "surface": "main_screen"},
                ],
            ),
            recipe_factory(
                "read_screen",
                "fetch",
                "main_screen",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_inspect_ui"},
                    {"type": "build_observation"},
                ],
            ),
            recipe_factory(
                "capture_screenshot",
                "fetch",
                "main_screen",
                [
                    {"type": "satellite_launch_app"},
                    {"type": "satellite_screenshot"},
                    {"type": "build_observation"},
                ],
            ),
        ]