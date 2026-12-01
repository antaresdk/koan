"""Channel adapter plugin skeleton builder (M2.4).

``build_channel_adapter_plugin(spec) -> str`` takes a spec dict and returns
a ready-to-write Python source file implementing a CHANNEL_ADAPTER plugin.
The output file, once dropped into ``build/instruments/created/`` and picked
up by :class:`PluginLoader`, registers as a channel adapter via the same
machinery used by the hand-written RSS/Slack/Discord/Telegram-Bot plugins.

This is the engine behind the ``channel_adapter_create`` tool exposed to
Koan — it lets the model author new channel adapters from a compact spec,
instead of writing the whole boilerplate by hand.

Spec keys (all required unless noted):

* ``name``             — snake_case plugin id, e.g. ``channel_adapter_mastodon``
* ``channel_key``      — ``<type>:<variant>`` id, e.g. ``mastodon:main``
* ``channel_title``    — human title
* ``channel_type``     — short type string
* ``channel_category`` — grouping (``messaging`` / ``feeds`` / …)
* ``channel_icon``     — emoji
* ``description``      — TOOL_DESCRIPTION
* ``can_fetch``        — bool, default True
* ``can_send``         — bool, default False
* ``needs_auth``       — bool, default False
* ``tool_args``        — dict {arg_name: description} (optional)
* ``tags``             — list[str] (optional; always extended with adapter/channel)
* ``fetch_body``       — optional body for ``fetch_events`` (Python statements,
                          must build ``events`` list and ``next_cursor`` string)
* ``send_body``        — optional body for ``execute('send')`` (must set
                          ``_send_result`` to an ExecuteResult)
* ``instructions``     — optional text for TOOL_INSTRUCTIONS
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List


# ════════════════════════════════════════════════════
#  Validation
# ════════════════════════════════════════════════════

_NAME_RE        = re.compile(r"^[a-z][a-z0-9_]*$")
_CHANNEL_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*:[a-z0-9_]+$")

_REQUIRED_KEYS = (
    "name", "channel_key", "channel_title", "channel_type",
    "channel_category", "channel_icon", "description",
)


class SpecError(ValueError):
    """Raised when a channel adapter spec is malformed."""


def validate_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Return a normalized copy of ``spec`` or raise :class:`SpecError`."""
    if not isinstance(spec, dict):
        raise SpecError("spec must be a dict")

    # Required keys.
    for key in _REQUIRED_KEYS:
        value = spec.get(key)
        if not value or not isinstance(value, str) or not value.strip():
            raise SpecError(f"missing or empty required key: {key!r}")

    name = spec["name"].strip()
    if not _NAME_RE.match(name):
        raise SpecError(f"name {name!r} must match [a-z][a-z0-9_]*")

    channel_key = spec["channel_key"].strip()
    if not _CHANNEL_KEY_RE.match(channel_key):
        raise SpecError(
            f"channel_key {channel_key!r} must be '<type>:<variant>' "
            "(lowercase, underscores, colon separator)"
        )

    channel_type = spec["channel_type"].strip()
    if not _NAME_RE.match(channel_type):
        raise SpecError(f"channel_type {channel_type!r} must match [a-z][a-z0-9_]*")

    can_fetch  = bool(spec.get("can_fetch", True))
    can_send   = bool(spec.get("can_send", False))
    needs_auth = bool(spec.get("needs_auth", False))

    if not (can_fetch or can_send):
        raise SpecError("at least one of can_fetch/can_send must be True")

    tool_args = spec.get("tool_args") or {}
    if not isinstance(tool_args, dict):
        raise SpecError("tool_args must be a dict of {name: description}")
    # Check all keys + values are strings.
    for k, v in tool_args.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise SpecError("tool_args entries must be {str: str}")

    tags = list(spec.get("tags") or [])
    if not all(isinstance(t, str) for t in tags):
        raise SpecError("tags must be list of strings")
    # Always include adapter/channel + the channel_type itself.
    auto_tags = ["channel", "adapter", channel_type]
    merged_tags: List[str] = []
    for t in auto_tags + tags:
        if t and t not in merged_tags:
            merged_tags.append(t)

    return {
        "name":              name,
        "channel_key":       channel_key,
        "channel_title":     spec["channel_title"].strip(),
        "channel_type":      channel_type,
        "channel_category":  spec["channel_category"].strip(),
        "channel_icon":      spec["channel_icon"].strip(),
        "description":       spec["description"].strip(),
        "can_fetch":         can_fetch,
        "can_send":          can_send,
        "needs_auth":        needs_auth,
        "tool_args":         tool_args,
        "tags":              merged_tags,
        "fetch_body":        spec.get("fetch_body") or "",
        "send_body":         spec.get("send_body") or "",
        "instructions":      (spec.get("instructions") or "").strip(),
    }


# ════════════════════════════════════════════════════
#  Rendering
# ════════════════════════════════════════════════════

_HEADER = '''\
"""Channel adapter plugin: {name}.

{description}

Generated by channel_adapter_create (M2.4).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

# ════════════════════════════════════════════
#  Plugin / channel descriptors
# ════════════════════════════════════════════

TOOL_NAME         = {name_q}
TOOL_DESCRIPTION  = {description_q}
TOOL_SHORT_DESCRIPTION = {short_q}
TOOL_ARGS         = {tool_args_json}
TOOL_TAGS         = {tags_json}
'''

_INSTRUCTIONS_BLOCK = 'TOOL_INSTRUCTIONS = {instructions_q}\n'

