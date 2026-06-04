"""Self-health processor — сервисная половина KSL (Phase 0.6).

Принимает SelfHealthSample из подсистем (vector_store, agent_executor,
prediction, perception) и:

1. Пишет события `self_health_signal` в существующий signal_window.
2. Накапливает «red minutes» в персистентный JSON-журнал
   ``<data_root>/_health/red_minutes.json`` (по дням).
3. Отдаёт метрику ``self_health_red_minutes_per_day`` для dashboard
   и для hypothesis gate (Phase 9).

Без LLM-вызовов и без внешних зависимостей. Не пишет в entity_store —
сэмплы это горячий сигнал, а долгоживущие выводы оформляются как
сущности `self_goal(kind=self_health)` отдельным движком (Phase 1+).
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import SelfHealthSample


_RED_MINUTES_FILENAME = "red_minutes.json"
_HEALTH_DIRNAME = "_health"
_SIGNAL_KIND = "self_health_signal"


class SelfHealthProcessor:
    """Тонкий сервис, который собирает self-health сэмплы.

    Использование:
        proc = SelfHealthProcessor(
            data_root=Path("build/data"),
            signal_window_writer=signal_window.write,
        )
        proc.record(SelfHealthSample(
            ts=time.time(),
            component="vector_store",
            metric="error_rate",
            value=0.12,
            level="yellow",
        ))
        proc.red_minutes_today()  # → float
    """

    def __init__(
        self,
        data_root: str | Path,
        signal_window_writer: Optional[Callable[..., Any]] = None,
        *,
        device_id: str = "self",
    ) -> None:
        self._root = Path(data_root) / _HEALTH_DIRNAME
        self._path = self._root / _RED_MINUTES_FILENAME
        self._signal_writer = signal_window_writer
        self._device_id = device_id
        self._lock = threading.RLock()
        # In-memory: {date_iso: {"red_minutes": float, "last_red_ts": float}}
        self._cache: dict[str, dict[str, float]] | None = None
        # Последний наблюдённый момент состояния red — чтобы корректно
        # копить «red minutes» как разности между последовательными
        # сэмплами одного и того же дня.
        self._last_red_ts: float | None = None

    # ── persistence ──
    def _load(self) -> dict[str, dict[str, float]]:
        if self._cache is not None:
            return self._cache
        if not self._path.exists():
            self._cache = {}
            return self._cache
        try:
            with open(self._path, "r", encoding="utf-8-sig") as f:
                self._cache = json.load(f)
        except (json.JSONDecodeError, OSError):
            self._cache = {}
        return self._cache

    def _save(self, data: dict[str, dict[str, float]]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(self._path)
        self._cache = data

    @staticmethod
    def _date_key(ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()

    # ── public ──
    def record(self, sample: SelfHealthSample) -> None:
        """Принять один self-health сэмпл."""
        with self._lock:
            # 1) signal_window — горячий поток
            if self._signal_writer is not None:
                payload = asdict(sample)
                try:
                    self._signal_writer(
                        kind=_SIGNAL_KIND,
                        ts=sample.ts,
                        source_device_id=self._device_id,
                        payload=payload,
                    )
                except TypeError:
                    # Fallback: простой dict-writer (для тестов/mocks).
                    self._signal_writer(payload)

            # 2) красная зона — копим минуты
            if sample.level == "red":
                data = dict(self._load())
                key = self._date_key(sample.ts)
                day = dict(data.get(key, {"red_minutes": 0.0, "last_red_ts": 0.0}))
                last = float(day.get("last_red_ts") or 0.0)
                if last > 0.0 and sample.ts > last:
                    delta_min = max(0.0, (sample.ts - last) / 60.0)
                    # Cap единичного приращения в 5 минут — защита от
                    # больших разрывов между сэмплами.
                    day["red_minutes"] = float(day.get("red_minutes", 0.0)) + min(delta_min, 5.0)
                day["last_red_ts"] = float(sample.ts)
                data[key] = day
                self._save(data)

    def red_minutes_today(self, *, now_ts: Optional[float] = None) -> float:
        """Вернуть `self_health_red_minutes_per_day` за сегодня (UTC)."""
        with self._lock:
            ts = now_ts if now_ts is not None else time.time()
            key = self._date_key(ts)
            data = self._load()
            return float((data.get(key) or {}).get("red_minutes", 0.0))

    def red_minutes_for(self, day_iso: str) -> float:
        """Вернуть `red_minutes` за конкретный день (формат YYYY-MM-DD)."""
        with self._lock:
            data = self._load()
            return float((data.get(day_iso) or {}).get("red_minutes", 0.0))


__all__ = ["SelfHealthProcessor", "SelfHealthSample"]
