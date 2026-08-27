"""Stub: resource-connector vision login (Excluded-tier; not shipped publicly).

`rc_vision_login` belongs to the resource-connector family, which is not part
of the open-source build. A couple of Core tools re-export tiny helpers from
here, so this stub keeps those imports clean.
"""

from __future__ import annotations

from _oss_stub import OSSStub


class VisionLoginMixin(OSSStub):
    """No-op mixin. Vision-driven login is not shipped publicly."""


def _norm_bool(value=None, *args, **kwargs) -> bool:
    """Permissive truthiness helper mirroring the private re-export."""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y"}
    return bool(value)