_CHANNEL_BLOCK = '''
CHANNEL_KEY      = {channel_key_q}
CHANNEL_TITLE    = {channel_title_q}
CHANNEL_TYPE     = {channel_type_q}
CHANNEL_CATEGORY = {channel_category_q}
CHANNEL_ICON     = {channel_icon_q}


# ════════════════════════════════════════════
#  Adapter
# ════════════════════════════════════════════

class {class_name}:
    channel_type = CHANNEL_TYPE

    def __init__(self, koan=None):
        self.koan = koan

    def describe_capabilities(self):
        try:
            from channels.protocol import Capabilities
            return Capabilities(
                can_fetch={can_fetch},
                can_send={can_send},
                needs_auth={needs_auth},
            )
        except Exception:
            return {{
                "can_fetch": {can_fetch}, "can_send": {can_send},
                "needs_auth": {needs_auth},
            }}
'''

_FETCH_STUB = '''
    def fetch_events(self, cursor: str = "", limit: int = 50):
        from channels.protocol import FetchedEvents
        events: list = []
        next_cursor = cursor or ""
{fetch_body_indented}
        return FetchedEvents(events=events, next_cursor=next_cursor, has_more=False)
'''

_FETCH_OFF = '''
    def fetch_events(self, cursor: str = "", limit: int = 50):
        from channels.protocol import FetchedEvents
        return FetchedEvents(events=[], next_cursor=cursor or "", has_more=False)
'''

_EXECUTE_STUB = '''
    def execute(self, command: str, args: Optional[Dict[str, Any]] = None):
        from channels.protocol import ExecuteResult
        args = args or {{}}
        if command != "send":
            return ExecuteResult(success=False, error=f"unsupported command: {{command}}")
        _send_result: Optional[ExecuteResult] = None
{send_body_indented}
        if _send_result is None:
            _send_result = ExecuteResult(success=False, error="send_body did not produce a result")
        return _send_result
'''

_EXECUTE_OFF = '''
    def execute(self, command: str, args: Optional[Dict[str, Any]] = None):
        from channels.protocol import ExecuteResult
        return ExecuteResult(success=False, error=f"channel does not support {{command!r}}")
'''

_FOOTER = '''

# ════════════════════════════════════════════
#  Factory + one-off tool entry
# ════════════════════════════════════════════

def create_channel_adapter(koan=None):
    return {class_name}(koan=koan)


def run(**kwargs) -> dict:
    adapter = {class_name}(koan=kwargs.get("koan"))
    caps = adapter.describe_capabilities()
    d = caps.to_dict() if hasattr(caps, "to_dict") else caps
    return {{
        "success": True,
        "channel_key": CHANNEL_KEY,
        "capabilities": d,
        "hint": "use execute('send') or fetch_events() through ChannelRegistry",
    }}
'''


def _class_name(plugin_name: str) -> str:
    """``channel_adapter_mastodon`` → ``ChannelAdapterMastodon``."""
    parts = plugin_name.split("_")
    return "".join(p.capitalize() for p in parts if p) or "ChannelAdapter"


def _indent(body: str, spaces: int = 8) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in body.splitlines())


def build_channel_adapter_plugin(spec: Dict[str, Any]) -> str:
    """Render a full plugin .py source string from ``spec``.

    Raises :class:`SpecError` if the spec is malformed.
    """
    norm = validate_spec(spec)
    class_name = _class_name(norm["name"])

    parts: List[str] = []

    parts.append(_HEADER.format(
        name             = norm["name"],
        description      = norm["description"],
        name_q           = json.dumps(norm["name"]),
        description_q    = json.dumps(norm["description"], ensure_ascii=False),
        short_q          = json.dumps(norm["description"][:80], ensure_ascii=False),
        tool_args_json   = _format_dict_literal(norm["tool_args"]),
        tags_json        = _format_list_literal(norm["tags"]),
    ))
    if norm["instructions"]:
        parts.append(_INSTRUCTIONS_BLOCK.format(
            instructions_q = json.dumps(norm["instructions"], ensure_ascii=False),
        ))

    parts.append(_CHANNEL_BLOCK.format(
        channel_key_q      = json.dumps(norm["channel_key"]),
        channel_title_q    = json.dumps(norm["channel_title"], ensure_ascii=False),
        channel_type_q     = json.dumps(norm["channel_type"]),
        channel_category_q = json.dumps(norm["channel_category"], ensure_ascii=False),
        channel_icon_q     = json.dumps(norm["channel_icon"], ensure_ascii=False),
        class_name         = class_name,
        can_fetch          = norm["can_fetch"],
        can_send           = norm["can_send"],
        needs_auth         = norm["needs_auth"],
    ))

    if norm["can_fetch"]:
        body = norm["fetch_body"] or "# TODO: populate events / advance next_cursor"
        parts.append(_FETCH_STUB.format(fetch_body_indented=_indent(body, 8)))
    else:
        parts.append(_FETCH_OFF)

    if norm["can_send"]:
        body = norm["send_body"] or (
            '# TODO: fill _send_result = ExecuteResult(success=True, result=...)'
        )
        parts.append(_EXECUTE_STUB.format(send_body_indented=_indent(body, 8)))
    else:
        parts.append(_EXECUTE_OFF)

    parts.append(_FOOTER.format(class_name=class_name))

    return "".join(parts)


# ════════════════════════════════════════════════════
#  Helpers
# ════════════════════════════════════════════════════

def _format_dict_literal(d: Dict[str, str]) -> str:
    """Render ``{...}`` with string keys/values preserving unicode."""
    if not d:
        return "{}"
    items = ",\n".join(
        f"    {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}"
        for k, v in d.items()
    )
    return "{\n" + items + ",\n}"


def _format_list_literal(items: List[str]) -> str:
    if not items:
        return "[]"
    return "[" + ", ".join(json.dumps(t, ensure_ascii=False) for t in items) + "]"
