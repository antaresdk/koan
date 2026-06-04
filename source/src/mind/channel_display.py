"""User-facing channel list labels (preview/icon sanitization)."""

from __future__ import annotations

import re

_DEBUG_PREVIEW_RE = re.compile(
    r"readiness\s+bootstrap|score=\d+(?:\.\d+)?|pushed=\d+|skipped=\d+",
    re.IGNORECASE,
)

_CATEGORY_ICONS: dict[str, str] = {
    "koan": "🧠",
    "people": "👥",
    "resources": "📰",
    "services": "🔧",
    "koans": "🤝",
}

_DEFAULT_ICON = "💬"


def sanitize_channel_preview(text: object) -> str:
    """Hide internal telemetry from channel list previews."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if _DEBUG_PREVIEW_RE.search(raw):
        return ""
    lowered = raw.lower()
    if lowered.startswith("readiness ") or lowered == "readiness":
        return ""
    return raw


def sanitize_channel_icon(icon: object, category: str = "") -> str:
    """Replace broken placeholder glyphs with category defaults."""
    token = str(icon or "").strip()
    if token and token not in {"??", "?"}:
        return token
    cat = str(category or "").strip().lower()
    return _CATEGORY_ICONS.get(cat, _DEFAULT_ICON)


def clip_channel_preview(text: object, max_len: int = 200) -> str:
    """Sanitize and clip preview for sidebar cards."""
    clean = sanitize_channel_preview(text)
    if not clean:
        return ""
    limit = max(1, int(max_len))
    if len(clean) <= limit:
        return clean
    if limit == 1:
        return "…"
    return clean[: limit - 1].rstrip() + "…"
