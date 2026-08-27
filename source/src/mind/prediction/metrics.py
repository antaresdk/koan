"""Prediction metrics — `prediction_hit_rate` и `false_proactive_rate`.

Phase 0: только инфраструктура хранения и расчёта по окнам. Predictor-ы
и сравнение «предсказание ↔ факт» — в Phase 4.

Хранилище: ``<data_root>/_prediction/records.jsonl`` (append-only NDJSON).
Каждая запись — `PredictionRecord` + поля факта (`matched`, `matched_ts`).

Расчёт: для каждого окна (30s/5m/1h/1d) считаем долю «matched=True»
по записям, у которых уже истёк собственный `time_window_sec`. Записи
с истёкшим окном без матча считаются промахом.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Iterable, Optional

from . import HitRateSnapshot, HIT_RATE_WINDOWS_SEC, PredictionRecord


_DIRNAME = "_prediction"
_RECORDS_FILENAME = "records.jsonl"


class PredictionMetrics:
    """Append-only журнал предсказаний и расчёт hit-rate по окнам."""

    def __init__(self, data_root: str | Path) -> None:
        self._root = Path(data_root) / _DIRNAME
        self._path = self._root / _RECORDS_FILENAME
        self._lock = threading.RLock()

    # ── низкоуровневое ──
    def _ensure_dir(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)

    def _iter_records(self) -> Iterable[dict]:
        if not self._path.exists():
            return ()
        rows: list[dict] = []
        with open(self._path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows

    # ── public ──
    def record_prediction(self, record: PredictionRecord) -> None:
        """Записать предсказание. Возможный matched=True добавится позже."""
        with self._lock:
            self._ensure_dir()
            row = asdict(record)
            row["matched"] = False
            row["matched_ts"] = 0.0
            row["false_proactive"] = False
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def mark_matched(
        self,
        prediction_id: str,
        *,
        matched_ts: Optional[float] = None,
        false_proactive: bool = False,
    ) -> bool:
        """Проставить факт совпадения у уже записанного предсказания.

        Реализация — переписываем jsonl целиком (Phase 0, объёмы малы).
        В Phase 4 заменим на индекс в SQLite.
        """
        with self._lock:
            if not self._path.exists():
                return False
            rows = list(self._iter_records())
            patched = False
            for row in rows:
                if row.get("prediction_id") == prediction_id:
                    row["matched"] = True
                    row["matched_ts"] = float(matched_ts or time.time())
                    row["false_proactive"] = bool(false_proactive)
                    patched = True
                    break
            if not patched:
                return False
            tmp = self._path.with_suffix(".jsonl.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                for row in rows:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            tmp.replace(self._path)
            return True

    def snapshot(self, *, now_ts: Optional[float] = None) -> HitRateSnapshot:
        """Посчитать hit-rate по всем окнам HIT_RATE_WINDOWS_SEC.

        В выборку идут только те записи, у которых окно уже истекло
        (либо есть матч). Записи «в полёте» (`now - ts < window`,
        matched=False) не считаются.
        """
        with self._lock:
            ts = now_ts if now_ts is not None else time.time()
            by_rate: dict[int, float] = {}
            by_size: dict[int, int] = {}
            fp_total = 0
            fp_denom = 0
            for window in HIT_RATE_WINDOWS_SEC:
                hits = 0
                size = 0
                for row in self._iter_records():
                    rec_window = int(row.get("time_window_sec") or 0)
                    if rec_window != window:
                        continue
                    rec_ts = float(row.get("ts") or 0.0)
                    matched = bool(row.get("matched"))
                    expired = (ts - rec_ts) >= window
                    if matched or expired:
                        size += 1
                        if matched:
                            hits += 1
                        if bool(row.get("false_proactive")):
                            fp_total += 1
                        fp_denom += 1
                by_rate[window] = (hits / size) if size else 0.0
                by_size[window] = size
            return HitRateSnapshot(
                ts=ts,
                by_window_sec=by_rate,
                sample_size=by_size,
                false_proactive_rate=(fp_total / fp_denom) if fp_denom else 0.0,
            )


__all__ = ["PredictionMetrics"]
