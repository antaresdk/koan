"""Статический реестр встроенных оркестрационных возможностей для resource runtime.
Определяет неизменяемые структуры `CapabilitySpec` и `Capability` с метаданными и recovery policy.
Главная точка входа — класс `CapabilityRegistry`, предоставляющий предопределенные наборы capabilities.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


# Domain-level recovery policy defaults. Используется как fallback при сборке
# финальной recovery policy для capability (см. resource_recovery.merge_recovery_policy).
# Capability metadata может задать собственный recovery_policy override.
_DOMAIN_RECOVERY_POLICY_DEFAULTS: dict[str, dict[str, Any]] = {
    "generic_web": {
        "allowed_modalities": ["dom", "visual"],
        "recoverable_blockers": ["blocking_overlay", "transient_challenge"],
        "overlay_retry_limit": 2,
        "resume_strategy": "resume_same_step",
        "switch_access_point_after_failures": 3,
    },
    "admin_site": {
        "allowed_modalities": ["dom", "visual"],
        "recoverable_blockers": ["blocking_overlay"],
        "overlay_retry_limit": 2,
        "resume_strategy": "resume_same_step",
        "switch_access_point_after_failures": 3,
    },
    "telegram": {
        "allowed_modalities": ["dom"],
        "recoverable_blockers": ["blocking_overlay"],
        "overlay_retry_limit": 1,
        "resume_strategy": "resume_same_step",
        "switch_access_point_after_failures": 2,
    },
}


@dataclass(slots=True, frozen=True)
class CapabilitySpec:
    capability_id: str
    accepted_target_types: tuple[str, ...]
    packet_schema: str
    owner_module: str
    side_effects: bool
    requires_approval: bool
    fallback_routes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not str(self.capability_id or "").strip():
            raise ValueError("capability_id is required")
        if not self.accepted_target_types:
            raise ValueError("accepted_target_types must not be empty")
        if not str(self.packet_schema or "").startswith("context_packet."):
            raise ValueError("packet_schema must be a context_packet schema")
        if not str(self.owner_module or "").strip():
            raise ValueError("owner_module is required")

    def to_record(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "accepted_target_types": list(self.accepted_target_types),
            "packet_schema": self.packet_schema,
            "owner_module": self.owner_module,
            "side_effects": self.side_effects,
            "requires_approval": self.requires_approval,
            "fallback_routes": list(self.fallback_routes),
        }


@dataclass(slots=True, frozen=True)
class Capability:
    capability_id: str
    title: str
    description: str
    runtime_mode: str
    goal_aliases: tuple[str, ...] = ()
    requires_auth: bool = True
    output_kind: str = "resource_result"
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    def to_record(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "title": self.title,
            "description": self.description,
            "runtime_mode": self.runtime_mode,
            "goal_aliases": list(self.goal_aliases),
            "requires_auth": self.requires_auth,
            "output_kind": self.output_kind,
            "metadata": dict(self.metadata),
        }


class CapabilityRegistry:
    """Builtin orchestration capabilities for current resource runtime."""

    _KERNEL_SPECS = {
        "person_status": CapabilitySpec(
            capability_id="person_status",
            accepted_target_types=("person",),
            packet_schema="context_packet.person_status.v1",
            owner_module="mvp_runtime",
            side_effects=False,
            requires_approval=False,
            fallback_routes=("person_read_model", "context_packet_renderer"),
        ),
        "check_email": CapabilitySpec(
            capability_id="check_email",
            accepted_target_types=("mailbox",),
            packet_schema="context_packet.check_email.v1",
            owner_module="mvp_runtime",
            side_effects=False,
            requires_approval=False,
            fallback_routes=("mailbox_channel", "resource_connector", "browser_mailbox"),
        ),
        "user_location": CapabilitySpec(
            capability_id="user_location",
            accepted_target_types=("device",),
            packet_schema="context_packet.user_location.v1",
            owner_module="mvp_runtime",
            side_effects=False,
            requires_approval=False,
            fallback_routes=("resource_graph_view", "user_location_view", "activity_snapshot"),
        ),
        "add_email_channel": CapabilitySpec(
            capability_id="add_email_channel",
            accepted_target_types=("mailbox",),
            packet_schema="context_packet.add_email_channel.v1",
            owner_module="mvp_runtime",
            side_effects=True,
            requires_approval=False,
            fallback_routes=("credential_store", "channel_manage", "email_adapter"),
        ),
        "read_channel": CapabilitySpec(
            capability_id="read_channel",
            accepted_target_types=("channel",),
            packet_schema="context_packet.read_channel.v1",
            owner_module="mvp_runtime",
            side_effects=False,
            requires_approval=False,
            fallback_routes=("channel_read", "channel_history"),
        ),
        "send_message": CapabilitySpec(
            capability_id="send_message",
            accepted_target_types=("channel",),
            packet_schema="context_packet.send_message.v1",
            owner_module="mvp_runtime",
            side_effects=True,
            requires_approval=True,
            fallback_routes=("user_requests", "channel_send"),
        ),
    }

    _KERNEL_CAPABILITIES = tuple(
        Capability(
            capability_id=spec.capability_id,
            title=spec.capability_id.replace("_", " ").title(),
            description=f"MVP kernel capability returning {spec.packet_schema}.",
            runtime_mode="kernel",
            goal_aliases=(spec.capability_id,),
            requires_auth=spec.capability_id in {"check_email", "add_email_channel"},
            output_kind="context_packet",
            metadata={"spec": spec.to_record()},
        )
        for spec in _KERNEL_SPECS.values()
    )

    _BY_OPERATION = {
        "check": Capability(
            capability_id="probe_session",
            title="Probe Session",
            description="Проверить access point, определить login state и доступность content surface.",
            runtime_mode="check",
            goal_aliases=("check_resource", "session_check", "probe_session"),
        ),
        "connect": Capability(
            capability_id="connect_session",
            title="Connect Session",
            description="Выполнить login/connect flow для access point.",
            runtime_mode="connect",
            goal_aliases=("resource_connect", "login", "connect_session"),
            metadata={
                "success_probes": {
                    "submit": {
                        "expected_url_change": False,
                        "expected_session_state": "logged_in",
                    },
                    "submit_form": {
                        "expected_url_change": False,
                        "expected_session_state": "logged_in",
                    },
                },
            },
        ),
        "fetch": Capability(
            capability_id="fetch_content",
            title="Fetch Content",
            description="Прочитать контент ресурса через текущий access point.",
            runtime_mode="fetch",
            goal_aliases=("resource_fetch", "read_inbox", "read_feed", "fetch_content"),
        ),
        "refresh": Capability(
            capability_id="refresh_session",
            title="Refresh Session",
            description="Обновить cached session state и proof для выбранного access point.",
            runtime_mode="refresh",
            goal_aliases=("refresh_session_state", "refresh_session"),
        ),
    }

    _PROFILE_CAPABILITIES = {
        "telegram": (
            Capability(
                capability_id="read_channel",
                title="Read Channel",
                description="Прочитать сообщения и состояние канала/чата Telegram.",
                runtime_mode="fetch",
                goal_aliases=("read_channel", "read_chat", "read_messages", "open_chat"),
                output_kind="message_list",
                metadata={"profile": "telegram"},
            ),
            Capability(
                capability_id="send_message",
                title="Send Message",
                description="Отправить сообщение в чат или канал Telegram.",
                runtime_mode="action",
                goal_aliases=("send_message", "reply_message", "post_message"),
                output_kind="message_sent",
                metadata={
                    "profile": "telegram",
                    "success_probes": {
                        "submit": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "submit_form": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                    },
                },
            ),
            Capability(
                capability_id="react_to_message",
                title="React To Message",
                description="Поставить реакцию на сообщение Telegram.",
                runtime_mode="action",
                goal_aliases=("react_to_message", "set_reaction", "react"),
                output_kind="reaction_applied",
                metadata={
                    "profile": "telegram",
                    "success_probes": {
                        "click": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                    },
                },
            ),
            Capability(
                capability_id="open_thread",
                title="Open Thread",
                description="Открыть конкретный чат/тред Telegram перед чтением или отправкой.",
                runtime_mode="navigate",
                goal_aliases=("open_thread", "open_chat", "open_dialog"),
                output_kind="thread_view",
                metadata={"profile": "telegram"},
            ),
            Capability(
                capability_id="fetch_notifications",
                title="Fetch Notifications",
                description="Получить непрочитанные чаты и уведомления Telegram.",
                runtime_mode="fetch",
                goal_aliases=("fetch_notifications", "read_notifications", "check_unread"),
                output_kind="notification_list",
                metadata={"profile": "telegram"},
            ),
        ),
        "admin_site": (
            Capability(
                capability_id="open_dashboard",
                title="Open Dashboard",
                description="Открыть админ-дашборд и подтвердить доступ к рабочей панели.",
                runtime_mode="navigate",
                goal_aliases=("open_dashboard", "open_admin", "go_dashboard"),
                output_kind="dashboard_view",
                metadata={
                    "profile": "admin_site",
                    "success_probes": {
                        "open_dashboard": {
                            "expected_surface_labels": ["workspace", "content_surface"],
                            "expected_session_state": "logged_in",
                        },
                    },
                },
            ),
            Capability(
                capability_id="list_users",
                title="List Users",
                description="Открыть таблицу пользователей и извлечь список учёток.",
                runtime_mode="fetch",
                goal_aliases=("list_users", "read_users", "fetch_users"),
                output_kind="table_rows",
                metadata={"profile": "admin_site"},
            ),
            Capability(
                capability_id="edit_user_role",
                title="Edit User Role",
                description="Изменить роль пользователя в админке.",
                runtime_mode="action",
                goal_aliases=("edit_user_role", "set_user_role", "change_role"),
                output_kind="mutation_result",
                metadata={
                    "profile": "admin_site",
                    "success_probes": {
                        "submit": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "submit_form": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "select": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                    },
                },
            ),
            Capability(
                capability_id="download_report",
                title="Download Report",
                description="Открыть отчёты и скачать выбранный файл.",
                runtime_mode="fetch",
                goal_aliases=("download_report", "export_report", "fetch_report"),
                output_kind="download_result",
                metadata={"profile": "admin_site"},
            ),
            Capability(
                capability_id="publish_post",
                title="Publish Post",
                description="Опубликовать запись или страницу из админ-интерфейса.",
                runtime_mode="action",
                goal_aliases=("publish_post", "publish_page", "create_post"),
                output_kind="publish_result",
                metadata={
                    "profile": "admin_site",
                    "success_probes": {
                        "submit": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "submit_form": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "click": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                    },
                },
            ),
        ),
        "generic_web": (
            Capability(
                capability_id="open_page",
                title="Open Page",
                description="Открыть entrypoint generic web resource и подтвердить content surface.",
                runtime_mode="navigate",
                goal_aliases=("open_page", "open_site", "navigate_page"),
                output_kind="page_view",
                metadata={
                    "profile": "generic_web",
                    "success_probes": {
                        "open_page": {
                            "expected_surface_labels": ["workspace", "content_surface"],
                        },
                    },
                },
            ),
            Capability(
                capability_id="read_page",
                title="Read Page",
                description="Прочитать structured content generic web resource.",
                runtime_mode="fetch",
                goal_aliases=("read_page", "fetch_page", "inspect_page"),
                output_kind="page_content",
                metadata={"profile": "generic_web"},
            ),
            Capability(
                capability_id="submit_form",
                title="Submit Form",
                description="Заполнить и отправить форму на generic web resource.",
                runtime_mode="action",
                goal_aliases=("submit_form", "fill_form", "send_form"),
                output_kind="submit_result",
                metadata={
                    "profile": "generic_web",
                    "success_probes": {
                        "submit": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                        "submit_form": {
                            "expected_marker_delta": ["toast_success", "confirmation_text"],
                        },
                    },
                },
            ),
            Capability(
                capability_id="list_records",
                title="List Records",
                description="Извлечь таблицу/список записей со structured web page.",
                runtime_mode="fetch",
                goal_aliases=("list_records", "list_items", "fetch_rows"),
                output_kind="table_rows",
                metadata={"profile": "generic_web"},
            ),
            Capability(
                capability_id="fetch_updates",
                title="Fetch Updates",
                description="Получить обновления или изменения на generic web resource.",
                runtime_mode="fetch",
                goal_aliases=("fetch_updates", "read_updates", "check_updates"),
                output_kind="update_list",
                metadata={"profile": "generic_web"},
            ),
        ),
    }

    def resolve(self, *, operation: str = "", goal: str = "",
                target: Mapping[str, Any] | None = None) -> Capability:
        op = str(operation or "").strip().lower()
        if op in self._BY_OPERATION:
            return self._with_target_metadata(self._BY_OPERATION[op], target)

        goal_norm = str(goal or "").strip().lower()
        for capability in self._candidate_capabilities(target):
            aliases = {capability.capability_id, capability.runtime_mode, *capability.goal_aliases}
            if goal_norm and goal_norm in aliases:
                return self._with_target_metadata(capability, target)

        fallback = self._BY_OPERATION["fetch"]
        return self._with_target_metadata(fallback, target)

    def get_spec(self, capability_id: str) -> CapabilitySpec | None:
        return self._KERNEL_SPECS.get(str(capability_id or "").strip())

    def require_spec(self, capability_id: str) -> CapabilitySpec:
        spec = self.get_spec(capability_id)
        if spec is None:
            raise KeyError(f"capability is not registered: {capability_id}")
        return spec

    def list_specs(self) -> list[dict[str, Any]]:
        return [spec.to_record() for spec in self._KERNEL_SPECS.values()]

    def list_capabilities(self, *, resource: Mapping[str, Any] | None = None,
                          access_point: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        target = {
            "resource": resource or {},
            "access_point": access_point or {},
        }
        records = []
        seen: set[str] = set()
        for capability in self._candidate_capabilities(target):
            if capability.capability_id in seen:
                continue
            seen.add(capability.capability_id)
            records.append(self._with_target_metadata(capability, target).to_record())
        return records

    def _candidate_capabilities(self, target: Mapping[str, Any] | None):
        for capability in self._KERNEL_CAPABILITIES:
            yield capability
        for capability in self._BY_OPERATION.values():
            yield capability
        profile = self._profile_key(target)
        for capability in self._PROFILE_CAPABILITIES.get(profile, ()):
            yield capability

    def _profile_key(self, target: Mapping[str, Any] | None) -> str:
        if not target:
            return ""
        resource = dict(target.get("resource") or {})
        access_point = dict(target.get("access_point") or {})
        domain_blob = " ".join(
            str(part or "")
            for part in (
                resource.get("domain"),
                resource.get("credential_service"),
                resource.get("label"),
                access_point.get("client"),
                access_point.get("transport"),
            )
        ).lower()
        service_type = str(resource.get("service_type") or "").lower()
        if "telegram" in domain_blob:
            return "telegram"
        if service_type == "web_service":
            if "admin" in domain_blob:
                return "admin_site"
            return "generic_web"
        if service_type in {"news", "social", "code_hosting", "other"}:
            return "generic_web"
        if str(access_point.get("transport") or "").lower() == "web":
            return "generic_web"
        return ""

    def _with_target_metadata(self, capability: Capability,
                              target: Mapping[str, Any] | None) -> Capability:
        if not target:
            return capability
        resource = dict(target.get("resource") or {})
        access_point = dict(target.get("access_point") or {})
        metadata = dict(capability.metadata)
        if resource:
            metadata.update({
                "resource_id": resource.get("id", 0),
                "resource_label": resource.get("label", ""),
                "service_type": resource.get("service_type", ""),
                "domain": resource.get("domain", ""),
            })
        if access_point:
            metadata.update({
                "access_point_id": access_point.get("access_point_id", ""),
                "transport": access_point.get("transport", ""),
                "client": access_point.get("client", ""),
            })
        return Capability(
            capability_id=capability.capability_id,
            title=capability.title,
            description=capability.description,
            runtime_mode=capability.runtime_mode,
            goal_aliases=capability.goal_aliases,
            requires_auth=capability.requires_auth,
            output_kind=capability.output_kind,
            metadata=metadata,
        )

    def resolve_recovery_policy(self, capability: Capability,
                                target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """
        Собирает финальный recovery_policy для capability.
        Цепочка merge: capability override → domain default → empty.
        Возвращает plain dict (не RecoveryPolicy), чтобы избежать циклической
        зависимости с resource_recovery; consumer строит RecoveryPolicy сам.
        """
        domain_default = _DOMAIN_RECOVERY_POLICY_DEFAULTS.get(
            self._profile_key(target or {}), {}
        )
        capability_override = dict(capability.metadata.get("recovery_policy") or {})

        merged: dict[str, Any] = {}
        for layer in (domain_default, capability_override):
            for key, value in layer.items():
                if value is None:
                    continue
                merged[key] = value
        return merged
