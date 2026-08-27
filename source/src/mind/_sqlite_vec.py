"""VecMixin — методы векторного индекса для KoanDatabase."""
from __future__ import annotations

import struct
import time
from typing import Any, Dict, List, Optional

from logger import log


def _serialize_f32(vec: list) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _deserialize_f32(blob: bytes) -> list:
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


class VecMixin:
    """Методы работы с векторным индексом (sqlite-vec / numpy fallback)."""

    def vec_add(self, type_id: str, entry_id: int, embedding: list,
                title: str = "", text_preview: str = ""):
        """Добавить/обновить вектор в индексе."""
        conn = self._get_conn()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        blob = _serialize_f32(embedding)

        conn.execute("""
            INSERT INTO vector_meta(type_id, entry_id, title, text_preview, embedding, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(type_id, entry_id) DO UPDATE SET
                title=excluded.title,
                text_preview=excluded.text_preview,
                embedding=excluded.embedding,
                indexed_at=excluded.indexed_at
        """, (type_id, entry_id, title[:200], text_preview[:300], blob, now))

        if self._vec_available and self._vec_dim > 0:
            try:
                row_id = conn.execute(
                    "SELECT id FROM vector_meta WHERE type_id=? AND entry_id=?",
                    (type_id, entry_id)
                ).fetchone()
                if row_id:
                    conn.execute(
                        "INSERT OR REPLACE INTO vector_vec0(id, embedding) VALUES (?, ?)",
                        (row_id[0], blob)
                    )
            except Exception:
                pass

        conn.commit()

    def vec_remove(self, type_id: str, entry_id: int):
        """Удалить вектор из индекса."""
        conn = self._get_conn()
        if self._vec_available:
            row = conn.execute(
                "SELECT id FROM vector_meta WHERE type_id=? AND entry_id=?",
                (type_id, entry_id)
            ).fetchone()
            if row:
                try:
                    conn.execute("DELETE FROM vector_vec0 WHERE id=?", (row[0],))
                except Exception:
                    pass
        conn.execute(
            "DELETE FROM vector_meta WHERE type_id=? AND entry_id=?",
            (type_id, entry_id)
        )
        conn.commit()

    def vec_search_sqlite(self, query_embedding: list, top_k: int = 5,
                          min_score: float = 0.25,
                          type_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Поиск через sqlite-vec (если доступен)."""
        if not self._vec_available or self._vec_dim <= 0:
            return []

        conn = self._get_conn()
        blob = _serialize_f32(query_embedding)

        try:
            sql = """
                SELECT v.id, v.distance, m.type_id, m.entry_id, m.title, m.text_preview, m.indexed_at
                FROM vector_vec0 v
                JOIN vector_meta m ON v.id = m.id
                WHERE v.embedding MATCH ?
                    AND k = ?
                ORDER BY v.distance
            """
            rows = conn.execute(sql, (blob, top_k * 3)).fetchall()

            results = []
            for row in rows:
                d = dict(row)
                distance = d.get("distance", 0)
                score = max(0.0, 1.0 - distance / 2.0)

                if score < min_score:
                    continue
                if type_filter and d["type_id"] != type_filter:
                    continue

                results.append({
                    "type": d["type_id"],
                    "entry_id": d["entry_id"],
                    "title": d["title"],
                    "text_preview": d["text_preview"],
                    "score": round(score, 4),
                    "indexed_at": d.get("indexed_at", ""),
                })
                if len(results) >= top_k:
                    break

            return results
        except Exception as e:
            log.warn("sqlite", f"vec_search ошибка: {e}")
            return []

    def vec_search_numpy(self, query_embedding: list, top_k: int = 5,
                         min_score: float = 0.25,
                         type_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Поиск через numpy (fallback если sqlite-vec недоступен)."""
        try:
            import numpy as np
        except ImportError:
            return []

        conn = self._get_conn()

        if type_filter:
            rows = conn.execute(
                "SELECT id, type_id, entry_id, title, text_preview, embedding, indexed_at "
                "FROM vector_meta WHERE type_id=? AND embedding IS NOT NULL",
                (type_filter,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, type_id, entry_id, title, text_preview, embedding, indexed_at "
                "FROM vector_meta WHERE embedding IS NOT NULL"
            ).fetchall()

        if not rows:
            return []

        q_vec = np.array(query_embedding, dtype=np.float32)
        matrix = np.zeros((len(rows), len(query_embedding)), dtype=np.float32)
        for i, row in enumerate(rows):
            vec = _deserialize_f32(row["embedding"])
            matrix[i] = vec

        q_norm = np.linalg.norm(q_vec)
        if q_norm < 1e-10:
            return []
        q = q_vec / q_norm
        m_norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        m_norms = np.maximum(m_norms, 1e-10)
        m = matrix / m_norms
        scores = m @ q

        ranked = np.argsort(scores)[::-1]

        results = []
        for idx in ranked:
            score = float(scores[idx])
            if score < min_score:
                break
            row = rows[idx]
            results.append({
                "type": row["type_id"],
                "entry_id": row["entry_id"],
                "title": row["title"],
                "text_preview": row["text_preview"],
                "score": round(score, 4),
                "indexed_at": row["indexed_at"] or "",
            })
            if len(results) >= top_k:
                break

        return results

    def vec_search(self, query_embedding: list, top_k: int = 5,
                   min_score: float = 0.25,
                   type_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Унифицированный поиск: sqlite-vec если есть, иначе numpy."""
        if self._vec_available and self._vec_dim > 0:
            results = self.vec_search_sqlite(query_embedding, top_k, min_score, type_filter)
            if results:
                return results
        return self.vec_search_numpy(query_embedding, top_k, min_score, type_filter)

    def vec_count(self) -> int:
        conn = self._get_conn()
        return conn.execute("SELECT COUNT(*) FROM vector_meta WHERE embedding IS NOT NULL").fetchone()[0]

    def vec_has(self, type_id: str, entry_id: int) -> bool:
        conn = self._get_conn()
        return conn.execute(
            "SELECT 1 FROM vector_meta WHERE type_id=? AND entry_id=?",
            (type_id, entry_id)
        ).fetchone() is not None

    def vec_stats(self) -> Dict[str, Any]:
        conn = self._get_conn()
        total = self.vec_count()
        type_counts = {}
        for row in conn.execute(
            "SELECT type_id, COUNT(*) as cnt FROM vector_meta GROUP BY type_id"
        ).fetchall():
            type_counts[row["type_id"]] = row["cnt"]

        return {
            "total_documents": total,
            "embedding_dim": self._vec_dim,
            "types": type_counts,
            "vec_available": self._vec_available,
        }

    def vec_clear(self):
        conn = self._get_conn()
        conn.execute("DELETE FROM vector_meta")
        if self._vec_available:
            try:
                conn.execute("DELETE FROM vector_vec0")
            except Exception:
                pass
        conn.commit()

    def vec_set_dim(self, dim: int):
        self._vec_dim = dim
        if self._vec_available:
            conn = self._get_conn()
            self._ensure_vec_table(conn, dim)

    def vec_get_embedding(self, type_id: str, entry_id: int) -> Optional[list]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT embedding FROM vector_meta WHERE type_id=? AND entry_id=?",
            (type_id, entry_id)
        ).fetchone()
        if row and row["embedding"]:
            return _deserialize_f32(row["embedding"])
        return None
