"""Stub: identity bus (Excluded-tier; not in the open-source build)."""

from __future__ import annotations

from _oss_stub import OSSStub


class IdentityBus(OSSStub):
    """No-op identity bus. The identity graph is not shipped publicly."""

    _instance = None

    @classmethod
    def instance(cls) -> "IdentityBus":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance
