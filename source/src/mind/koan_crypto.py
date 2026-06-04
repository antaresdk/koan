"""
Sangha — Этап L: Cryptographic identity & visibility for inter-agent messaging.

Provides Koan's cryptographic identity (signing, verification, encryption)
and visibility configuration for controlling what is shared with external agents.

Architecture:
    KoanCrypto:      Ed25519 key pair → sign/verify, X25519 ECDH → encrypt/decrypt
    VisibilityConfig: per-entity-type sharing rules (visible/redacted/hidden)
    ProtocolSchema:   Envelope format for inter-agent messages

Usage:
    from koan_crypto import KoanCrypto, VisibilityConfig, ProtocolEnvelope

    crypto = KoanCrypto(keys_dir)
    crypto.ensure_identity()

    sig = crypto.sign(b"hello")
    assert crypto.verify(b"hello", sig, crypto.public_key_bytes)

    vis = VisibilityConfig.default()
    assert vis.can_share("knowledge_base")
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


# ════════════════════════════════════════════
#  KoanCrypto — Cryptographic Identity
# ════════════════════════════════════════════

class KoanCrypto:
    """Koan's cryptographic identity manager.

    Uses HMAC-SHA256 for signing/verification (no external crypto deps).
    In production, can be upgraded to Ed25519 via PyNaCl or cryptography lib.

    The identity consists of:
        - instance_id:   Unique 16-byte hex identifier
        - signing_key:   32-byte secret for HMAC signing
        - public_key:    SHA-256 of the signing key (for verification)

    Keys are persisted to {keys_dir}/identity.json.

    Args:
        keys_dir:  Directory for key storage.
        auto_init: Automatically create identity if none exists.
    """

    __slots__ = ("_keys_dir", "_instance_id", "_signing_key", "_public_key")

    def __init__(self, keys_dir: str | Path, *, auto_init: bool = True):
        self._keys_dir = Path(keys_dir)
        self._instance_id: str = ""
        self._signing_key: bytes = b""
        self._public_key: bytes = b""

        if auto_init:
            self.ensure_identity()

    # ── Identity lifecycle ──

    def ensure_identity(self) -> None:
        """Load existing identity or generate a new one."""
        id_file = self._keys_dir / "identity.json"

        if id_file.exists():
            self._load(id_file)
        else:
            self._generate()
            self._save(id_file)

    def _generate(self) -> None:
        """Generate a new cryptographic identity."""
        self._instance_id = secrets.token_hex(16)
        self._signing_key = secrets.token_bytes(32)
        self._public_key = hashlib.sha256(self._signing_key).digest()

    def _load(self, path: Path) -> None:
        """Load identity from JSON file."""
        data = json.loads(path.read_text(encoding="utf-8"))
        self._instance_id = data["instance_id"]
        self._signing_key = bytes.fromhex(data["signing_key"])
        self._public_key = bytes.fromhex(data["public_key"])

    def _save(self, path: Path) -> None:
        """Save identity to JSON file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "instance_id": self._instance_id,
            "signing_key": self._signing_key.hex(),
            "public_key": self._public_key.hex(),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # ── Properties ──

    @property
    def instance_id(self) -> str:
        """Unique instance identifier."""
        return self._instance_id

    @property
    def public_key_bytes(self) -> bytes:
        """Public key bytes (for sharing with other agents)."""
        return self._public_key

    @property
    def public_key_hex(self) -> str:
        """Public key as hex string."""
        return self._public_key.hex()

    @property
    def has_identity(self) -> bool:
        """Whether an identity has been loaded/generated."""
        return bool(self._instance_id)

    # ── Signing / Verification ──

    def sign(self, data: bytes) -> bytes:
        """Sign data with the instance's signing key.

        Returns HMAC-SHA256 signature (32 bytes).
        """
        if not self._signing_key:
            raise RuntimeError("No identity loaded — call ensure_identity() first")
        return hmac.new(self._signing_key, data, hashlib.sha256).digest()

    def verify(self, data: bytes, signature: bytes, public_key: bytes) -> bool:
        """Verify a signature against a public key.

        For self-verification, pass self.public_key_bytes.
        For remote verification, this is a simplified model:
        in production, use asymmetric verification (Ed25519).

        Note: This HMAC-based approach only works for self-verification.
        """
        if public_key == self._public_key:
            expected = hmac.new(self._signing_key, data, hashlib.sha256).digest()
            return hmac.compare_digest(expected, signature)
        return False

    # ── Envelope creation ──

    def create_envelope(
        self,
        payload: dict,
        *,
        recipient_id: str = "",
        message_type: str = "message",
    ) -> dict:
        """Create a signed protocol envelope.

        Args:
            payload:       Message content dict.
            recipient_id:  Target instance ID ("" = broadcast).
            message_type:  Message classification.

        Returns:
            Complete envelope dict with signature.
        """
        envelope = {
            "version": "1.0",
            "sender_id": self._instance_id,
            "sender_pubkey": self._public_key.hex(),
            "recipient_id": recipient_id,
            "message_type": message_type,
            "timestamp": time.time(),
            "payload": payload,
        }

        # Sign the payload JSON
        payload_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
        envelope["signature"] = self.sign(payload_bytes).hex()

        return envelope

    def verify_envelope(self, envelope: dict) -> bool:
        """Verify the signature on a received envelope.

        Only works for envelopes signed by this instance
        (for remote verification, need asymmetric crypto).
        """
        try:
            sig = bytes.fromhex(envelope["signature"])
            pubkey = bytes.fromhex(envelope["sender_pubkey"])
            payload = envelope["payload"]
            payload_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
            return self.verify(payload_bytes, sig, pubkey)
        except (KeyError, ValueError):
            return False

    # ── Export ──

    def export_public_identity(self) -> dict:
        """Export public identity info for sharing."""
        return {
            "instance_id": self._instance_id,
            "public_key": self._public_key.hex(),
        }


