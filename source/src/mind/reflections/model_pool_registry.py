"""
model_pool_registry.py — ModelPoolRegistry: реестр пулов моделей (round-robin + rate-limit).

Ответственность — изолированный слой пулов, независимый от планировщика режимов.
Содержит:
  - pools: Dict[pool_name → {"models": [profile_key,...], "index": int, "timeout": int,
                             "model_timeouts": {profile_key: int}}]
  - _rate_limits: Dict[profile_key → monotonic_deadline]

Используется:
  - StackManager (balancer.py) через делегаты для обратной совместимости
  - PoolProvider (llm_provider.py) через bind(resolver, factory)
  - gui_handlers/settings.py — чтение/запись конфигурации пулов
"""

import time
from typing import Dict, Optional, Tuple


class ModelPoolRegistry:
    """Реестр пулов моделей: round-robin + rate-limit cooldown."""

    def __init__(self):
        self.pools: Dict[str, dict] = {}
        self._rate_limits: Dict[str, float] = {}

    # ── Rate-limit ──

    def mark_rate_limited(self, profile_key: str, cooldown: float = 60.0):
        """Пометить профиль как rate-limited на `cooldown` секунд."""
        self._rate_limits[profile_key] = time.monotonic() + cooldown

    def is_rate_limited(self, profile_key: str) -> bool:
        """Проверить, активен ли cooldown. Очищает истёкшие записи."""
        until = self._rate_limits.get(profile_key, 0)
        if until and time.monotonic() < until:
            return True
        self._rate_limits.pop(profile_key, None)
        return False

    # ── Round-robin resolve ──

    def resolve(self, pool_name: str,
                skip_rate_limited: bool = False
                ) -> Optional[Tuple[str, int]]:
        """Получить следующую модель из пула (round-robin) и сдвинуть индекс.

        Args:
            pool_name: имя пула
            skip_rate_limited: пропускать модели в cooldown

        Returns:
            (profile_key, pool_timeout) или None если пул пуст/не найден
            или все модели в cooldown.
        """
        pool = self.pools.get(pool_name)
        if not pool:
            return None
        models = pool.get("models", [])
        if not models:
            return None

        start_idx = pool.get("index", 0) % len(models)
        for i in range(len(models)):
            idx = (start_idx + i) % len(models)
            profile_key = models[idx]
            if skip_rate_limited and self.is_rate_limited(profile_key):
                continue
            pool["index"] = (idx + 1) % len(models)
            model_timeouts = pool.get("model_timeouts", {})
            pool_timeout = model_timeouts.get(
                profile_key, pool.get("timeout", 45))
            return (profile_key, pool_timeout)
        return None
