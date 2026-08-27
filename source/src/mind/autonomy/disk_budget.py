"""Disk budget monitor (autonomy operational hardening И-1).

Pure-function monitor over hard-capped data directories. Не выполняет
очистку сам — возвращает наблюдения и список рекомендаций (`emergency`
/ `warning`), housekeep уже решает что и как удалять. Утилитарные
помощники ``enforce_ttl`` и ``cleanup_oldest_until_under`` доступны
отдельно и могут вызываться housekeep'ом или TTL-кольцом.

Источник правды для границ — раздел "И-1. Hard caps на диск" в
``docs/strategy/AUTONOMY_ROADMAP_2026-04-25.md``. Дефолты:

* ``_signal_window/`` ≤ 200 МБ (ring)
* ``_perception_raw/`` ≤ 1 ГБ + TTL ≤ 30 с
* ``_logs/`` ≤ 5 ГБ
* ``_screenshots/`` ≤ 2 ГБ
* ``_vectors/`` soft 1 ГБ / hard 2 ГБ
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

_MB = 1024 * 1024
_GB = 1024 * _MB

PERCEPTION_RAW_TTL_SECONDS = 30


@dataclass(frozen=True, slots=True)
class DirBudget:
    """Конфигурация одной директории под бюджет.

    ``soft_cap_bytes`` — порог предупреждения (попадает в ``warning``);
    ``hard_cap_bytes`` — порог emergency-cleanup (попадает в ``emergency``).
    Для ring-директорий обычно ``soft == hard``.
    """

    name: str
    path: Path
    soft_cap_bytes: int
    hard_cap_bytes: int


@dataclass(frozen=True, slots=True)
class DirUsage:
    name: str
    path: Path
    used_bytes: int
    soft_cap_bytes: int
    hard_cap_bytes: int
    over_soft: bool
    over_hard: bool
    missing: bool


@dataclass(frozen=True, slots=True)
class DiskBudgetSnapshot:
    usages: tuple[DirUsage, ...]
    warning: tuple[str, ...]
    emergency: tuple[str, ...]


def default_budgets(data_root: Path) -> tuple[DirBudget, ...]:
    """Возвращает дефолтную конфигурацию И-1 поверх ``data_root``."""
    root = Path(data_root)
    return (
        DirBudget("signal_window", root / "_signal_window", 200 * _MB, 200 * _MB),
        DirBudget("perception_raw", root / "_perception_raw", 1 * _GB, 1 * _GB),
        DirBudget("logs", root / "_logs", 5 * _GB, 5 * _GB),
        DirBudget("screenshots", root / "_screenshots", 2 * _GB, 2 * _GB),
        DirBudget("vectors", root / "_vectors", 1 * _GB, 2 * _GB),
    )


def directory_size_bytes(path: Path) -> int:
    """Суммарный размер файлов в директории (рекурсивно). 0 если её нет."""
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return 0
    total = 0
    for entry in p.rglob("*"):
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except OSError:
            continue
    return total


def scan_disk_usage(budgets: Iterable[DirBudget]) -> DiskBudgetSnapshot:
    """Снимок использования диска по списку бюджетов."""
    usages: list[DirUsage] = []
    warning: list[str] = []
    emergency: list[str] = []

    for budget in budgets:
        path = Path(budget.path)
        missing = not path.exists()
        used = 0 if missing else directory_size_bytes(path)
        over_soft = used > budget.soft_cap_bytes
        over_hard = used > budget.hard_cap_bytes
        usages.append(
            DirUsage(
                name=budget.name,
                path=path,
                used_bytes=used,
                soft_cap_bytes=budget.soft_cap_bytes,
                hard_cap_bytes=budget.hard_cap_bytes,
                over_soft=over_soft,
                over_hard=over_hard,
                missing=missing,
            )
        )
        if over_hard:
            emergency.append(budget.name)
        elif over_soft:
            warning.append(budget.name)

    return DiskBudgetSnapshot(
        usages=tuple(usages),
        warning=tuple(warning),
        emergency=tuple(emergency),
    )


def _list_files_oldest_first(path: Path) -> list[Path]:
    items: list[tuple[float, Path]] = []
    for entry in Path(path).rglob("*"):
        try:
            if entry.is_file():
                items.append((entry.stat().st_mtime, entry))
        except OSError:
            continue
    items.sort(key=lambda pair: pair[0])
    return [item[1] for item in items]


def enforce_ttl(
    path: Path,
    *,
    max_age_seconds: int = PERCEPTION_RAW_TTL_SECONDS,
    now: Optional[float] = None,
) -> tuple[Path, ...]:
    """Удаляет файлы старше ``max_age_seconds``. Возвращает список удалённых.

    Используется ``_perception_raw/`` ring'ом: TTL ≤ 30 с — обязательное
    инвариантное требование (И-1). При отсутствии директории — no-op.
    """
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return ()
    import time as _time

    cutoff = (now if now is not None else _time.time()) - max_age_seconds
    removed: list[Path] = []
    for entry in p.rglob("*"):
        try:
            if not entry.is_file():
                continue
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed.append(entry)
        except OSError:
            continue
    return tuple(removed)


def cleanup_oldest_until_under(
    path: Path,
    *,
    target_bytes: int,
) -> tuple[Path, ...]:
    """FIFO-очистка: удаляет старейшие файлы пока размер директории > ``target_bytes``.

    Возвращает кортеж удалённых путей. Безопасна при отсутствии директории.
    Не следует за симлинками вне директории. Никогда не удаляет
    директории, только файлы.
    """
    p = Path(path)
    if not p.exists() or not p.is_dir():
        return ()
    if target_bytes < 0:
        target_bytes = 0

    used = directory_size_bytes(p)
    if used <= target_bytes:
        return ()

    removed: list[Path] = []
    for entry in _list_files_oldest_first(p):
        try:
            size = entry.stat().st_size
            entry.unlink()
        except OSError:
            continue
        removed.append(entry)
        used -= size
        if used <= target_bytes:
            break
    return tuple(removed)


def emergency_actions(snapshot: DiskBudgetSnapshot) -> dict[str, str]:
    """Маппинг ``budget_name -> recommended_action`` для emergency-веток.

    Возвращает действие, которое housekeep должен выполнить немедленно
    (без ожидания регулярного цикла). Пустой dict, если emergency пуст.
    """
    actions: dict[str, str] = {}
    for usage in snapshot.usages:
        if usage.over_hard:
            actions[usage.name] = (
                "evict_to_soft" if usage.soft_cap_bytes < usage.hard_cap_bytes
                else "trim_to_cap"
            )
    return actions


def env_data_root_or(default: Path) -> Path:
    """Хелпер для CLI/runtime: вернёт ``$KOAN_DATA_ROOT`` если задан, иначе default."""
    raw = os.environ.get("KOAN_DATA_ROOT")
    if raw:
        return Path(raw)
    return Path(default)


__all__ = [
    "DirBudget",
    "DirUsage",
    "DiskBudgetSnapshot",
    "PERCEPTION_RAW_TTL_SECONDS",
    "cleanup_oldest_until_under",
    "default_budgets",
    "directory_size_bytes",
    "emergency_actions",
    "enforce_ttl",
    "env_data_root_or",
    "scan_disk_usage",
]
