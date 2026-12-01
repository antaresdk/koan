"""Файловое хранилище сырых PII-данных с контролем срока хранения.
Обеспечивает изолированное хранение чувствительных данных в каталоге `_pii`.
Главный класс `PiiStore` предоставляет методы `put`, `get`, `delete` и `purge_expired`.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from typing import Any


RETENTION_BY_PRIVACY_CLASS = {
    "secret": timedelta(days=1),
    "sensitive": timedelta(days=7),
    "normal": timedelta(days=30),
    "public": timedelta(days=90),
    "financial": timedelta(days=30),
    "medical": timedelta(days=30),
}
_PII_REF_RE = re.compile(r"^pii_[0-9a-f]{32}$")


class PiiStore:
    """File-backed raw PII store rooted at ``{data_root}/_pii``."""

    def __init__(self, data_root: str | Path):
        self._root = Path(data_root) / "_pii"
        self._lock = threading.RLock()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def put(self, value: str, privacy_class: str) -> str:
        privacy = _normalize_privacy_class(privacy_class)
        now = _utcnow()
        pii_ref = f"pii_{token_hex(16)}"
        expires_at = now + RETENTION_BY_PRIVACY_CLASS[privacy]
        record = {
            "pii_ref": pii_ref,
            "value": str(value),
            "privacy_class": privacy,
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
        }
        path = self._record_path(pii_ref)
        with self._lock:
            self._root.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return pii_ref

    def get(self, pii_ref: str) -> str | None:
        if not _is_valid_ref(pii_ref):
            return None
        path = self._record_path(pii_ref)
        with self._lock:
            record = _read_record(path)
            if record is None:
                return None
            if _is_expired(record):
                path.unlink(missing_ok=True)
                return None
            value = record.get("value")
            return value if isinstance(value, str) else None

    def delete(self, pii_ref: str) -> bool:
        if not _is_valid_ref(pii_ref):
            return False
        path = self._record_path(pii_ref)
        with self._lock:
            if not path.exists():
                return False
            path.unlink(missing_ok=True)
            return True

    def purge_expired(self) -> int:
        """Удаляет с диска все просроченные записи, не дожидаясь чтения.

        Зовётся периодически из режима housekeep (ADR-0007 I10: срок хранения
        держит сам стор, а не читатель). Файл, который не удалось удалить
        (например, занят другим процессом), пропускается — остальные чистятся;
        следующий проход повторит попытку. Возвращает число удалённых записей.
        """
        removed = 0
        with self._lock:
            if not self._root.exists():
                return 0
            for path in list(self._root.glob("pii_*.json")):
                record = _read_record(path)
                if record is None or not _is_expired(record):
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
                removed += 1
        return removed

    def record_count(self) -> int:
        if not self._root.exists():
            return 0
        return sum(1 for _ in self._root.glob("pii_*.json"))

    def _record_path(self, pii_ref: str) -> Path:
        return self._root / f"{pii_ref}.json"


def _normalize_privacy_class(value: str) -> str:
    privacy = str(value or "").strip().lower()
    if privacy not in RETENTION_BY_PRIVACY_CLASS:
        allowed = ", ".join(sorted(RETENTION_BY_PRIVACY_CLASS))
        raise ValueError(f"unknown privacy_class '{value}', expected one of: {allowed}")
    return privacy


def _is_valid_ref(pii_ref: str) -> bool:
    return bool(_PII_REF_RE.match(str(pii_ref or "")))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _is_expired(record: dict[str, Any]) -> bool:
    expires_at = _parse_ts(record.get("expires_at"))
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= _utcnow()


def _read_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


__all__ = ["PiiStore", "RETENTION_BY_PRIVACY_CLASS"]