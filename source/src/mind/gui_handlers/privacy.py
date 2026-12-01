"""Privacy and data-controls HTTP handlers."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from diagnostics_bundle import build_diagnostics_bundle
from inbox_projection import build_inbox_feed
from koan_self.onboarding import summarize_user_profile
from onboarding.wizard import (
    DEFAULT_CONSCIOUS_TOOLS,
    DEFAULT_SUBCONSCIOUS_TOOLS,
    DEFAULT_CONTOUR_MODEL,
    OnboardingWizard,
)


_ESCALATION_WINDOW_SECONDS = 24 * 60 * 60


class PrivacyHandlersMixin:
    def _privacy_data_root_details(self) -> tuple[Path, str | None]:
        mind = getattr(self, "mind", None)
        tools = getattr(mind, "tools", None)
        for source, value in (
            ("tools.data_root", getattr(tools, "data_root", None)),
            ("mind.data_root", getattr(mind, "data_root", None)),
            ("mind.store_dir", getattr(mind, "store_dir", None)),
        ):
            if isinstance(value, (str, Path)):
                return Path(value), source if str(value).strip() else None
        return Path.cwd(), None

    def _privacy_data_root(self) -> Path:
        return self._privacy_data_root_details()[0]

    def _privacy_onboarding_state(self) -> dict[str, Any]:
        wizard_factory = getattr(self, "_onboarding_wizard", None)
        if callable(wizard_factory):
            return wizard_factory().state()
        return OnboardingWizard(self._privacy_data_root()).state()

    def _privacy_step_data(self, state: dict[str, Any], key: str) -> dict[str, Any]:
        for step in state.get("steps", []):
            if isinstance(step, dict) and step.get("key") == key:
                data = step.get("data")
                return dict(data) if isinstance(data, dict) else {}
        return {}

    def _privacy_person_rows(self) -> list[dict[str, Any]]:
        mind = getattr(self, "mind", None)
        entity_manager = getattr(mind, "entity_manager", None) or getattr(getattr(mind, "tools", None), "entity_manager", None)
        if entity_manager is None:
            return []
        try:
            result = entity_manager.list_entries("person_profile", fields=["*"])
        except Exception:
            return []
        rows = []
        for item in result.get("items", []):
            if not isinstance(item, dict):
                continue
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            person_id = str(item.get("entry_id") or item.get("id") or "").strip()
            if not person_id:
                continue
            rows.append({
                "person_id": person_id,
                "display_name": str(item.get("title") or data.get("summary_short") or f"person#{person_id}"),
                "conversation_blacklisted": bool(data.get("conversation_blacklisted")),
            })
        rows.sort(key=lambda item: item["display_name"].lower())
        return rows

    def _privacy_channel_rows(self) -> list[dict[str, Any]]:
        store = getattr(getattr(getattr(self, "mind", None), "tools", None), "channel_store", None)
        if store is None:
            return []
        lister = getattr(store, "list_channels", None)
        if not callable(lister):
            return []
        try:
            items = lister()
        except Exception:
            return []
        rows = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            channel_key = str(data.get("channel_key") or "").strip()
            if not channel_key:
                continue
            rows.append({
                "channel_key": channel_key,
                "title": str(item.get("title") or channel_key),
                "category": str(data.get("category") or ""),
                "adapter": str(data.get("adapter") or ""),
            })
        rows.sort(key=lambda item: item["title"].lower())
        return rows

    def _privacy_escalation_last_24h(self) -> bool:
        review_manager = getattr(getattr(self, "mind", None), "tools", None)
        review_manager = getattr(review_manager, "review_manager", None)
        if review_manager is None:
            return False
        try:
            result = review_manager.list_user_requests()
        except Exception:
            return False
        items = result.get("items", []) if isinstance(result, dict) else []
        now = time.time()
        cards = build_inbox_feed(items, now=now).get("cards", [])
        threshold = now - _ESCALATION_WINDOW_SECONDS
        for card in cards:
            if not isinstance(card, dict):
                continue
            if float(card.get("created_at") or 0.0) < threshold:
                continue
            diagnostics = card.get("diagnostics") if isinstance(card.get("diagnostics"), dict) else {}
            if bool(diagnostics.get("escalation_used")):
                return True
        return False

    def _privacy_local_storage_summary(self) -> dict[str, Any]:
        root, root_source = self._privacy_data_root_details()
        mind = getattr(self, "mind", None)
        entity_manager = getattr(mind, "entity_manager", None) or getattr(getattr(mind, "tools", None), "entity_manager", None)
        summary = summarize_user_profile(entity_manager) if entity_manager is not None else None
        counts = dict(getattr(summary, "by_type", {}) or {})
        return {
            "title": "Local storage summary",
            "data_root": str(root),
            "data_root_source": root_source,
            "stores": [
                str(root / "_config"),
                str(root / "_feed"),
                str(root / "_memory"),
                str(root / "_entities"),
                str(root / "_pii"),
            ],
            "summary": {
                "areas": int(getattr(summary, "n_areas", 0) or 0),
                "activities": int(getattr(summary, "n_activities", 0) or 0),
                "predictions": int(getattr(summary, "n_predictions", 0) or 0),
                "reflections": int(getattr(summary, "n_reflections", 0) or 0),
                "episodes": int(getattr(summary, "n_episodes", 0) or 0),
            },
            "by_type": counts,
        }

    def _privacy_model_exposure_summary(self, onboarding_state: dict[str, Any]) -> dict[str, Any]:
        contours = self._privacy_step_data(onboarding_state, "contours")
        weak_slots = contours.get("weak_slots") if isinstance(contours.get("weak_slots"), dict) else {}
        conscious_slot = weak_slots.get("conscious") if isinstance(weak_slots.get("conscious"), dict) else {}
        subconscious_slot = weak_slots.get("subconscious") if isinstance(weak_slots.get("subconscious"), dict) else {}
        strong = contours.get("strong_escalation") if isinstance(contours.get("strong_escalation"), dict) else {}
        return {
            "title": "Model exposure summary",
            "contours": [
                {
                    "id": "conscious",
                    "model": str(conscious_slot.get("model") or DEFAULT_CONTOUR_MODEL),
                    "reads": "user-turn prompt packets, person context, recent evidence",
                    "writes": "user-visible answers, drafts, approval packets only",
                    "tool_whitelist": list(DEFAULT_CONSCIOUS_TOOLS),
                    "write_boundary": "No direct raw PII export; visible output stays in chat and inbox surfaces.",
                },
                {
                    "id": "subconscious",
                    "model": str(subconscious_slot.get("model") or DEFAULT_CONTOUR_MODEL),
                    "reads": "attribution packets, recent evidence, background task context",
                    "writes": "background attribution packets, episode links, follow-up candidates",
                    "tool_whitelist": list(DEFAULT_SUBCONSCIOUS_TOOLS),
                    "write_boundary": "Cannot send directly to user channels; writes stay in bounded background stores.",
                },
            ],
            "strong_escalation": {
                "enabled": bool(strong.get("enabled")),
                "profile_id": str(strong.get("profile_id") or ""),
                "used_last_24h": self._privacy_escalation_last_24h(),
            },
        }

    def _privacy_relay_exposure_summary(self, onboarding_state: dict[str, Any]) -> dict[str, Any]:
        privacy = self._privacy_step_data(onboarding_state, "privacy")
        return {
            "title": "Relay exposure summary",
            "share_beta_feedback": bool(privacy.get("share_beta_feedback")),
            "allow_diagnostics_bundle": bool(privacy.get("allow_diagnostics_bundle")),
            "scope": "beta_feedback only, opt-in",
            "writes": "No chat transcript sync by default; relay-facing beta feedback stays allowlisted.",
        }

    def _privacy_redaction_policy_summary(self) -> dict[str, Any]:
        return {
            "title": "Redaction policy",
            "rules": [
                "Raw data/_pii is excluded from diagnostics exports.",
                "Raw entity store dumps and relay tokens are excluded from diagnostics exports.",
                "Person graph keeps opaque pii_ref and HMAC references instead of raw PII in entities.",
                "Diagnostics bundles are expected to fail if post-build redaction finds phone, handle, or email regex hits.",
            ],
        }

    def _privacy_deletion_controls(self) -> dict[str, Any]:
        return {
            "title": "Deletion controls",
            "people": self._privacy_person_rows(),
            "channels": self._privacy_channel_rows(),
            "actions": {
                "forget_person": "/api/privacy/forget-person",
                "forget_channel": "/api/privacy/forget-channel",
                "revoke_channel": "/api/privacy/revoke-channel",
            },
        }

    def _privacy_state(self) -> dict[str, Any]:
        onboarding_state = self._privacy_onboarding_state()
        privacy = self._privacy_step_data(onboarding_state, "privacy")
        return {
            "success": True,
            "schema": "privacy.panel.v1",
            "header": {
                "store_conversations_locally": privacy.get("store_conversations_locally") is not False,
                "share_beta_feedback": bool(privacy.get("share_beta_feedback")),
                "allow_diagnostics_bundle": bool(privacy.get("allow_diagnostics_bundle")),
            },
            "sections": {
                "local_storage": self._privacy_local_storage_summary(),
                "model_exposure": self._privacy_model_exposure_summary(onboarding_state),
                "relay_exposure": self._privacy_relay_exposure_summary(onboarding_state),
                "redaction_policy": self._privacy_redaction_policy_summary(),
                "deletion_controls": self._privacy_deletion_controls(),
            },
        }

    def _h_privacy_state(self):
        try:
            self._json(self._privacy_state())
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)

    def _h_privacy_forget_person(self):
        try:
            body = self._body()
            person_id = str(body.get("person_id") or body.get("id") or "").strip()
            if not person_id:
                return self._json({"success": False, "error": "person_id is required"}, 400)
            resolver = getattr(getattr(self, "mind", None), "person_resolver", None)
            action = getattr(resolver, "forget", None)
            if not callable(action):
                return self._json({"success": False, "error": "Person resolver unavailable"}, 503)
            result = action(person_id)
            self._json(result, 200 if result.get("success") else 400)
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)

    def _h_privacy_forget_channel(self):
        try:
            body = self._body()
            channel_key = str(body.get("channel_key") or body.get("id") or "").strip()
            if not channel_key:
                return self._json({"success": False, "error": "channel_key is required"}, 400)
            store = getattr(getattr(getattr(self, "mind", None), "tools", None), "channel_store", None)
            delete_channel = getattr(store, "delete_channel", None)
            if not callable(delete_channel):
                return self._json({"success": False, "error": "channel_store unavailable"}, 503)
            result = delete_channel(channel_key)
            payload = result if isinstance(result, dict) else {"success": bool(result)}
            self._json(payload, 200 if payload.get("success") else 400)
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)

    def _h_privacy_revoke_channel(self):
        try:
            body = self._body()
            channel_key = str(body.get("channel_key") or body.get("id") or "").strip()
            if not channel_key:
                return self._json({"success": False, "error": "channel_key is required"}, 400)
            tools = getattr(getattr(self, "mind", None), "tools", None)
            store = getattr(tools, "channel_store", None)
            registry = getattr(tools, "channel_registry", None)
            unregister = getattr(registry, "unregister", None)
            delete_channel = getattr(store, "delete_channel", None)
            if not callable(delete_channel):
                return self._json({"success": False, "error": "channel_store unavailable"}, 503)
            unregistered = bool(unregister(channel_key)) if callable(unregister) else False
            deleted = delete_channel(channel_key)
            payload = {
                "success": bool((deleted or {}).get("success")) or unregistered,
                "deleted": deleted,
                "unregistered": unregistered,
            }
            self._json(payload, 200 if payload.get("success") else 400)
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)

    def _h_privacy_export_diagnostics(self):
        try:
            result = build_diagnostics_bundle(self._privacy_data_root(), repo_root=Path.cwd())
            self._json(result, 200 if result.get("success") else 500)
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)