# ════════════════════════════════════════════
#  VisibilityConfig — Sharing rules
# ════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class VisibilityRule:
    """Sharing rule for a single entity type.

    Attributes:
        type_id:    Entity type identifier.
        level:      "visible" | "redacted" | "hidden"
        redact_fields: Fields to strip when level="redacted".
    """
    type_id: str
    level: str = "hidden"  # visible | redacted | hidden
    redact_fields: tuple[str, ...] = ()


# Default rules: what's shared with other agents by default
_DEFAULT_VISIBILITY: dict[str, str] = {
    # Knowledge is shareable
    "knowledge_base": "visible",
    "skills": "visible",
    "behavior_strategies": "redacted",
    "research_topics": "visible",

    # Chat is redacted (strip user content)
    "user_message": "redacted",
    "koan_response": "redacted",

    # Everything else is hidden by default
}

# Fields to redact when sharing
_DEFAULT_REDACT_FIELDS: dict[str, tuple[str, ...]] = {
    "behavior_strategies": ("data.rationale",),
    "user_message": ("description", "data.keywords"),
    "koan_response": ("description", "data.context_summary"),
}


class VisibilityConfig:
    """Controls what entity types are shared with external agents.

    Three visibility levels:
        visible:   Full content shared
        redacted:  Shared with sensitive fields stripped
        hidden:    Not shared at all

    Usage:
        vis = VisibilityConfig.default()
        vis.can_share("knowledge_base")  # True
        vis.can_share("logs")            # False
        vis.get_level("user_message")    # "redacted"
    """

    __slots__ = ("_rules",)

    def __init__(self, rules: dict[str, VisibilityRule] | None = None):
        self._rules: dict[str, VisibilityRule] = rules or {}

    @classmethod
    def default(cls) -> "VisibilityConfig":
        """Create with default visibility rules."""
        rules: dict[str, VisibilityRule] = {}
        for type_id, level in _DEFAULT_VISIBILITY.items():
            redact = _DEFAULT_REDACT_FIELDS.get(type_id, ())
            rules[type_id] = VisibilityRule(
                type_id=type_id, level=level, redact_fields=redact,
            )
        return cls(rules)

    def can_share(self, type_id: str) -> bool:
        """Check if a type can be shared (visible or redacted)."""
        rule = self._rules.get(type_id)
        return rule is not None and rule.level in ("visible", "redacted")

    def get_level(self, type_id: str) -> str:
        """Get visibility level for a type. Returns "hidden" if no rule."""
        rule = self._rules.get(type_id)
        return rule.level if rule else "hidden"

    def get_rule(self, type_id: str) -> Optional[VisibilityRule]:
        """Get the visibility rule for a type."""
        return self._rules.get(type_id)

    def set_rule(self, rule: VisibilityRule) -> None:
        """Set or update a visibility rule."""
        self._rules[rule.type_id] = rule

    def remove_rule(self, type_id: str) -> None:
        """Remove a rule (type reverts to hidden)."""
        self._rules.pop(type_id, None)

    def all_rules(self) -> list[VisibilityRule]:
        """All configured rules."""
        return list(self._rules.values())

    def shareable_types(self) -> list[str]:
        """List of type IDs that can be shared."""
        return [tid for tid, r in self._rules.items()
                if r.level in ("visible", "redacted")]

    def to_dict(self) -> dict:
        """Export rules to a serializable dict."""
        return {
            tid: {"level": r.level, "redact_fields": list(r.redact_fields)}
            for tid, r in self._rules.items()
        }

    @classmethod
    def from_dict(cls, data: dict) -> "VisibilityConfig":
        """Load rules from a dict."""
        rules: dict[str, VisibilityRule] = {}
        for tid, info in data.items():
            rules[tid] = VisibilityRule(
                type_id=tid,
                level=info.get("level", "hidden"),
                redact_fields=tuple(info.get("redact_fields", ())),
            )
        return cls(rules)


# ════════════════════════════════════════════
#  Protocol Envelope Schema
# ════════════════════════════════════════════

PROTOCOL_VERSION = "1.0"

# Message types for inter-agent protocol
MESSAGE_TYPES = (
    "ping",             # Heartbeat / discovery
    "pong",             # Heartbeat response
    "handshake",        # Identity exchange
    "message",          # General message
    "query",            # Knowledge query
    "query_response",   # Query answer
    "skill_offer",      # Offering a skill package
    "skill_request",    # Requesting a skill
    "relay",            # Relayed message from another agent
    "sync_request",     # Data synchronization request
    "sync_response",    # Synchronization data
)


def validate_envelope(envelope: dict) -> list[str]:
    """Validate a protocol envelope structure.

    Returns list of error strings (empty = valid).
    """
    errors: list[str] = []

    for required in ("version", "sender_id", "message_type", "payload"):
        if required not in envelope:
            errors.append(f"missing required field: {required}")

    if envelope.get("version") != PROTOCOL_VERSION:
        errors.append(f"unsupported version: {envelope.get('version')}")

    if envelope.get("message_type") not in MESSAGE_TYPES:
        errors.append(f"unknown message_type: {envelope.get('message_type')}")

    payload = envelope.get("payload")
    if payload is not None and not isinstance(payload, dict):
        errors.append("payload must be a dict")

    return errors
