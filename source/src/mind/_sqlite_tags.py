"""TagsMixin — методы управления тегами для KoanDatabase."""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple

from logger import log


class TagsMixin:
    """Методы работы с тегами сущностей."""

    def add_tags(self, type_id: str, entry_id: int, tags: List[str]):
        """Добавить теги к записи (INSERT OR IGNORE)."""
        if not tags:
            return
        conn = self._get_conn()
        clean = [(type_id, entry_id, t.strip().lower()) for t in tags if t and t.strip()]
        if clean:
            conn.executemany(
                "INSERT OR IGNORE INTO entity_tags(type_id, entry_id, tag) VALUES (?, ?, ?)",
                clean,
            )
            conn.commit()

    def remove_tags(self, type_id: str, entry_id: int, tags: Optional[List[str]] = None):
        """Удалить теги. tags=None → удалить все теги записи."""
        conn = self._get_conn()
        if tags is None:
            conn.execute(
                "DELETE FROM entity_tags WHERE type_id=? AND entry_id=?",
                (type_id, entry_id),
            )
        else:
            clean = [t.strip().lower() for t in tags if t and t.strip()]
            if clean:
                placeholders = ",".join("?" for _ in clean)
                conn.execute(
                    f"DELETE FROM entity_tags WHERE type_id=? AND entry_id=? AND tag IN ({placeholders})",
                    (type_id, entry_id, *clean),
                )
        conn.commit()

    def set_tags(self, type_id: str, entry_id: int, tags: List[str]):
        """Заменить все теги записи на новый список."""
        conn = self._get_conn()
        conn.execute(
            "DELETE FROM entity_tags WHERE type_id=? AND entry_id=?",
            (type_id, entry_id),
        )
        clean = [(type_id, entry_id, t.strip().lower()) for t in tags if t and t.strip()]
        if clean:
            conn.executemany(
                "INSERT OR IGNORE INTO entity_tags(type_id, entry_id, tag) VALUES (?, ?, ?)",
                clean,
            )
        conn.commit()

    def get_tags(self, type_id: str, entry_id: int) -> List[str]:
        """Получить теги записи."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT tag FROM entity_tags WHERE type_id=? AND entry_id=? ORDER BY tag",
            (type_id, entry_id),
        ).fetchall()
        return [r[0] for r in rows]

    def search_by_tags(self, tags: List[str], type_ids: Optional[List[str]] = None,
                       limit: int = 50) -> Tuple[List[Dict], int]:
        """Найти записи по тегам (OR-логика). Возвращает (items, total)."""
        conn = self._get_conn()
        clean = [t.strip().lower() for t in tags if t and t.strip()]
        if not clean:
            return [], 0

        tag_ph = ",".join("?" for _ in clean)
        params: list = list(clean)

        type_clause = ""
        if type_ids:
            type_ph = ",".join("?" for _ in type_ids)
            type_clause = f" AND t.type_id IN ({type_ph})"
            params.extend(type_ids)

        count_sql = f"""
            SELECT COUNT(DISTINCT t.type_id || ':' || t.entry_id)
            FROM entity_tags t
            WHERE t.tag IN ({tag_ph}){type_clause}
        """
        total = conn.execute(count_sql, tuple(params)).fetchone()[0]

        sql = f"""
            SELECT e.*, GROUP_CONCAT(t.tag) as matched_tags, COUNT(t.tag) as tag_hits
            FROM entity_tags t
            JOIN entity_entries e ON e.type_id = t.type_id AND e.id = t.entry_id
            WHERE t.tag IN ({tag_ph}){type_clause}
            GROUP BY e.type_id, e.id
            ORDER BY tag_hits DESC, e.id DESC
            LIMIT ?
        """
        params.append(limit)
        rows = conn.execute(sql, tuple(params)).fetchall()

        items = []
        for row in rows:
            d = dict(row)
            matched = d.pop("matched_tags", "")
            d.pop("tag_hits", None)
            entry = self._row_to_entry(row, full=False)
            entry["type_id"] = d["type_id"]
            entry["tags"] = matched.split(",") if matched else []
            items.append(entry)

        return items, total

    def list_all_tags(self, type_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        """Список всех тегов с количеством записей. Опционально по типу."""
        conn = self._get_conn()
        if type_id:
            rows = conn.execute(
                "SELECT tag, COUNT(*) as cnt FROM entity_tags WHERE type_id=? GROUP BY tag ORDER BY cnt DESC LIMIT ?",
                (type_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT tag, COUNT(*) as cnt FROM entity_tags GROUP BY tag ORDER BY cnt DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"tag": r[0], "count": r[1]} for r in rows]

    def migrate_tags_from_data(self):
        """Одноразовая миграция: извлечь теги из data.tags и data.category."""
        conn = self._get_conn()
        marker = conn.execute(
            "SELECT value FROM db_meta WHERE key='tags_migrated'"
        ).fetchone()
        if marker:
            return 0

        rows = conn.execute(
            "SELECT id, type_id, data_json FROM entity_entries"
        ).fetchall()

        tag_rows = []
        for row in rows:
            type_id = row["type_id"]
            entry_id = row["id"]
            try:
                data = json.loads(row["data_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            tags = set()
            if isinstance(data.get("tags"), list):
                for t in data["tags"]:
                    if isinstance(t, str) and t.strip():
                        tags.add(t.strip().lower())
            cat = data.get("category")
            if isinstance(cat, str) and cat.strip():
                tags.add(cat.strip().lower())
            for tag in tags:
                tag_rows.append((type_id, entry_id, tag))

        if tag_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO entity_tags(type_id, entry_id, tag) VALUES (?, ?, ?)",
                tag_rows,
            )

        conn.execute(
            "INSERT OR REPLACE INTO db_meta(key, value) VALUES ('tags_migrated', ?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"),),
        )
        conn.commit()

        if tag_rows:
            log.ok("sqlite", f"Миграция тегов: {len(tag_rows)} тегов извлечено из данных")
        return len(tag_rows)
