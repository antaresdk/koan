"""Vector store eviction (autonomy operational hardening И-5).

Pure-decision module. Принимает список метаданных embedding'ов и
возвращает множество id-шников, которые housekeep должен удалить из
``vector_store`` чтобы вернуть размер под soft target. Не выполняет
ввод-вывод, не дёргает SQLite, не трогает сам ``VectorStore``.

Источник правды — раздел "И-5. ``vector_store`` eviction" в
``docs/strategy/AUTONOMY_ROADMAP_2026-04-25.md``:

* при превышении soft target (1 ГБ или 500k записей) — каждые сутки
  выкидывать 20% самых старых embeddings с ``use_count == 0``;
* защищены: использовался в ответе агенту в последние 30 дней, или
  поддерживает живой ``world_fact`` с ``use_count > 0``;
* hard cap (2 ГБ) — emergency eviction до soft target.

Wiring в housekeep / VectorStore — отдельным слайсом.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

# Defaults from И-5 (roadmap line ~600).
SOFT_CAP_BYTES = 1 * 1024 * 1024 * 1024   # 1 GB
HARD_CAP_BYTES = 2 * 1024 * 1024 * 1024   # 2 GB
SOFT_CAP_RECORDS = 500_000
EVICT_FRACTION_AT_SOFT = 0.20             # 20% per daily tick at soft cap
PROTECT_RECENTLY_USED_DAYS = 30


@dataclass(frozen=True, slots=True)
class EmbeddingRecord:
    """Метаданные одного embedding'а для eviction-решения.

    ``last_used_ts`` — UTC datetime последнего обращения к embedding'у
    (использован в ответе агенту, попал в ``world_context_for`` и т.д.).
    ``supports_live_world_fact`` — связан с ``world_fact{use_count > 0}``.
    """

    id: int
    size_bytes: int
    last_used_ts: Optional[datetime]
    use_count: int = 0
    supports_live_world_fact: bool = False


@dataclass(frozen=True, slots=True)
class EvictionPlan:
    evict_ids: tuple[int, ...]
    protected_ids: tuple[int, ...]
    reason: str  # "under_cap" | "soft_cap_daily" | "emergency_hard_cap"
    bytes_freed: int


def _is_protected(rec: EmbeddingRecord, *, now: datetime) -> bool:
    """Защита от eviction (И-5)."""
    if rec.use_count > 0:
        return True
    if rec.supports_live_world_fact:
        return True
    if rec.last_used_ts is not None:
        age = now - rec.last_used_ts
        if age <= timedelta(days=PROTECT_RECENTLY_USED_DAYS):
            return True
    return False


def _sort_oldest_first(records: list[EmbeddingRecord]) -> list[EmbeddingRecord]:
    """Самые старые (или без last_used_ts) — впереди."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def _key(r: EmbeddingRecord) -> datetime:
        return r.last_used_ts if r.last_used_ts is not None else epoch

    return sorted(records, key=_key)


def _total_bytes(records: Iterable[EmbeddingRecord]) -> int:
    return sum(int(r.size_bytes) for r in records)


def select_eviction_candidates(
    records: Iterable[EmbeddingRecord],
    *,
    now: datetime,
    soft_cap_bytes: int = SOFT_CAP_BYTES,
    hard_cap_bytes: int = HARD_CAP_BYTES,
    soft_cap_records: int = SOFT_CAP_RECORDS,
    evict_fraction: float = EVICT_FRACTION_AT_SOFT,
) -> EvictionPlan:
    """Решает что выкидывать. Чистая функция, детерминированная.

    Логика:

    * Если общий размер ≤ soft_cap_bytes И count ≤ soft_cap_records —
      ничего не делаем (``reason="under_cap"``).
    * Если размер > hard_cap_bytes — emergency: выкидываем oldest
      незащищённые до soft_cap_bytes.
    * Иначе (over soft, under hard) — daily tick: выкидываем
      ``evict_fraction × len(eligible)`` самых старых незащищённых.

    Никогда не выкидывает защищённые записи.
    """
    items = list(records)
    total_bytes = _total_bytes(items)
    total_count = len(items)

    over_hard = total_bytes > hard_cap_bytes
    over_soft = (
        total_bytes > soft_cap_bytes or total_count > soft_cap_records
    )

    if not over_soft:
        return EvictionPlan(
            evict_ids=(),
            protected_ids=tuple(r.id for r in items if _is_protected(r, now=now)),
            reason="under_cap",
            bytes_freed=0,
        )

    eligible: list[EmbeddingRecord] = []
    protected: list[int] = []
    for rec in items:
        if _is_protected(rec, now=now):
            protected.append(rec.id)
        else:
            eligible.append(rec)

    eligible_oldest = _sort_oldest_first(eligible)

    if over_hard:
        # Emergency: гнать пока не уложимся под soft_cap_bytes.
        target = soft_cap_bytes
        evicted: list[int] = []
        freed = 0
        running_total = total_bytes
        for rec in eligible_oldest:
            if running_total - freed <= target:
                break
            evicted.append(rec.id)
            freed += rec.size_bytes
        return EvictionPlan(
            evict_ids=tuple(evicted),
            protected_ids=tuple(protected),
            reason="emergency_hard_cap",
            bytes_freed=freed,
        )

    # Soft cap, daily tick: 20% от eligible.
    if not eligible_oldest:
        return EvictionPlan(
            evict_ids=(),
            protected_ids=tuple(protected),
            reason="soft_cap_daily",
            bytes_freed=0,
        )
    quota = max(1, int(len(eligible_oldest) * evict_fraction))
    chosen = eligible_oldest[:quota]
    return EvictionPlan(
        evict_ids=tuple(r.id for r in chosen),
        protected_ids=tuple(protected),
        reason="soft_cap_daily",
        bytes_freed=sum(r.size_bytes for r in chosen),
    )


__all__ = [
    "EVICT_FRACTION_AT_SOFT",
    "EmbeddingRecord",
    "EvictionPlan",
    "HARD_CAP_BYTES",
    "PROTECT_RECENTLY_USED_DAYS",
    "SOFT_CAP_BYTES",
    "SOFT_CAP_RECORDS",
    "select_eviction_candidates",
]
