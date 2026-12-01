"""Stage A first-run onboarding state and defaults.

The wizard is deterministic around storage and safety boundaries: it persists
progress, writes bounded default config files, and leaves semantic/product
decisions to the weak LLM paths that PM3/PM4 evaluate.
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


ONBOARDING_SCHEMA_VERSION = "onboarding.stage_a.v1"
DEFAULT_CONTOUR_MODEL = "qwen3.5:9b"
STATE_FILENAME = "onboarding.json"


@dataclass(frozen=True, slots=True)
class WizardStepDef:
    key: str
    title: str
    required: bool
    readiness_after: str


STEP_DEFS: tuple[WizardStepDef, ...] = (
    WizardStepDef("model", "Model", True, "model_ready"),
    WizardStepDef("contours", "Weak contour slots", False, "model_ready"),
    WizardStepDef("data_root", "Data root", False, "model_ready"),
    WizardStepDef("privacy", "Privacy consent", False, "model_ready"),
    WizardStepDef("telegram", "Telegram connect", False, "channel_connected"),
    WizardStepDef("satellite_contacts", "Satellite contacts", False, "channel_connected"),
    WizardStepDef("email", "Read-only email", False, "channel_connected"),
    WizardStepDef("target_refresh", "Target refresh and test read", False, "read_ok"),
    WizardStepDef("test_send", "Approved test send", False, "send_ok"),
    WizardStepDef("try_workflow", "Try the first workflow", False, "verified_ok"),
)

REQUIRED_STEPS = frozenset(step.key for step in STEP_DEFS if step.required)
OPTIONAL_STEPS = frozenset(step.key for step in STEP_DEFS if not step.required)

READINESS_ORDER = (
    "not_configured",
    "model_ready",
    "channel_connected",
    "read_ok",
    "send_ok",
    "verified_ok",
)

DEFAULT_CONSCIOUS_TOOLS = (
    "person_context_for",
    "get_recent_evidence",
    "send_message",
    "check_email",
    "channel_target_status",
    "ask_user",
)

DEFAULT_SUBCONSCIOUS_TOOLS = (
    "propose_person_attribution",
    "person_search",
    "person_get",
    "get_recent_evidence",
    "request_disambiguation",
    "link_episode",
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _clean_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return bool(value)


def _clean_str(value: Any, default: str = "") -> str:
    return str(value if value is not None else default).strip()


def _redact_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(payload)
    if "api_key" in data:
        if str(data.get("api_key") or "").strip():
            data.setdefault("api_key_ref", "credential_ref:provided_for_validation")
            data["api_key_present"] = True
        data.pop("api_key", None)
    for key in ("api_hash", "code", "password", "phone", "phone_code", "secret", "token"):
        if key in data:
            if str(data.get(key) or "").strip():
                data[f"{key}_ref"] = f"credential_ref:{key}"
                data[f"{key}_present"] = True
            data.pop(key, None)
    return data


def _default_contour_policy(
    conscious_model: str = DEFAULT_CONTOUR_MODEL,
    subconscious_model: str = DEFAULT_CONTOUR_MODEL,
) -> dict[str, Any]:
    return {
        "schema_version": "stage_a.contour_policy.v1",
        "acceptance_profile": "weak_local",
        "conscious": {
            "model": conscious_model or DEFAULT_CONTOUR_MODEL,
            "temperature": 0.3,
            "max_steps": 6,
            "max_tokens": 4000,
            "max_parallel": 1,
            "timeout_sec": 90,
            "description": "Stage A live user-turn weak slot",
        },
        "subconscious": {
            "model": subconscious_model or DEFAULT_CONTOUR_MODEL,
            "temperature": 0.2,
            "max_steps": 6,
            "max_tokens": 4000,
            "max_parallel": 1,
            "timeout_sec": 120,
            "description": "Stage A background person attribution weak slot",
        },
        "strong_escalation": {
            "enabled": False,
            "profile_id": "",
            "acceptance_closing": False,
        },
    }


def _toolpack(contour: str, tools: tuple[str, ...]) -> dict[str, Any]:
    return {
        "schema_version": "stage_a.toolpack.v1",
        "contour": contour,
        "max_tools": 6,
        "tools": list(tools),
    }


class OnboardingWizard:
    """Persisted Stage A onboarding state machine."""

    def __init__(self, data_root: str | Path):
        self.data_root = Path(data_root)
        self.config_dir = self.data_root / "_config"
        self.defaults_dir = self.config_dir / "defaults"
        self.state_path = self.config_dir / STATE_FILENAME

    def state(self) -> dict[str, Any]:
        state = self._load_or_create()
        return self._public_state(state)

    def update_step(self, step_key: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        step_key = _clean_str(step_key)
        if step_key not in {step.key for step in STEP_DEFS}:
            raise ValueError(f"unknown onboarding step: {step_key}")

        state = self._load_or_create()
        steps = state.setdefault("steps", {})
        if step_key == "privacy":
            previous = steps.get(step_key, {}).get("data", {})
            payload = {**previous, **(payload or {})}
        clean_payload = self._normalize_step_payload(step_key, payload or {})
        status = "complete" if self._is_complete(step_key, clean_payload) else "in_progress"
        steps[step_key] = {
            "status": status,
            "data": clean_payload,
            "updated_at": _now_iso(),
        }
        state["current_step"] = self._next_step_key(steps)
        state["readiness_state"] = self._derive_readiness(steps)
        if step_key == "model":
            state["completed"] = False
            state.pop("completed_at", None)
        state["updated_at"] = _now_iso()
        self._write_defaults_if_needed()
        if step_key == "contours" and status == "complete":
            self.write_contour_policy(clean_payload)
        self._save(state)
        return self._public_state(state)

    def complete(self) -> dict[str, Any]:
        state = self._load_or_create()
        steps = state.setdefault("steps", {})
        missing = [] if self._required_complete(steps) else ["model"]
        if missing:
            state["completed"] = False
            state["current_step"] = self._next_step_key(steps)
            state["readiness_state"] = self._derive_readiness(steps)
            self._save(state)
            public = self._public_state(state)
            public["ok"] = False
            public["missing_required_steps"] = sorted(missing)
            return public
        if state.get("completed") and state.get("completed_at"):
            return {**self._public_state(state), "ok": True, "missing_required_steps": []}
        state["completed"] = True
        state["readiness_state"] = self._derive_readiness(steps)
        state["current_step"] = ""
        state["completed_at"] = _now_iso()
        state["updated_at"] = state["completed_at"]
        self._save(state)
        public = self._public_state(state)
        public["ok"] = True
        public["missing_required_steps"] = []
        return public

    def write_default_files(self) -> dict[str, str]:
        self._write_defaults_if_needed(force=True)
        return self._config_paths()

    def write_contour_policy(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        slots = payload.get("weak_slots") if isinstance(payload.get("weak_slots"), Mapping) else {}
        conscious = slots.get("conscious", {}) if isinstance(slots, Mapping) else {}
        subconscious = slots.get("subconscious", {}) if isinstance(slots, Mapping) else {}
        policy = _default_contour_policy(
            conscious_model=_clean_str(conscious.get("model"), DEFAULT_CONTOUR_MODEL),
            subconscious_model=_clean_str(subconscious.get("model"), DEFAULT_CONTOUR_MODEL),
        )
        strong = payload.get("strong_escalation") if isinstance(payload.get("strong_escalation"), Mapping) else {}
        if strong:
            policy["strong_escalation"] = {
                "enabled": _clean_bool(strong.get("enabled")),
                "profile_id": _clean_str(strong.get("profile_id")),
                "acceptance_closing": False,
            }
        policy["acceptance_closing"] = self._weak_slots_acceptance_closing(payload)
        _write_json(self.config_dir / "contour_policy.json", policy)
        _write_json(self.defaults_dir / "contour_policy.json", policy)
        return policy

    def _load_or_create(self) -> dict[str, Any]:
        state = _read_json(self.state_path)
        if not state:
            state = {
                "schema_version": ONBOARDING_SCHEMA_VERSION,
                "status": "active",
                "completed": False,
                "current_step": STEP_DEFS[0].key,
                "readiness_state": "not_configured",
                "steps": {},
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            self._save(state)
        state["schema_version"] = ONBOARDING_SCHEMA_VERSION
        if not state.get("behavior_version"):
            model = state.get("steps", {}).get("model", {})
            state["completed"] = bool(state.get("completed_at") and model.get("status") == "complete" and model.get("data", {}).get("validated"))
            state["behavior_version"] = 2
        state["current_step"] = "" if state.get("completed") else self._next_step_key(state.get("steps", {}))
        state["readiness_state"] = self._derive_readiness(state.get("steps", {}))
        self._save(state)
        self._write_defaults_if_needed()
        return state

    def _save(self, state: Mapping[str, Any]) -> None:
        _write_json(self.state_path, state)

    def _write_defaults_if_needed(self, *, force: bool = False) -> None:
        paths = {
            self.defaults_dir / "contour_policy.json": _default_contour_policy(),
            self.defaults_dir / "conscious_tools.json": _toolpack("conscious", DEFAULT_CONSCIOUS_TOOLS),
            self.defaults_dir / "subconscious_tools.json": _toolpack("subconscious", DEFAULT_SUBCONSCIOUS_TOOLS),
        }
        for path, data in paths.items():
            if force or not path.exists():
                _write_json(path, data)

    def _normalize_step_payload(self, step_key: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = _redact_payload(payload)
        verified = {"server_verified": data.get("server_verified") is True}
        if step_key == "model":
            provider = _clean_str(data.get("provider"), "ollama") or "ollama"
            return {
                **verified,
                "provider": provider,
                "base_url": _clean_str(data.get("base_url"), "http://localhost:11434"),
                "model": _clean_str(data.get("model"), DEFAULT_CONTOUR_MODEL),
                "profile_id": _clean_str(data.get("profile_id"), "local_ollama"),
                "validated": data.get("validated") is True,
                "validation_error": _clean_str(data.get("validation_error")),
                "api_key_ref": _clean_str(data.get("api_key_ref")),
                "api_key_present": _clean_bool(data.get("api_key_present")),
            }
        if step_key == "contours":
            slots = data.get("weak_slots") if isinstance(data.get("weak_slots"), Mapping) else {}
            conscious = slots.get("conscious", {}) if isinstance(slots, Mapping) else {}
            subconscious = slots.get("subconscious", {}) if isinstance(slots, Mapping) else {}
            normalized = {
                "weak_slots": {
                    "conscious": {
                        "model": _clean_str(conscious.get("model"), DEFAULT_CONTOUR_MODEL),
                        "provider": _clean_str(conscious.get("provider"), "ollama") or "ollama",
                        "validated": _clean_bool(conscious.get("validated")),
                    },
                    "subconscious": {
                        "model": _clean_str(subconscious.get("model"), DEFAULT_CONTOUR_MODEL),
                        "provider": _clean_str(subconscious.get("provider"), "ollama") or "ollama",
                        "validated": _clean_bool(subconscious.get("validated")),
                    },
                },
                "strong_escalation": {},
            }
            strong = data.get("strong_escalation") if isinstance(data.get("strong_escalation"), Mapping) else {}
            if strong:
                normalized["strong_escalation"] = {
                    "enabled": _clean_bool(strong.get("enabled")),
                    "profile_id": _clean_str(strong.get("profile_id")),
                    "provider": _clean_str(strong.get("provider")),
                    "model": _clean_str(strong.get("model")),
                    "acceptance_closing": False,
                }
            normalized["acceptance_closing"] = self._weak_slots_acceptance_closing(normalized)
            return normalized
        if step_key == "data_root":
            path = Path(_clean_str(data.get("path"), str(self.data_root)))
            writable = _clean_bool(data.get("writable"), self._is_writable(path))
            return {
                **verified,
                "path": str(path),
                "writable": writable,
                "disk_estimate_mb": int(data.get("disk_estimate_mb") or self._disk_free_mb(path)),
            }
        if step_key == "privacy":
            return {
                key: data[key] for key in (
                    "store_conversations_locally", "share_beta_feedback", "allow_diagnostics_bundle"
                ) if key in data and isinstance(data[key], bool)
            }
        if step_key == "telegram":
            return {
                **verified,
                "connected": _clean_bool(data.get("connected")),
                "channel_key": _clean_str(data.get("channel_key"), "telegram:primary"),
                "account_label": _clean_str(data.get("account_label")),
                "connection_status": _clean_str(data.get("connection_status")),
                "auth_reason": _clean_str(data.get("auth_reason")),
                "needs_auth": _clean_bool(data.get("needs_auth")),
                "targets_count": int(data.get("targets_count") or 0),
                "refreshed_at": _clean_str(data.get("refreshed_at")),
                "last_error": _clean_str(data.get("last_error")),
                "recovery": _clean_str(data.get("recovery")),
                "api_hash_present": _clean_bool(data.get("api_hash_present")),
                "phone_present": _clean_bool(data.get("phone_present")),
                "code_present": _clean_bool(data.get("code_present") or data.get("phone_code_present")),
            }
        if step_key == "satellite_contacts":
            return {
                **verified,
                "skipped": _clean_bool(data.get("skipped")),
                "paired": _clean_bool(data.get("paired")),
                "device_hint": _clean_str(data.get("device_hint"), "телефон"),
                "device_id": _clean_str(data.get("device_id")),
                "contacts_count": int(data.get("contacts_count") or 0),
                "identifier_sightings_preview": int(data.get("identifier_sightings_preview") or 0),
                "imported_sightings": int(data.get("imported_sightings") or 0),
                "raw_pii_visible": False,
                "last_error": _clean_str(data.get("last_error")),
                "recovery": _clean_str(data.get("recovery")),
            }
        if step_key == "email":
            return {
                **verified,
                "skipped": _clean_bool(data.get("skipped")),
                "read_only": True,
                "mailbox_label": _clean_str(data.get("mailbox_label")),
                "read_ok": _clean_bool(data.get("read_ok")),
                "credentials_ref": _clean_str(data.get("credentials_ref")),
                "unread_count": int(data.get("unread_count") or 0),
                "items_count": int(data.get("items_count") or 0),
                "last_error": _clean_str(data.get("last_error")),
                "recovery": _clean_str(data.get("recovery")),
            }
        if step_key == "target_refresh":
            return {
                **verified,
                "channel_key": _clean_str(data.get("channel_key"), "telegram:primary"),
                "refresh_ok": _clean_bool(data.get("refresh_ok")),
                "read_ok": _clean_bool(data.get("read_ok")),
                "channel_read_ok": _clean_bool(data.get("channel_read_ok")),
                "email_read_ok": _clean_bool(data.get("email_read_ok")),
                "email_check_skipped": _clean_bool(data.get("email_check_skipped")),
                "targets_count": int(data.get("targets_count") or 0),
                "last_error": _clean_str(data.get("last_error")),
                "recovery": _clean_str(data.get("recovery")),
            }
        if step_key == "test_send":
            return {
                **verified,
                "skipped": _clean_bool(data.get("skipped")),
                "send_ok": _clean_bool(data.get("send_ok")),
                "approval_surface": _clean_str(data.get("approval_surface"), "user_requests"),
                "target_ref": _clean_str(data.get("target_ref")),
                "draft_request_id": _clean_str(data.get("draft_request_id")),
                "draft_status": _clean_str(data.get("draft_status")),
                "last_error": _clean_str(data.get("last_error")),
                "recovery": _clean_str(data.get("recovery")),
            }
        if step_key == "try_workflow":
            return {
                **verified,
                "started": _clean_bool(data.get("started")),
                "completed": _clean_bool(data.get("completed")),
                "scenario_id": _clean_str(data.get("scenario_id"), "stage_a_scenario_a"),
            }
        return data

    def _is_complete(self, step_key: str, data: Mapping[str, Any]) -> bool:
        if step_key == "model":
            return bool(data.get("provider") and data.get("model") and data.get("validated") and data.get("server_verified"))
        if step_key == "contours":
            slots = data.get("weak_slots") if isinstance(data.get("weak_slots"), Mapping) else {}
            conscious = slots.get("conscious", {}) if isinstance(slots, Mapping) else {}
            subconscious = slots.get("subconscious", {}) if isinstance(slots, Mapping) else {}
            return bool(
                conscious.get("model") and conscious.get("validated")
                and subconscious.get("model") and subconscious.get("validated")
            )
        if step_key == "data_root":
            return bool(data.get("path") and data.get("writable"))
        if step_key == "privacy":
            return "store_conversations_locally" in data
        if step_key == "telegram":
            return bool(data.get("connected"))
        if step_key == "satellite_contacts":
            return bool(data.get("skipped") or data.get("paired"))
        if step_key == "email":
            return bool(data.get("skipped") or data.get("read_ok"))
        if step_key == "target_refresh":
            return bool(data.get("refresh_ok") and data.get("read_ok"))
        if step_key == "test_send":
            return bool(data.get("skipped") or data.get("send_ok"))
        if step_key == "try_workflow":
            return bool(data.get("completed"))
        return False

    def _next_step_key(self, steps: Mapping[str, Any]) -> str:
        for step in STEP_DEFS:
            if step.required and not self._required_complete(steps):
                return step.key
        return ""

    def _derive_readiness(self, steps: Mapping[str, Any]) -> str:
        def proven(key, *flags):
            data = steps.get(key, {}).get("data", {})
            return data.get("server_verified") is True and not data.get("skipped") and all(data.get(flag) is True for flag in flags)
        if not proven("model", "validated"):
            return "not_configured"
        readiness = "model_ready"
        if proven("telegram", "connected"):
            readiness = "channel_connected"
        if proven("email", "read_ok") or proven("target_refresh", "refresh_ok", "read_ok"):
            readiness = "read_ok"
        if proven("test_send", "send_ok"):
            readiness = "send_ok"
        return readiness

    def _required_complete(self, steps: Mapping[str, Any]) -> bool:
        model = steps.get("model", {})
        data = model.get("data", {})
        return bool(model.get("status") == "complete" and data.get("validated") and data.get("server_verified"))

    def _public_state(self, state: Mapping[str, Any]) -> dict[str, Any]:
        steps = state.get("steps") if isinstance(state.get("steps"), Mapping) else {}
        public_steps = []
        for step_def in STEP_DEFS:
            entry = steps.get(step_def.key, {}) if isinstance(steps, Mapping) else {}
            public_steps.append({
                "key": step_def.key,
                "title": step_def.title,
                "required": step_def.required,
                "status": entry.get("status", "pending"),
                "data": entry.get("data", {}),
                "updated_at": entry.get("updated_at", ""),
            })
        return {
            "schema_version": ONBOARDING_SCHEMA_VERSION,
            "status": state.get("status", "active"),
            "completed": bool(state.get("completed")),
            "completed_at": state.get("completed_at", ""),
            "current_step": state.get("current_step", STEP_DEFS[0].key),
            "readiness_state": state.get("readiness_state", "not_configured"),
            "steps": public_steps,
            "required_steps": sorted(REQUIRED_STEPS),
            "optional_steps": sorted(OPTIONAL_STEPS),
            "config_paths": self._config_paths(),
            "created_at": state.get("created_at", ""),
            "updated_at": state.get("updated_at", ""),
        }

    def _config_paths(self) -> dict[str, str]:
        return {
            "state": str(self.state_path),
            "contour_policy": str(self.config_dir / "contour_policy.json"),
            "default_contour_policy": str(self.defaults_dir / "contour_policy.json"),
            "default_conscious_tools": str(self.defaults_dir / "conscious_tools.json"),
            "default_subconscious_tools": str(self.defaults_dir / "subconscious_tools.json"),
        }

    def _is_writable(self, path: Path) -> bool:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".koan_onboarding_write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _disk_free_mb(self, path: Path) -> int:
        try:
            path.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(path)
            return int(usage.free // (1024 * 1024))
        except OSError:
            return 0

    def _weak_slots_acceptance_closing(self, payload: Mapping[str, Any]) -> bool:
        slots = payload.get("weak_slots") if isinstance(payload.get("weak_slots"), Mapping) else {}
        if not slots:
            return False
        for key in ("conscious", "subconscious"):
            slot = slots.get(key, {}) if isinstance(slots, Mapping) else {}
            if _clean_str(slot.get("provider"), "ollama") != "ollama":
                return False
            if not _clean_str(slot.get("model")):
                return False
        strong = payload.get("strong_escalation") if isinstance(payload.get("strong_escalation"), Mapping) else {}
        return not _clean_bool(strong.get("enabled"))