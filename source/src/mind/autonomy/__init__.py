"""Autonomy package — Phase 1+ modules built behind feature flags.

Each module is a standalone unit with explicit DI (entity_manager,
предметные сервисы, etc.). Wiring into the reflections background cycle is
intentionally deferred so the modules can be enabled per phase via
feature flags without disturbing the existing background loop.
"""
