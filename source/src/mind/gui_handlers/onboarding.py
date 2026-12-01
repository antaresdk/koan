"""Stage A onboarding HTTP handlers."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from onboarding.wizard import DEFAULT_CONTOUR_MODEL, OnboardingWizard


class OnboardingHandlersMixin:
    """Handlers for first-run Stage A onboarding state."""

    def _onboarding_data_root(self) -> Path:
        mind = getattr(self, "mind", None)
        tools = getattr(mind, "tools", None)
        root = getattr(tools, "data_root", None) or getattr(mind, "data_root", None) or getattr(mind, "store_dir", None)
        return Path(root or Path.cwd())

    def _onboarding_wizard(self) -> OnboardingWizard:
        return OnboardingWizard(self._onboarding_data_root())

    def _h_onboarding_state(self):
        try:
            self._json(self._onboarding_wizard().state())
        except Exception as exc:
            self._json({"error": str(exc)}, 500)

    def _h_onboarding_step(self):
        try:
            body = self._body()
            step = str(body.get("step") or body.get("key") or "").strip()
            payload = body.get("payload") if isinstance(body.get("payload"), dict) else dict(body)
            payload.pop("step", None)
            payload.pop("key", None)
            payload = self._apply_live_validation(step, payload)
            state = self._onboarding_wizard().update_step(step, payload)
            self._json({"ok": True, **state})
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self._json({"ok": False, "error": str(exc)}, 500)

    def _h_onboarding_complete(self):
        try:
            result = self._onboarding_wizard().complete()
            self._json(result, 200 if result.get("ok") else 400)
        except Exception as exc:
            self._json({"ok": False, "error": str(exc)}, 500)

    def _apply_live_validation(self, step: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            return {}
        payload = dict(payload)
        payload.pop("server_verified", None)
        if step == "try_workflow":
            payload["completed"] = False
        if step != "model" and not payload.get("validate"):
            for flag in ("validated", "validation_ok", "connected", "read_ok", "send_ok", "refresh_ok"):
                payload[flag] = False
            return payload
        payload["server_verified"] = True
        if step == "model":
            provider = str(payload.get("provider") or "ollama").strip().lower()
            payload = dict(payload)
            payload["validated"] = self._validate_model_provider(provider, payload)
            return payload
        if step == "contours":
            payload = dict(payload)
            weak_slots = payload.get("weak_slots") if isinstance(payload.get("weak_slots"), dict) else {}
            validated = self._validate_model_provider("ollama", {"model": DEFAULT_CONTOUR_MODEL})
            normalized = {}
            for key in ("conscious", "subconscious"):
                slot = weak_slots.get(key, {}) if isinstance(weak_slots, dict) else {}
                normalized[key] = {**slot, "validated": bool(slot.get("validated") or validated)}
            payload["weak_slots"] = normalized
            return payload
        if step == "telegram":
            payload = dict(payload)
            action = str(payload.get("action") or "status").strip().lower()
            payload.update(self._telegram_onboarding_status(
                payload,
                register=action in {"connect", "register", "authenticate"},
                refresh_targets=action in {"connect", "register", "refresh", "authenticate"},
                authenticate=action in {"connect", "authenticate"},
            ))
            return payload
        if step == "satellite_contacts":
            payload = dict(payload)
            action = str(payload.get("action") or "import").strip().lower()
            if action == "skip" or payload.get("skipped"):
                payload.update({"skipped": True, "paired": False, "raw_pii_visible": False})
                return payload
            payload.update(self._satellite_contacts_import(payload))
            return payload
        if step == "email":
            payload = dict(payload)
            action = str(payload.get("action") or "check").strip().lower()
            if action == "skip" or payload.get("skipped"):
                payload.update({"skipped": True, "read_only": True, "read_ok": False})
                return payload
            payload.update(self._onboarding_check_email(payload))
            return payload
        if step == "target_refresh":
            payload = dict(payload)
            payload.update(self._target_refresh_and_test_read(payload))
            return payload
        if step == "test_send":
            payload = dict(payload)
            action = str(payload.get("action") or "draft").strip().lower()
            if action == "skip" or payload.get("skipped"):
                payload.update({"skipped": True, "send_ok": False, "approval_surface": "user_requests"})
                return payload
            payload.update(self._onboarding_test_send(payload))
            return payload
        return payload

    def _validate_model_provider(self, provider: str, payload: dict) -> bool:
        from urllib.parse import urlsplit
        from llm_provider import OllamaProvider, OpenAICompatProvider, CLOUD_PROVIDERS
        model = str(payload.get("model") or "").strip()
        payload["validation_error"] = "Не удалось проверить выбранный провайдер. Проверьте адрес, ключ и доступность сервера."
        if not model:
            return False
        try:
            if provider in ("", "ollama", "local", "local_ollama"):
                url = urlsplit(str(payload.get("base_url") or "http://localhost:11434"))
                if url.scheme != "http" or not url.hostname or url.path not in ("", "/") or url.username or url.password:
                    payload["validation_error"] = "Для Ollama укажите http-адрес сервера без пути и учётных данных."
                    return False
                probe = OllamaProvider({"model": model, "host": url.hostname, "port": url.port or 11434})
            elif provider == "openai_compat" or provider in CLOUD_PROVIDERS:
                base_url = str(payload.get("base_url") or CLOUD_PROVIDERS.get(provider, ""))
                url = urlsplit(base_url)
                if url.scheme not in ("https", "http") or not url.hostname or url.username or url.password:
                    return False
                probe = OpenAICompatProvider({"model": model, "cloud_name": provider if provider in CLOUD_PROVIDERS else "", "cloud_base_url": base_url, "api_key": str(payload.get("api_key") or "")})
            else:
                payload["validation_error"] = "Этот провайдер пока не поддерживает проверку в мастере."
                return False
            result = bool(probe.is_alive())
            runtime = getattr(getattr(self, "mind", None), "llm_provider", None)
            def endpoint(value):
                value = str(value).rstrip("/").removesuffix("/v1")
                if probe.provider_type == "ollama":
                    value = value.replace("http://localhost:", "http://127.0.0.1:")
                return value
            same_config = (
                runtime is not None
                and getattr(runtime, "provider_type", None) == probe.provider_type
                and getattr(runtime, "model", None) == probe.model
                and endpoint(getattr(runtime, "base_url", "")) == endpoint(probe.base_url)
            )
            if result and not same_config:
                payload["validation_error"] = "Связь с сервером есть, но Koan использует другую конфигурацию. Выберите этот провайдер, адрес и модель в настройках моделей и повторите проверку."
                return False
            # The supplied one-shot key must not hide unavailable runtime credentials.
            if result:
                result = bool(runtime.is_alive())
            if result:
                payload["validation_error"] = ""
            return result
        except Exception:
            return False

    def _telegram_onboarding_status(
        self,
        payload: dict,
        *,
        register: bool = False,
        refresh_targets: bool = False,
        authenticate: bool = False,
    ) -> dict:
        channel_key = str(payload.get("channel_key") or "telegram:primary").strip() or "telegram:primary"
        result: dict[str, Any] = {
            "channel_key": channel_key,
            "connected": False,
            "connection_status": "not_configured",
            "account_label": "",
            "auth_reason": "",
            "needs_auth": True,
            "targets_count": 0,
            "refreshed_at": "",
            "last_error": "",
            "recovery": "Telegram connection is not configured yet.",
        }
        mind = getattr(self, "mind", None)
        tools = getattr(mind, "tools", None)
        if tools is None:
            result.update({"connection_status": "error", "last_error": "tools unavailable"})
            return result

        store = getattr(tools, "channel_store", None)
        registry = getattr(tools, "channel_registry", None)
        root = self._safe_get_channel(store, channel_key)
        adapter = self._safe_resolve_adapter(registry, channel_key)

        if register and (root is None or adapter is None):
            add_result = self._safe_tool_call(
                tools,
                "channel_manage",
                action="add_telegram_monitor",
                channel_key=channel_key,
                title="Telegram",
            )
            if add_result.get("success") is False:
                result.update({
                    "connection_status": "error",
                    "last_error": str(add_result.get("error") or "Telegram channel registration failed"),
                    "recovery": "Register Telegram from the wizard again after checking the channel tools.",
                })
                return result
            root = self._safe_get_channel(store, channel_key)
            adapter = self._safe_resolve_adapter(registry, channel_key)

        if adapter is None:
            result.update({
                "connection_status": "not_configured",
                "last_error": "Telegram adapter is not registered",
                "recovery": "Use Connect Telegram to register the existing telegram_monitor adapter.",
            })
            return result

        auth_state = self._telegram_auth_state(adapter, payload, authenticate=authenticate)
        result.update(self._auth_state_to_onboarding(auth_state))

        if refresh_targets and result["connected"]:
            refresh = self._safe_tool_call(tools, "channel_manage", action="refresh", channel_key=channel_key)
            if refresh.get("success") is False:
                result.update({
                    "connection_status": "refresh_failed",
                    "last_error": str(refresh.get("error") or "Telegram target refresh failed"),
                    "recovery": "Telegram is connected, but target refresh failed. Retry refresh or reconnect Telegram.",
                })

        targets = self._safe_list_subchannels(store, channel_key)
        result["targets_count"] = len(targets)
        refreshed_at = self._subchannels_synced_at(self._safe_get_channel(store, channel_key) or root)
        if refreshed_at > 0:
            result["refreshed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(refreshed_at))
        if result["connected"]:
            result["recovery"] = ""
        return result

    def _telegram_target_refresh(self, payload: dict) -> dict:
        status = self._telegram_onboarding_status(payload, register=False, refresh_targets=True)
        return {
            "channel_key": status.get("channel_key", "telegram:primary"),
            "refresh_ok": bool(status.get("connected") and not status.get("last_error")),
            "read_ok": bool(status.get("connected") and int(status.get("targets_count") or 0) > 0),
            "targets_count": int(status.get("targets_count") or 0),
            "last_error": status.get("last_error", ""),
            "refreshed_at": status.get("refreshed_at", ""),
        }

    def _target_refresh_and_test_read(self, payload: dict) -> dict:
        channel = self._telegram_target_refresh(payload)
        email_state = self._existing_onboarding_step_data("email")
        email_skipped = bool(email_state.get("skipped", True))
        email_read_ok = bool(email_state.get("read_ok") and email_state.get("server_verified"))
        email_error = ""
        if not email_skipped and not email_read_ok:
            email = self._onboarding_check_email({"mailbox_label": email_state.get("mailbox_label") or "primary"})
            email_read_ok = bool(email.get("read_ok"))
            email_error = str(email.get("last_error") or email.get("recovery") or "")
        channel_read_ok = bool(channel.get("read_ok"))
        read_ok = channel_read_ok or email_read_ok
        recovery = ""
        if not read_ok:
            recovery = channel.get("last_error") or email_error or "Refresh completed, but no readable channel target was found."
        return {
            **channel,
            "read_ok": read_ok,
            "channel_read_ok": channel_read_ok,
            "email_read_ok": email_read_ok,
            "email_check_skipped": email_skipped,
            "last_error": "" if read_ok else str(channel.get("last_error") or email_error or ""),
            "recovery": recovery,
        }

    def _existing_onboarding_step_data(self, step_key: str) -> dict:
        try:
            state = self._onboarding_wizard().state()
        except Exception:
            return {}
        for item in state.get("steps", []) or []:
            if item.get("key") == step_key and isinstance(item.get("data"), dict):
                return dict(item.get("data") or {})
        return {}

    def _onboarding_check_email(self, payload: dict) -> dict:
        mailbox_ref = str(payload.get("mailbox_label") or payload.get("mailbox_ref") or "primary").strip() or "primary"
        try:
            from contracts.context_packet import TargetRef
            from mvp_bootstrap import build_runtime

            mind = getattr(self, "mind", None)
            tools = getattr(mind, "tools", None)
            runtime = build_runtime(
                data_root=getattr(mind, "data_root", None) or getattr(mind, "store_dir", None) or self._onboarding_data_root(),
                entity_manager=getattr(mind, "entity_manager", None) or getattr(tools, "entity_manager", None),
                credential_store=getattr(mind, "credentials", None) or getattr(tools, "credentials", None),
                mailbox_provider=getattr(mind, "mailbox_provider", None) or getattr(tools, "mailbox_provider", None),
            )
            packet = runtime.execute_capability(
                "check_email",
                TargetRef("mailbox", mailbox_ref),
                intent_summary="Stage A onboarding test read",
            ).to_dict()
            open_questions = packet.get("open_questions") or []
            data = packet.get("data", {}) if isinstance(packet.get("data"), dict) else {}
            check = data.get("check_email", {}) if isinstance(data.get("check_email"), dict) else {}
            items = check.get("items") if isinstance(check.get("items"), list) else []
            state = check.get("mail_state", {}) if isinstance(check.get("mail_state"), dict) else {}
            read_ok = not open_questions
            return {
                "skipped": False,
                "read_only": True,
                "mailbox_label": mailbox_ref,
                "read_ok": read_ok,
                "credentials_ref": "credential_ref:mailbox" if read_ok else "",
                "unread_count": int(state.get("unread_count") or 0),
                "items_count": len(items),
                "last_error": "" if read_ok else "; ".join(str(item) for item in open_questions),
                "recovery": "" if read_ok else "Add read-only mailbox credentials or skip email for Stage A.",
            }
        except Exception as exc:
            return {
                "skipped": False,
                "read_only": True,
                "mailbox_label": mailbox_ref,
                "read_ok": False,
                "credentials_ref": "",
                "last_error": str(exc),
                "recovery": "Add read-only mailbox credentials or skip email for Stage A.",
            }

    def _onboarding_test_send(self, payload: dict) -> dict:
        target_ref = str(payload.get("target_ref") or self._default_test_send_target()).strip()
        text = str(payload.get("text") or "Stage A test draft from Koan.").strip()
        if not target_ref:
            return self._test_send_failed("No writable Telegram target is available for the test draft.", target_ref)
        try:
            from contracts.context_packet import TargetRef
            from mvp_bootstrap import build_runtime

            mind = getattr(self, "mind", None)
            tools = getattr(mind, "tools", None)
            runtime = build_runtime(
                data_root=getattr(mind, "data_root", None) or getattr(mind, "store_dir", None) or self._onboarding_data_root(),
                entity_manager=getattr(mind, "entity_manager", None) or getattr(tools, "entity_manager", None),
                person_provider=getattr(mind, "person_resolver", None),
                channel_provider=getattr(tools, "channel_router", None),
                operation_ledger=getattr(tools, "resource_operations", None),
                feed_projection=getattr(tools, "feed_projection", None),
            )
            packet = runtime.execute_capability(
                "send_message",
                TargetRef("channel", target_ref),
                intent_summary=f"message={text}",
            ).to_dict()
        except Exception as exc:
            return self._test_send_failed(str(exc), target_ref)
        data = packet.get("data", {}) if isinstance(packet.get("data"), dict) else {}
        send_data = data.get("send_message", {}) if isinstance(data.get("send_message"), dict) else {}
        draft_status = str(send_data.get("status") or "").strip()
        request_id = str(send_data.get("approval_request_id") or "").strip()
        # A pending approval proves a draft exists, never that a message was sent.
        send_ok = False
        return {
            "skipped": False,
            "send_ok": send_ok,
            "approval_surface": "user_requests",
            "target_ref": target_ref,
            "draft_request_id": request_id,
            "draft_status": draft_status,
            "last_error": "" if send_ok else "; ".join(str(item) for item in (packet.get("open_questions") or [])),
            "recovery": "" if send_ok else "The test send was prepared as a draft only if MVPRuntime returned pending approval.",
        }

    def _test_send_failed(self, error: str, target_ref: str) -> dict:
        return {
            "skipped": False,
            "send_ok": False,
            "approval_surface": "user_requests",
            "target_ref": target_ref,
            "draft_request_id": "",
            "draft_status": "error",
            "last_error": error,
            "recovery": "Refresh Telegram targets first or skip the optional test send.",
        }

    def _default_test_send_target(self) -> str:
        target_state = self._existing_onboarding_step_data("target_refresh")
        channel_key = str(target_state.get("channel_key") or "telegram:primary").strip() or "telegram:primary"
        tools = getattr(getattr(self, "mind", None), "tools", None)
        store = getattr(tools, "channel_store", None)
        subchannels = self._safe_list_subchannels(store, channel_key)
        preferred = []
        fallback = []
        for item in subchannels:
            data = item.get("data", {}) if isinstance(item, dict) else {}
            key = str(data.get("channel_key") or "").strip()
            if not key:
                continue
            capabilities = data.get("capabilities") if isinstance(data.get("capabilities"), dict) else {}
            if capabilities.get("can_send") is False or bool(data.get("is_readonly")):
                continue
            haystack = " ".join([key, str(item.get("title") or ""), str(data.get("kind") or "")]).lower()
            if any(marker in haystack for marker in ("saved", "self", "me")):
                preferred.append(key)
            fallback.append(key)
        return (preferred or fallback or [channel_key])[0]

    def _satellite_contacts_import(self, payload: dict) -> dict:
        device_hint = str(payload.get("device_hint") or "телефон").strip() or "телефон"
        target_device_id = str(payload.get("target_device_id") or payload.get("device_id") or "").strip()
        try:
            limit = max(1, min(1000, int(payload.get("limit") or 500)))
        except (TypeError, ValueError):
            limit = 500
        mind = getattr(self, "mind", None)
        tools = getattr(mind, "tools", None)
        if tools is None:
            return self._satellite_contacts_failed("tools unavailable", device_hint, target_device_id)
        call = getattr(tools, "call", None)
        if not callable(call):
            return self._satellite_contacts_failed("tools.call unavailable", device_hint, target_device_id)
        try:
            result = call(
                "relay_connect",
                action="command",
                command="contacts",
                args={"action": "list", "limit": limit},
                device_hint=device_hint,
                target_device_id=target_device_id,
                wait_result=20,
            )
        except Exception as exc:
            return self._satellite_contacts_failed(str(exc), device_hint, target_device_id)
        if not isinstance(result, dict) or result.get("success") is False:
            return self._satellite_contacts_failed(str((result or {}).get("error") or "Satellite contacts command failed"), device_hint, target_device_id)
        if result.get("ack") is False:
            return self._satellite_contacts_failed("Satellite did not acknowledge the contacts command", device_hint, target_device_id)
        contacts_payload = self._extract_contacts_payload(result)
        if contacts_payload is None:
            return self._satellite_contacts_failed("Satellite returned no contacts payload", device_hint, target_device_id, paired=True)
        try:
            from satellite_contacts_bridge import ingest_contacts_payload, summarize_contacts_payload

            summary = summarize_contacts_payload(contacts_payload)
            ingest = ingest_contacts_payload(
                contacts_payload,
                sender_device_id=target_device_id or device_hint or "satellite",
                entity_manager=getattr(tools, "entity_manager", None) or getattr(mind, "_entity_manager", None),
                pii_store=getattr(mind, "pii_store", None) or getattr(tools, "pii_store", None),
                device_key=str(getattr(mind, "device_hmac_key", "") or getattr(tools, "device_hmac_key", "") or ""),
                identity_bus=getattr(mind, "identity_bus", None) or getattr(tools, "identity_bus", None),
            )
        except Exception as exc:
            return self._satellite_contacts_failed(str(exc), device_hint, target_device_id, paired=True)
        recovery = ""
        if ingest.get("success") is False:
            recovery = str(ingest.get("error") or "Contacts snapshot could not be imported safely.")
        elif int(summary.get("contacts_count") or 0) == 0:
            recovery = "Satellite is paired, but the contacts snapshot is empty."
        return {
            "paired": True,
            "skipped": False,
            "device_hint": device_hint,
            "device_id": target_device_id,
            "contacts_count": int(summary.get("contacts_count") or 0),
            "identifier_sightings_preview": int(summary.get("identifier_sightings_preview") or 0),
            "imported_sightings": int(ingest.get("imported_sightings") or 0),
            "raw_pii_visible": False,
            "last_error": str(ingest.get("error") or "") if ingest.get("success") is False else "",
            "recovery": recovery,
        }

    def _satellite_contacts_failed(self, error: str, device_hint: str, device_id: str, *, paired: bool = False) -> dict:
        return {
            "paired": paired,
            "skipped": False,
            "device_hint": device_hint,
            "device_id": device_id,
            "contacts_count": 0,
            "identifier_sightings_preview": 0,
            "imported_sightings": 0,
            "raw_pii_visible": False,
            "last_error": error,
            "recovery": "Pair a Satellite and grant Contacts permission, then retry contacts import.",
        }

    def _extract_contacts_payload(self, result: dict) -> dict | None:
        candidates = [result]
        data = result.get("data") if isinstance(result, dict) else None
        if isinstance(data, dict):
            candidates.append(data)
            nested = data.get("data")
            if isinstance(nested, dict):
                candidates.append(nested)
        for candidate in candidates:
            if isinstance(candidate, dict) and isinstance(candidate.get("contacts"), list):
                return candidate
        return None

    def _telegram_auth_state(self, adapter, payload: dict, *, authenticate: bool) -> dict:
        if authenticate and any(str(payload.get(key) or "").strip() for key in ("api_id", "api_hash", "phone", "code", "phone_code")):
            method = getattr(adapter, "authenticate", None)
            if callable(method):
                try:
                    return self._auth_to_dict(method({
                        "api_id": str(payload.get("api_id") or ""),
                        "api_hash": str(payload.get("api_hash") or ""),
                        "phone": str(payload.get("phone") or ""),
                        "code": str(payload.get("code") or payload.get("phone_code") or ""),
                    }))
                except Exception as exc:
                    return {"authenticated": False, "reason": str(exc), "metadata": {}}
        method = getattr(adapter, "refresh_auth", None)
        if callable(method):
            try:
                return self._auth_to_dict(method())
            except Exception as exc:
                return {"authenticated": False, "reason": str(exc), "metadata": {}}
        return {"authenticated": False, "reason": "refresh_auth unavailable", "metadata": {}}

    def _auth_state_to_onboarding(self, auth_state: dict) -> dict:
        authenticated = bool(auth_state.get("authenticated"))
        reason = str(auth_state.get("reason") or "").strip()
        metadata = auth_state.get("metadata") if isinstance(auth_state.get("metadata"), dict) else {}
        account = str(metadata.get("user") or metadata.get("account") or metadata.get("phone") or "").strip()
        if authenticated:
            return {
                "connected": True,
                "connection_status": "connected",
                "account_label": account or "Telegram",
                "auth_reason": reason or "ok",
                "needs_auth": False,
                "last_error": "",
                "recovery": "",
            }
        recovery = "Telegram Monitor is not connected yet."
        status = "auth_required"
        if reason in {"needs_code", "phone_code_required"}:
            recovery = "Telegram sent a login code. Complete the Telegram login flow, then check again."
        elif reason:
            recovery = f"Telegram connection needs attention: {reason}"
        return {
            "connected": False,
            "connection_status": status,
            "account_label": account,
            "auth_reason": reason,
            "needs_auth": True,
            "last_error": reason,
            "recovery": recovery,
        }

    def _auth_to_dict(self, value) -> dict:
        if hasattr(value, "to_dict"):
            data = value.to_dict()
            return data if isinstance(data, dict) else {}
        return dict(value or {}) if isinstance(value, dict) else {}

    def _safe_tool_call(self, tools, tool_name: str, **kwargs) -> dict:
        caller = getattr(tools, "call", None)
        if not callable(caller):
            return {"success": False, "error": "tools.call unavailable"}
        try:
            result = caller(tool_name, **kwargs)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return dict(result or {}) if isinstance(result, dict) else {"success": bool(result), "result": result}

    def _safe_get_channel(self, store, channel_key: str):
        getter = getattr(store, "get_channel", None)
        if not callable(getter):
            return None
        try:
            return getter(channel_key)
        except Exception:
            return None

    def _safe_list_subchannels(self, store, channel_key: str) -> list:
        lister = getattr(store, "list_subchannels", None)
        if not callable(lister):
            return []
        try:
            return list(lister(parent_channel_key=channel_key) or [])
        except Exception:
            return []

    def _safe_resolve_adapter(self, registry, channel_key: str):
        resolver = getattr(registry, "resolve", None)
        if not callable(resolver):
            return None
        try:
            return resolver(channel_key)
        except Exception:
            return None

    def _subchannels_synced_at(self, root) -> float:
        data = root.get("data", {}) if isinstance(root, dict) else {}
        try:
            return float((data or {}).get("subchannels_synced_at", 0) or 0)
        except (TypeError, ValueError):
            return 0.0