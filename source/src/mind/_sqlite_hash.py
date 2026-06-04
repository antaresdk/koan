"""HashMixin — методы hash-индекса (UniversalIndex) для KoanDatabase."""
from __future__ import annotations

import time
from typing import Dict, Optional


class HashMixin:
    """Методы работы с content-hash индексом."""

    def hash_get(self, kind: str, ref: str) -> Optional[str]:
        """Получить сохранённый content_hash для (kind, ref). None если нет."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT content_hash FROM index_hashes WHERE kind=? AND ref=?",
            (kind, ref)
        ).fetchone()
        return row[0] if row else None

    def hash_set(self, kind: str, ref: str, content_hash: str, *,
                 idx_type_id: str = "", idx_entry_id: int = 0) -> None:
        """Upsert content_hash для (kind, ref)."""
        conn = self._get_conn()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """INSERT INTO index_hashes(kind, ref, content_hash, idx_type_id, idx_entry_id, indexed_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(kind, ref) DO UPDATE SET
                   content_hash=excluded.content_hash,
                   idx_type_id=excluded.idx_type_id,
                   idx_entry_id=excluded.idx_entry_id,
                   indexed_at=excluded.indexed_at""",
            (kind, ref, content_hash, idx_type_id, idx_entry_id, now)
        )
        conn.commit()

    def hash_remove(self, kind: str, ref: str) -> bool:
        """Удалить hash для (kind, ref). Возвращает True если удалено."""
        conn = self._get_conn()
        cursor = conn.execute(
            "DELETE FROM index_hashes WHERE kind=? AND ref=?",
            (kind, ref)
        )
        conn.commit()
        return cursor.rowcount > 0

    def hash_list(self, kind: str = "") -> list:
        """Список всех (kind, ref) пар. Фильтр по kind если задан."""
        conn = self._get_conn()
        if kind:
            rows = conn.execute(
                "SELECT kind, ref, content_hash, indexed_at FROM index_hashes WHERE kind=?",
                (kind,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT kind, ref, content_hash, indexed_at FROM index_hashes"
            ).fetchall()
        return [{"kind": r[0], "ref": r[1], "content_hash": r[2], "indexed_at": r[3]} for r in rows]

    def hash_clear(self, kind: str = "") -> int:
        """Очистить хеши. Фильтр по kind если задан. Возвращает количество удалённых."""
        conn = self._get_conn()
        if kind:
            cursor = conn.execute("DELETE FROM index_hashes WHERE kind=?", (kind,))
        else:
            cursor = conn.execute("DELETE FROM index_hashes")
        conn.commit()
        return cursor.rowcount

    def hash_reverse_lookup(self, idx_type_id: str, idx_entry_id: int) -> Optional[Dict[str, str]]:
        """Найти (kind, ref) по (idx_type_id, idx_entry_id). None если нет."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT kind, ref FROM index_hashes WHERE idx_type_id=? AND idx_entry_id=?",
            (idx_type_id, idx_entry_id)
        ).fetchone()
        return {"kind": row[0], "ref": row[1]} if row else None
