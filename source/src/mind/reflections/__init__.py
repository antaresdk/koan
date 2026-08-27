"""
Koan Reflections — пакет.

Фасад: re-export KoanReflections для обратной совместимости.
``from reflections import KoanReflections`` продолжает работать.
"""

from .engine import KoanReflections  # noqa: F401
from .balancer import CognitiveBalancer  # noqa: F401
from .mode_registry import MODE_REGISTRY, ModeHandler  # noqa: F401

# Backward-compatible alias (StackManager → CognitiveBalancer).
StackManager = CognitiveBalancer

__all__ = ["KoanReflections", "CognitiveBalancer", "StackManager", "MODE_REGISTRY", "ModeHandler"]
