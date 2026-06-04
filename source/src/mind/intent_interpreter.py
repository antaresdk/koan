"""
IntentInterpreter — Этап M: Robotics natural language → device commands.

Translates natural language intents into structured robot commands.
Works with robot_device, robot_command, and robot_network entity types.

Architecture:
    IntentInterpreter:   NL → structured command
    CommandTemplate:     Predefined command patterns
    DeviceCapability:    What a device can do

Usage:
    from intent_interpreter import IntentInterpreter, CommandTemplate

    interpreter = IntentInterpreter(entity_manager)
    cmd = interpreter.interpret("move the arm to position 5,10")
    # → {"device_type": "arm", "command_type": "move", "parameters": {"x": 5, "y": 10}}
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence


# ════════════════════════════════════════════
#  Data Structures
# ════════════════════════════════════════════

@dataclass(frozen=True, slots=True)
class DeviceCapability:
    """A capability advertised by a robot device.

    Attributes:
        name:       Capability name (e.g. "move", "sense", "rotate").
        params:     Parameter definitions {name: type_str}.
        description: Human-readable description.
    """
    name: str
    params: dict[str, str] = field(default_factory=dict)
    description: str = ""


@dataclass(frozen=True, slots=True)
class CommandTemplate:
    """Template for a structured robot command.

    Attributes:
        command_type:   Command classification (move, rotate, sense, custom).
        device_type:    Target device type (arm, rover, drone, sensor, ...).
        pattern:        Regex pattern for matching natural language.
        param_names:    Names of regex groups → command parameters.
        description:    What this command does.
    """
    command_type: str
    device_type: str = ""
    pattern: str = ""
    param_names: tuple[str, ...] = ()
    description: str = ""


@dataclass(slots=True)
class InterpretedCommand:
    """Result of intent interpretation.

    Attributes:
        device_type:    Target device type.
        command_type:   Command classification.
        parameters:     Extracted parameters.
        confidence:     Confidence score (0.0-1.0).
        raw_intent:     Original natural language input.
        matched_template: Template that matched (if any).
    """
    device_type: str = ""
    command_type: str = "custom"
    parameters: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    raw_intent: str = ""
    matched_template: str = ""

    def to_entity_data(self) -> dict:
        """Convert to data suitable for robot_command entity."""
        return {
            "device_type": self.device_type,
            "command_type": self.command_type,
            "parameters": self.parameters,
            "confidence": self.confidence,
            "raw_intent": self.raw_intent,
        }


@dataclass(frozen=True, slots=True)
class InterpretedChannelSendIntent:
    """Natural-language channel send intent for the MVP runtime."""

    target_ref: str
    message_text: str = ""
    raw_intent: str = ""
    confidence: float = 0.0
    target_phrase: str = ""
    missing: tuple[str, ...] = ()

    def intent_summary(self) -> str:
        return f"text={self.message_text.strip()}"


_SEND_INTENT_RE = re.compile(
    r"\b(send|reply|draft|ask|отправ\w*|ответ\w*|напиш\w*|спрос\w*)\b",
    re.IGNORECASE,
)
_TEXT_MARKER_RE = re.compile(r"\b(?:text|message)\s*=\s*(?P<message>.+)$", re.IGNORECASE | re.DOTALL)
_TARGET_SEPARATOR_RE = re.compile(r"\s+(?:to|into|in|в|на|для)\s+", re.IGNORECASE)
_ASK_TARGET_FIRST_RE = re.compile(
    r"^(?:ask|спроси|спросить|напиши|напишите)\s+(?P<target>\S+)\s+(?P<message>.+)$",
    re.IGNORECASE | re.DOTALL,
)


def interpret_channel_send_intent(text: str) -> InterpretedChannelSendIntent | None:
    """Classify natural channel-send phrasing for MVPRuntime.

    The classifier is intentionally conservative: it only recognizes direct
    send/reply/draft/ask shapes and returns a target ref plus message text.
    Actual side effects still happen only after MVPRuntime creates an approval
    draft and the GUI approval path sends it.
    """
    raw = str(text or "").strip()
    if not raw or not _SEND_INTENT_RE.search(raw):
        return None

    target_phrase = ""
    message = ""

    marker = _TEXT_MARKER_RE.search(raw)
    if marker:
        message = _clean_message(marker.group("message"))
        target_phrase = _last_explicit_target_phrase(raw[: marker.start()])
    else:
        target_phrase, message = _split_send_target_and_message(raw)

    target_ref = _target_phrase_to_channel_ref(target_phrase)
    missing = []
    if not target_phrase.strip():
        missing.append("target")
    if not message.strip():
        missing.append("text")
    return InterpretedChannelSendIntent(
        target_ref=target_ref,
        message_text=message.strip(),
        raw_intent=raw,
        confidence=0.78 if target_phrase.strip() else 0.55,
        target_phrase=target_phrase.strip(),
        missing=tuple(missing),
    )


def _split_send_target_and_message(text: str) -> tuple[str, str]:
    stripped = str(text or "").strip()
    ask_match = _ASK_TARGET_FIRST_RE.match(stripped)
    if ask_match:
        return ask_match.group("target"), _clean_message(ask_match.group("message"))

    separators = list(_TARGET_SEPARATOR_RE.finditer(stripped))
    if separators:
        separator = separators[-1]
        before = stripped[: separator.start()].strip()
        after = stripped[separator.end():].strip()
        target_phrase, suffix_message = _split_target_suffix_message(after)
        message = suffix_message or _strip_send_prefix(before)
        if _is_reply_placeholder(message):
            message = ""
        return target_phrase, _clean_message(message)

    return _last_explicit_target_phrase(stripped), ""


def _split_target_suffix_message(text: str) -> tuple[str, str]:
    value = str(text or "").strip()
    if ":" in value and not re.match(r"^[a-z][a-z0-9_+-]*:", value, re.IGNORECASE):
        target, message = value.split(":", 1)
        return target.strip(), _clean_message(message)
    return value, ""


def _strip_send_prefix(text: str) -> str:
    value = str(text or "").strip()
    value = re.sub(
        r"^(send|reply|draft|ask|отправ\w*|ответ\w*|напиш\w*|спрос\w*)\s+",
        "",
        value,
        flags=re.IGNORECASE,
    ).strip()
    value = re.sub(r"^(a\s+)?(?:response|reply)\s*", "", value, flags=re.IGNORECASE).strip()
    return value


def _is_reply_placeholder(text: str) -> bool:
    token = re.sub(r"\s+", " ", str(text or "").strip().lower())
    return token in {"", "last message", "to last message", "response", "reply"}


def _clean_message(text: str) -> str:
    return str(text or "").strip().strip(" \t\r\n'\"")


def _last_explicit_target_phrase(text: str) -> str:
    words = [part.strip(" ?!.,;\"'") for part in str(text or "").split()]
    stop_words = {
        "send", "reply", "draft", "ask", "text", "message", "отправь", "отправить",
        "ответь", "напиши", "спроси", "в", "to", "in", "into", "для", "на",
    }
    for word in reversed([w for w in words if w]):
        if word.lower() in stop_words:
            continue
        if ":" in word or word.startswith("@") or _looks_like_channel_slug(word):
            return word
    return ""


def _target_phrase_to_channel_ref(phrase: str) -> str:
    value = str(phrase or "").strip().strip(" ?!.,;\"'")
    value = re.sub(r"^(channel|chat|канал|чат)\s+", "", value, flags=re.IGNORECASE).strip()
    explicit_person = bool(re.match(r"^(person|персона|человек)\s+", value, re.IGNORECASE))
    value = re.sub(r"^(person|персона|человек)\s+", "", value, flags=re.IGNORECASE).strip()
    if not value:
        return "telegram:primary"
    if ":" in value:
        return value
    if value.startswith("@"):
        return f"telegram:{value}"
    if explicit_person or _looks_like_person_name(value):
        return f"person:{value}"
    return f"telegram:primary:{_channel_slug(value)}"


def _looks_like_channel_slug(value: str) -> bool:
    token = str(value or "").strip()
    return bool(re.match(r"^[a-z0-9][a-z0-9_.-]*_[a-z0-9_.-]*$", token, re.IGNORECASE))


def _looks_like_person_name(value: str) -> bool:
    token = str(value or "").strip()
    if not token or any(ch in token for ch in "@:_/\\") or " " in token:
        return False
    if _looks_like_channel_slug(token):
        return False
    return token[:1].isupper()


def _channel_slug(value: str) -> str:
    token = re.sub(r"\s+", "_", str(value or "").strip())
    token = re.sub(r"[^0-9A-Za-zА-Яа-я_.-]+", "", token)
    return token or "primary"


# ════════════════════════════════════════════
#  Default Templates
# ════════════════════════════════════════════

DEFAULT_TEMPLATES: tuple[CommandTemplate, ...] = (
    CommandTemplate(
        command_type="move",
        device_type="arm",
        pattern=r"(?:move|position)\s+(?:the\s+)?arm\s+(?:to\s+)?(?P<x>[\d.]+)[,\s]+(?P<y>[\d.]+)",
        param_names=("x", "y"),
        description="Move robotic arm to X,Y position",
    ),
    CommandTemplate(
        command_type="rotate",
        device_type="arm",
        pattern=r"rotate\s+(?:the\s+)?arm\s+(?:by\s+)?(?P<degrees>[\d.]+)\s*(?:degrees?)?",
        param_names=("degrees",),
        description="Rotate arm by N degrees",
    ),
    CommandTemplate(
        command_type="move",
        device_type="rover",
        pattern=r"(?:drive|move)\s+(?:the\s+)?rover\s+(?P<direction>forward|backward|left|right)\s*(?P<distance>[\d.]+)?",
        param_names=("direction", "distance"),
        description="Drive rover in a direction",
    ),
    CommandTemplate(
        command_type="sense",
        device_type="sensor",
        pattern=r"(?:read|sense|measure)\s+(?:the\s+)?(?P<sensor_type>temperature|humidity|light|distance|pressure)",
        param_names=("sensor_type",),
        description="Read a sensor value",
    ),
    CommandTemplate(
        command_type="custom",
        device_type="",
        pattern=r"(?:execute|run)\s+(?P<command>.+)",
        param_names=("command",),
        description="Execute a custom command",
    ),
)


# ════════════════════════════════════════════
#  IntentInterpreter
# ════════════════════════════════════════════

class IntentInterpreter:
    """Translates natural language intents to structured robot commands.

    Uses regex-based template matching (can be upgraded to LLM-based
    interpretation in production).

    Args:
        entity_manager:  Optional EntityManager for device lookup.
        templates:       Custom command templates (default: DEFAULT_TEMPLATES).
    """

    __slots__ = ("_em", "_templates")

    def __init__(
        self,
        entity_manager=None,
        *,
        templates: Sequence[CommandTemplate] = DEFAULT_TEMPLATES,
    ):
        self._em = entity_manager
        self._templates = list(templates)

    # ── Template management ──

    def add_template(self, template: CommandTemplate) -> None:
        """Add a command template."""
        self._templates.append(template)

    @property
    def templates(self) -> list[CommandTemplate]:
        """Current command templates."""
        return list(self._templates)

    # ── Interpretation ──

    def interpret(self, text: str) -> InterpretedCommand:
        """Interpret a natural language intent.

        Args:
            text: Natural language command text.

        Returns:
            InterpretedCommand with parsed parameters.
        """
        text_lower = text.strip().lower()

        for template in self._templates:
            if not template.pattern:
                continue

            match = re.search(template.pattern, text_lower, re.IGNORECASE)
            if match:
                params = {}
                for name in template.param_names:
                    val = match.group(name) if name in match.groupdict() else None
                    if val is not None:
                        # Try to convert numeric values
                        try:
                            params[name] = float(val) if '.' in val else int(val)
                        except (ValueError, TypeError):
                            params[name] = val

                return InterpretedCommand(
                    device_type=template.device_type,
                    command_type=template.command_type,
                    parameters=params,
                    confidence=0.8,  # template match = 0.8
                    raw_intent=text,
                    matched_template=template.description,
                )

        # No template matched → custom command
        return InterpretedCommand(
            device_type="",
            command_type="custom",
            parameters={"raw": text},
            confidence=0.2,
            raw_intent=text,
        )

    # ── Device lookup ──

    def get_available_devices(self) -> list[dict]:
        """Get available robot devices from entity store.

        Returns list of device entries.
        """
        if not self._em:
            return []

        result = self._em.list_entries("robot_device", limit=50, fields=["*"])
        if not result or not result.get("success"):
            return []
        return result.get("items", [])

    def find_device_for_command(self, cmd: InterpretedCommand) -> Optional[dict]:
        """Find a suitable device for a command.

        Matches by device_type from available devices.
        Returns the first matching device or None.
        """
        devices = self.get_available_devices()
        for device in devices:
            data = device.get("data", {}) or {}
            if data.get("device_type") == cmd.device_type:
                return device
            if data.get("status") == "online" and cmd.device_type == "":
                return device
        return None

    # ── RG-13: capability resolution via resource graph ──

    # Mapping of intent kinds (command_type or device_type) to
    # graph capability names. Extend as new device types are added.
    _INTENT_CAPABILITY_MAP: dict[str, str] = {
        "move": "move",
        "rotate": "rotate",
        "sense": "sense",
        "screenshot": "screenshot",
        "gesture": "gesture",
        "command": "command",
        "arm": "move",
        "rover": "move",
        "drone": "move",
        "sensor": "sense",
    }

    def resolve_capability(self, intent_kind: str) -> list[dict]:
        """Resolve an intent kind to graph nodes that advertise the capability.

        Args:
            intent_kind: command_type, device_type, or capability name.

        Returns:
            List of node dicts (from device_nodes / resource_nodes) whose
            ``data.capabilities`` includes the resolved capability. Empty
            if no entity manager, no capability mapping, or no matches.
        """
        if not self._em or not intent_kind:
            return []
        cap = self._INTENT_CAPABILITY_MAP.get(
            str(intent_kind).strip().lower(),
            str(intent_kind).strip().lower(),
        )
        try:
            from primitive_library import (  # type: ignore[import-not-found]
                find_nodes_with_capability,
            )
        except Exception:
            try:
                from .primitive_library import (  # type: ignore[no-redef]
                    find_nodes_with_capability,
                )
            except Exception:
                return []
        try:
            return find_nodes_with_capability(self._em, cap)
        except Exception:
            return []
