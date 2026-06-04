"""
Koan Feed Manager — Единая лента событий.

Хранит все события системы в хронологическом порядке:
- Сообщения пользователя и ответы Koan
- Созданные размышления, задачи, ревью
- Завершения задач, результаты ревью
- Системные события

Primary backend: SQLite (feed_entries table в KoanDatabase).
Fallback: JSON файл + фоновый flush-поток.

Поддерживает пагинацию для бесконечной прокрутки в GUI.
Записи можно обновлять (streaming reflections).
"""

import json
import time
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from logger import log


class FeedManager:
    """Единая хронологическая лента событий.

    Primary: SQLite (KoanDatabase, feed_entries table).
    Fallback: JSON файл + background flush thread.
    """

    MAX_ENTRIES = 10000  # Хранить последние N записей
    FLUSH_INTERVAL = 5   # Секунд между авто-flush
    ARCHIVE_AGE_DAYS = 30  # Архивировать записи старше N дней
    _KEEP_TYPES = {"user_message", "koan_response"}
    _LONG_RETENTION_TYPES: Dict[str, int] = {
        "resource_learn_summary": 365,
        "resource_learn_daily": 365,
    }

    # ── Auto-tags: event_type → default topic tags ──
    _TYPE_TAGS: Dict[str, List[str]] = {
        "reflection": ["рефлексия"], "reflection_live": ["рефлексия"],
        "task_started": ["задача"], "task_done": ["задача", "выполнено"],
        "task_failed": ["задача", "ошибка"], "task_aborted": ["задача"],
        "task_reviewing": ["задача", "ревью"], "task_paused": ["задача"],
        "task_created": ["задача"], "task_deleted": ["задача"],
        "learn_done": ["обучение"], "learn_live": ["обучение"],
        "learn_start": ["обучение"], "learn_fail": ["обучение", "ошибка"],
        "digest_done": ["дайджест"], "digest_live": ["дайджест"],
        "review_created": ["ревью"], "review_done": ["ревью"],
        "review_live": ["ревью"],
        "tool_circuit_open": ["инструменты", "ошибка", "система"],
        "resource_check": ["ресурс"], "resource_connect": ["ресурс", "вход"],
        "resource_login_step": ["ресурс", "вход"],
        "resource_login_failed": ["ресурс", "ошибка"],
        "resource_login_notify": ["ресурс"],
        "housekeep": ["уборка"], "housekeep_live": ["уборка"],
        "audit_done": ["аудит"],
        "skill_learned": ["скилл"],
        "user_message": ["чат"], "koan_response": ["чат"],
        "user_request": ["чат"], "user_answer": ["чат"],
        "rebalance_done": ["баланс"], "rebalance_live": ["баланс"],
        "context_process_done": ["контексты"], "context_process_live": ["контексты"],
        "plan_generated": ["план"], "plan_review": ["план", "ревью"],
        "insight_saved": ["инсайт"],
        "system": ["система"],
    }

    # keyword → tag (extracted from title/body)
    _KEYWORD_TAGS: List[tuple] = [
        ("плагин", "плагин"), ("plugin", "плагин"),
        ("gui", "gui"), ("интерфейс", "gui"),
        ("email", "email"), ("почт", "email"), ("mail.ru", "email"),
        ("telegram", "telegram"), ("телеграм", "telegram"),
        ("вконтакте", "vk"), ("vk.com", "vk"),
        ("хабр", "habr"), ("habr", "habr"),
        ("скриншот", "скриншот"), ("screenshot", "скриншот"),
        ("ошибк", "ошибка"), ("error", "ошибка"), ("fail", "ошибка"),
        ("сущност", "сущности"), ("entity", "сущности"),
        ("менеджер", "менеджер"), ("manager", "менеджер"),
        ("self_review", "self-review"), ("self-review", "self-review"),
        ("код", "код"), ("code", "код"), ("python", "код"),
        ("память", "память"), ("memory", "память"),
        ("vision", "vision"), ("распознав", "vision"),
    ]

    def __init__(self, data_root: str, db=None):
        self._data_root = data_root
        self._dir = Path(data_root) / "_feed"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._db = db  # KoanDatabase (optional)

        # JSON fallback state
        self._file = self._dir / "feed.json"
        self._lock = threading.Lock()
        self._entries: List[Dict] = []
        self._next_id = 1
        self._dirty = False
        self._id_index: Dict[int, Dict] = {}
        self._stop = threading.Event()
        self._flush_thread = None
        self._push_count = 0
        self._channel_projection = None  # ChannelProjection (Stage D2)

        if self._db:
            self._migrate_json_to_sqlite()
        else:
            self._init_json()

    def set_channel_projection(self, projection) -> None:
        """Wire ChannelProjection for dual-write to koan:self (Stage D2)."""
        self._channel_projection = projection

    def set_db(self, db):
        """Late-wire KoanDatabase. Triggers migration from JSON."""
        if self._db:
            return
        self._db = db
        self._migrate_json_to_sqlite()
        # Stop JSON flush thread
        if self._flush_thread and self._flush_thread.is_alive():
            self._stop.set()
            try:
                self._flush_thread.join(timeout=2)
            except Exception:
                pass
        # Clear JSON state to free memory
        with self._lock:
            self._entries.clear()
            self._id_index.clear()

    def _init_json(self):
        """Initialize JSON fallback mode with background flush."""
        self._entries = self._load_json()
        self._next_id = max((e.get("id", 0) for e in self._entries), default=0) + 1
        self._id_index = {e["id"]: e for e in self._entries}
        self._flush_thread = threading.Thread(
            target=self._flush_loop, daemon=True, name="feed-flush"
        )
        self._flush_thread.start()

    # ══════════════════════════════════════════════
    #  Migration: JSON → SQLite
    # ══════════════════════════════════════════════

    def _migrate_json_to_sqlite(self):
        """One-time migration from feed.json to SQLite feed_entries table."""
        if not self._db:
            return
        try:
            row = self._db.execute(
                "SELECT value FROM db_meta WHERE key='feed_migrated'"
            ).fetchone()
            if row:
                return
        except Exception:
            return

        json_file = self._dir / "feed.json"
        if not json_file.exists():
            self._db.execute(
                "INSERT OR REPLACE INTO db_meta(key, value) VALUES ('feed_migrated', ?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"),)
            )
            self._db.commit()
            return

        log.action("feed", "Миграция feed.json → SQLite")
        try:
            raw = json_file.read_text(encoding="utf-8")
            entries = json.loads(raw)
            if not isinstance(entries, list):
                entries = []
        except Exception as e:
            log.warn("feed", f"Ошибка чтения feed.json для миграции: {e}")
            entries = []

        migrated = 0
        for entry in entries:
            try:
                self._db.execute("""
                    INSERT OR IGNORE INTO feed_entries(
                        id, ts, time_str, type, title, body,
                        summary_short, summary_medium, data_json, source,
                        context_ref, chain_json, contexts_json, tags_json,
                        semantic_tags_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    entry.get("id"),
                    entry.get("ts", 0.0),
                    entry.get("time", ""),
                    entry.get("type", ""),
                    entry.get("title", ""),
                    entry.get("body", ""),
                    entry.get("summary_short", ""),
                    entry.get("summary_medium", ""),
                    json.dumps(entry.get("data", {}), ensure_ascii=False),
                    entry.get("source", "system"),
                    entry.get("context_ref", ""),
                    json.dumps(entry.get("chain")) if entry.get("chain") else None,
                    json.dumps(entry.get("contexts", []), ensure_ascii=False),
                    json.dumps(entry.get("tags", []), ensure_ascii=False),
                    json.dumps(entry.get("semantic_tags", []), ensure_ascii=False),
                    entry.get("updated_at"),
                ))
                migrated += 1
            except Exception:
                pass

        self._db.execute(
            "INSERT OR REPLACE INTO db_meta(key, value) VALUES ('feed_migrated', ?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"),)
        )
        self._db.commit()

        # Rename JSON to .bak
        try:
            bak = json_file.with_suffix(".json.bak")
            if bak.exists():
                bak.unlink()
            json_file.rename(bak)
        except Exception:
            pass

        log.ok("feed", f"Feed миграция: {migrated} записей → SQLite")

    # ══════════════════════════════════════════════
    #  JSON backend helpers
    # ══════════════════════════════════════════════

    def _load_json(self) -> List[Dict]:
        if self._file.exists():
            try:
                raw = self._file.read_text(encoding="utf-8")
                data = json.loads(raw)
                if isinstance(data, list):
                    return data
            except Exception as e:
                log.warn("feed", f"Ошибка загрузки ленты: {e}")
        return []

    def _save_json(self):
        """Сохранить ленту на диск (с тримом)."""
        if len(self._entries) > self.MAX_ENTRIES:
            trim = self._entries[-self.MAX_ENTRIES:]
            self._entries = trim
            self._id_index = {e["id"]: e for e in trim}
        try:
            self._file.write_text(
                json.dumps(self._entries, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            log.warn("feed", f"Ошибка сохранения ленты: {e}")

    def _flush_loop(self):
        """Background thread: flush dirty data every FLUSH_INTERVAL seconds."""
        cycle = 0
        while not self._stop.wait(self.FLUSH_INTERVAL):
            with self._lock:
                if self._dirty:
                    self._save_json()
                    self._dirty = False
            cycle += 1
            if cycle % 100 == 0:
                self._archive_old_entries()

    def _archive_old_entries(self):
        """Удалить записи старше ARCHIVE_AGE_DAYS (кроме user_message/koan_response)."""
        if self._db:
            return self._sql_trim_old()

        now_ts = time.time()
        with self._lock:
            before = len(self._entries)
            self._entries = [
                e for e in self._entries
                if self._keep_entry_by_age(e, now_ts)
            ]
            removed = before - len(self._entries)
            if removed:
                self._id_index = {e["id"]: e for e in self._entries}
                self._dirty = True
                log.ok("feed", f"Архивировано {removed} старых записей (>{self.ARCHIVE_AGE_DAYS}д)")

    def _keep_entry_by_age(self, entry: Dict, now_ts: float) -> bool:
        event_type = entry.get("type")
        if event_type in self._KEEP_TYPES:
            return True
        retention_days = self._LONG_RETENTION_TYPES.get(event_type or "", self.ARCHIVE_AGE_DAYS)
        cutoff = now_ts - retention_days * 86400
        return float(entry.get("ts", 0) or 0) > cutoff

    # ══════════════════════════════════════════════
    #  SQLite helpers
    # ══════════════════════════════════════════════

    @staticmethod
    def _row_to_entry(row) -> Dict:
        """Convert sqlite3.Row to feed entry dict."""
        return {
            "id": row["id"],
            "ts": row["ts"],
            "time": row["time_str"],
            "type": row["type"],
            "title": row["title"],
            "body": row["body"],
            "summary_short": row["summary_short"],
            "summary_medium": row["summary_medium"],
            "data": json.loads(row["data_json"] or "{}"),
            "source": row["source"],
            "context_ref": row["context_ref"],
            "chain": json.loads(row["chain_json"]) if row["chain_json"] else None,
            "contexts": json.loads(row["contexts_json"] or "[]"),
            "tags": json.loads(row["tags_json"] or "[]"),
            "semantic_tags": json.loads(row["semantic_tags_json"] or "[]"),
            "updated_at": row["updated_at"],
        }

    def _sql_trim_old(self):
        """SQLite: archive old entries + cap at MAX_ENTRIES."""
        try:
            cutoff = time.time() - self.ARCHIVE_AGE_DAYS * 86400
            removed = 0

            regular_long_types = tuple(self._LONG_RETENTION_TYPES.keys())
            if regular_long_types:
                placeholders = ", ".join("?" for _ in regular_long_types)
                cursor = self._db.execute(
                    f"DELETE FROM feed_entries WHERE ts < ? "
                    f"AND type NOT IN ('user_message', 'koan_response') "
                    f"AND type NOT IN ({placeholders})",
                    (cutoff, *regular_long_types)
                )
                removed += cursor.rowcount

                for event_type, retention_days in self._LONG_RETENTION_TYPES.items():
                    long_cutoff = time.time() - retention_days * 86400
                    cursor = self._db.execute(
                        "DELETE FROM feed_entries WHERE ts < ? AND type = ?",
                        (long_cutoff, event_type),
                    )
                    removed += cursor.rowcount
            else:
                cursor = self._db.execute(
                    "DELETE FROM feed_entries WHERE ts < ? "
                    "AND type NOT IN ('user_message', 'koan_response')",
                    (cutoff,)
                )
                removed += cursor.rowcount

            count = self._db.execute(
                "SELECT COUNT(*) FROM feed_entries"
            ).fetchone()[0]
            if count > self.MAX_ENTRIES:
                excess = count - self.MAX_ENTRIES
                self._db.execute("""
                    DELETE FROM feed_entries WHERE id IN (
                        SELECT id FROM feed_entries ORDER BY ts ASC LIMIT ?
                    )
                """, (excess,))
                removed += excess

            if removed > 0:
                self._db.commit()
                log.ok("feed", f"Очистка ленты: {removed} записей удалено")
        except Exception as e:
            log.warn("feed", f"Ошибка очистки ленты: {e}")

    # ══════════════════════════════════════════════
    #  Public API: flush / stop
    # ══════════════════════════════════════════════

    def flush(self):
        """Принудительное сохранение."""
        if self._db:
            return  # SQLite: WAL commits immediately
        with self._lock:
            if self._dirty:
                self._save_json()
                self._dirty = False

    def stop(self):
        """Остановить фоновый поток и сохранить."""
        self._stop.set()
        if not self._db:
            self.flush()

    # ══════════════════════════════════════════════
    #  Push событий
    # ══════════════════════════════════════════════

    @staticmethod
    def _smart_truncate(text: str, max_len: int) -> str:
        """Обрезать текст по границе предложения, не превышая max_len."""
        if not text or len(text) <= max_len:
            return text
        # Ищем конец предложения в пределах max_len
        cut = text[:max_len]
        # Пробуем найти конец предложения (., !, ?, ;, —, \n)
        for sep in ('.', '!', '?', ';', '—', '\n'):
            pos = cut.rfind(sep)
            if pos > max_len // 3:  # Не слишком рано
                return cut[:pos + 1].rstrip()
        # Иначе по последнему пробелу
        sp = cut.rfind(' ')
        if sp > max_len // 3:
            return cut[:sp].rstrip() + "…"
        return cut.rstrip() + "…"

    def push(self, event_type: str, title: str, body: str = "",
             data: dict = None, source: str = "system",
             context_ref: str = "",
             chain: Dict = None,
             contexts: List[Dict] = None,
             semantic_tags: List[str] = None,
             contour: str = "",
             refs: Any = None) -> Dict:
        """Добавить событие в ленту. Возвращает созданную запись.

        Универсальная точка создания постов. Все записи содержат два вида контекста:

        chain — контекст цепочки (один родитель, кто породил это событие):
            {"type": "feed"|"task"|"reflection"|"review"|"resource",
             "id": str|int, "title": str}

        contexts — контентные контексты (много, связанный контент):
            [{"type": "task"|"resource"|"file"|"url"|"entity"|"screenshot"|"skill",
              "ref": str, "title": str}]

        Backward compat: если передан context_ref (str "type#id") без chain,
        chain будет сгенерирован автоматически. И наоборот.

        Args:
            event_type:     Тип события (user_message, koan_response, reflection, ...)
            title:          Заголовок (до 300 символов)
            body:           Тело (до 10000 символов)
            data:           Дополнительные данные (dict)
            source:         Источник (system, reflection_engine, task_engine, ...)
            context_ref:    [DEPRECATED] Ссылка "type#id" — используй chain вместо этого
            chain:          Контекст цепочки (один родитель)
            contexts:       Контентные контексты (список)
            semantic_tags:  Семантические теги из Topic Vocabulary (опционально)
            contour:        TC-8: ярлык контура ("conscious"/"subconscious"/"").
                            Если не пуст — сохраняется в ``data["contour"]`` и
                            отображается бейджем в GUI. Если в data["contour"]
                            уже что-то есть — оно имеет приоритет.
        """
        # ── TC-8: contour propagation ──
        if contour:
            if data is None:
                data = {}
            data.setdefault("contour", str(contour))
        # ── Phase 7 wiring 5: canonical refs in payload ──
        if refs is not None:
            from feed_payload_refs import attach_refs as _attach_refs
            if data is None:
                data = {}
            _attach_refs(data, refs)
        # ── Backward compat: context_ref ↔ chain ──
        if chain and not context_ref:
            context_ref = f"{chain.get('type', 'feed')}#{chain.get('id', '')}"
        elif context_ref and not chain:
            sep = context_ref.find('#')
            if sep > 0:
                chain = {
                    "type": context_ref[:sep],
                    "id": context_ref[sep + 1:],
                    "title": "",
                }

        # ── Auto-generate content tags ──
        tags = self._auto_tags(event_type, title or "",
                               body or "", data or {}, contexts or [])

        # ── Smart summaries from body ──
        body_text = body or ""
        summary_short = self._smart_truncate(body_text, 200)
        summary_medium = self._smart_truncate(body_text, 500)

        now_ts = time.time()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if self._db:
            entry = self._sql_push(
                now_ts, now_str, event_type, title or "", body_text,
                summary_short, summary_medium, data or {}, source,
                context_ref or "", chain, contexts or [],
                tags, semantic_tags or [],
            )
        else:
            # ── JSON fallback ──
            entry = {
                "id": self._next_id,
                "ts": now_ts,
                "time": now_str,
                "type": event_type,
                "title": title or "",
                "body": body_text,
                "summary_short": summary_short,
                "summary_medium": summary_medium,
                "data": data or {},
                "source": source,
                "context_ref": context_ref or "",
                "chain": chain,
                "contexts": contexts or [],
                "tags": tags,
                "semantic_tags": semantic_tags or [],
            }
            with self._lock:
                self._next_id += 1
                self._entries.append(entry)
                self._id_index[entry["id"]] = entry
                # User messages — flush immediately for reliability
                if event_type in ("user_message", "koan_response"):
                    self._save_json()
                    self._dirty = False
                else:
                    self._dirty = True

        # ── Dual-write to koan:self channel (Stage D2) ──
        cp = self._channel_projection
        if cp is not None:
            cp.on_feed_push(
                event_type=event_type,
                title=title or "",
                body=body_text,
                data=data or {},
                source=source,
            )

        # ── Notify GUI: новая запись в ленте (для всех типов) ──
        # Без этого чат-записи (user_message/koan_response) появлялись
        # в DOM только если done-событие чата дошло до фронта; при
        # обрыве SSE приходилось перезагружать вкладку.
        try:
            from sse_bus import SSEBus
            SSEBus.instance().emit(
                "activity",
                {"data": {"type": "feed_new", "detail": event_type}},
                channel="background",
            )
        except Exception:
            pass

        return entry

    def _sql_push(self, ts, time_str, event_type, title, body,
                  summary_short, summary_medium, data, source,
                  context_ref, chain, contexts, tags, semantic_tags) -> Dict:
        """SQLite: INSERT into feed_entries."""
        try:
            cursor = self._db.execute("""
                INSERT INTO feed_entries(
                    ts, time_str, type, title, body,
                    summary_short, summary_medium, data_json, source,
                    context_ref, chain_json, contexts_json, tags_json,
                    semantic_tags_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ts, time_str, event_type, title, body,
                summary_short, summary_medium,
                json.dumps(data, ensure_ascii=False),
                source,
                context_ref,
                json.dumps(chain) if chain else None,
                json.dumps(contexts, ensure_ascii=False),
                json.dumps(tags, ensure_ascii=False),
                json.dumps(semantic_tags, ensure_ascii=False),
            ))
            self._db.commit()
            entry_id = cursor.lastrowid
        except Exception as e:
            log.warn("feed", f"Ошибка записи в SQLite: {e}")
            entry_id = 0

        # Periodic trim
        self._push_count += 1
        if self._push_count % 100 == 0:
            self._sql_trim_old()

        return {
            "id": entry_id, "ts": ts, "time": time_str,
            "type": event_type, "title": title, "body": body,
            "summary_short": summary_short, "summary_medium": summary_medium,
            "data": data, "source": source,
            "context_ref": context_ref,
            "chain": chain, "contexts": contexts,
            "tags": tags, "semantic_tags": semantic_tags,
        }

    # ══════════════════════════════════════════════
    #  Update / add_context
    # ══════════════════════════════════════════════

    def update_entry(self, entry_id: int, **fields) -> Optional[Dict]:
        """Обновить существующую запись (body, title, data, chain, contexts...).

        Используется для streaming: reflection создаётся при старте,
        body обновляется по мере генерации.
        """
        if self._db:
            return self._sql_update_entry(entry_id, **fields)

        with self._lock:
            entry = self._id_index.get(entry_id)
            if not entry:
                return None
            for k, v in fields.items():
                if k == "body" and isinstance(v, str):
                    entry["body"] = v
                    entry["summary_short"] = self._smart_truncate(v, 200)
                    entry["summary_medium"] = self._smart_truncate(v, 500)
                elif k == "title" and isinstance(v, str):
                    entry["title"] = v
                elif k == "data" and isinstance(v, dict):
                    entry["data"].update(v)
                elif k == "type":
                    entry["type"] = v
                elif k == "context_ref" and isinstance(v, str):
                    entry["context_ref"] = v
                elif k == "chain" and (isinstance(v, dict) or v is None):
                    entry["chain"] = v
                elif k == "contexts" and isinstance(v, list):
                    entry["contexts"] = v
                elif k == "tags" and isinstance(v, list):
                    entry["tags"] = v
                elif k == "semantic_tags" and isinstance(v, list):
                    entry["semantic_tags"] = v
            entry["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._dirty = True
        return entry

    def _sql_update_entry(self, entry_id: int, **fields) -> Optional[Dict]:
        """SQLite: update specific fields of a feed entry."""
        sets = []
        params: list = []
        for k, v in fields.items():
            if k == "body" and isinstance(v, str):
                sets.extend(["body = ?", "summary_short = ?", "summary_medium = ?"])
                params.extend([v, self._smart_truncate(v, 200),
                               self._smart_truncate(v, 500)])
            elif k == "title" and isinstance(v, str):
                sets.append("title = ?")
                params.append(v)
            elif k == "data" and isinstance(v, dict):
                # Merge with existing data
                try:
                    row = self._db.execute(
                        "SELECT data_json FROM feed_entries WHERE id = ?",
                        (entry_id,)
                    ).fetchone()
                    if not row:
                        return None
                    existing = json.loads(row["data_json"] or "{}")
                    existing.update(v)
                    sets.append("data_json = ?")
                    params.append(json.dumps(existing, ensure_ascii=False))
                except Exception:
                    sets.append("data_json = ?")
                    params.append(json.dumps(v, ensure_ascii=False))
            elif k == "type" and isinstance(v, str):
                sets.append("type = ?")
                params.append(v)
            elif k == "context_ref" and isinstance(v, str):
                sets.append("context_ref = ?")
                params.append(v)
            elif k == "chain":
                sets.append("chain_json = ?")
                params.append(json.dumps(v) if isinstance(v, dict) else None)
            elif k == "contexts" and isinstance(v, list):
                sets.append("contexts_json = ?")
                params.append(json.dumps(v, ensure_ascii=False))
            elif k == "tags" and isinstance(v, list):
                sets.append("tags_json = ?")
                params.append(json.dumps(v, ensure_ascii=False))
            elif k == "semantic_tags" and isinstance(v, list):
                sets.append("semantic_tags_json = ?")
                params.append(json.dumps(v, ensure_ascii=False))

        if not sets:
            return None

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sets.append("updated_at = ?")
        params.append(now_str)
        params.append(entry_id)

        try:
            self._db.execute(
                f"UPDATE feed_entries SET {', '.join(sets)} WHERE id = ?",
                tuple(params)
            )
            self._db.commit()
        except Exception as e:
            log.warn("feed", f"Ошибка обновления записи {entry_id}: {e}")
            return None

        # Return updated entry
        try:
            row = self._db.execute(
                "SELECT * FROM feed_entries WHERE id = ?", (entry_id,)
            ).fetchone()
            return self._row_to_entry(row) if row else None
        except Exception:
            return None

    def add_context(self, entry_id: int, context: Dict) -> Optional[Dict]:
        """Добавить контентный контекст к существующей записи.

        context: {"type": str, "ref": str, "title": str}
        """
        if self._db:
            try:
                row = self._db.execute(
                    "SELECT contexts_json FROM feed_entries WHERE id = ?",
                    (entry_id,)
                ).fetchone()
                if not row:
                    return None
                contexts = json.loads(row["contexts_json"] or "[]")
                contexts.append(context)
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._db.execute(
                    "UPDATE feed_entries SET contexts_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(contexts, ensure_ascii=False), now_str, entry_id)
                )
                self._db.commit()
                # Return updated entry
                row = self._db.execute(
                    "SELECT * FROM feed_entries WHERE id = ?", (entry_id,)
                ).fetchone()
                return self._row_to_entry(row) if row else None
            except Exception:
                return None

        with self._lock:
            entry = self._id_index.get(entry_id)
            if not entry:
                return None
            if "contexts" not in entry:
                entry["contexts"] = []
            entry["contexts"].append(context)
            entry["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._dirty = True
        return entry

    # ══════════════════════════════════════════════
    #  Pagination
    # ══════════════════════════════════════════════

    # Event types that are internal background noise — not shown to user by default
    _BG_NOISE_TYPES = frozenset({
        "rebalance_done", "housekeep",
    })

    @staticmethod
    def _is_noise(entry: Dict) -> bool:
        """Check if entry is background noise (interrupted/declined/internal)."""
        title = entry.get("title", "")
        data = entry.get("data") or {}
        etype = entry.get("type", "")
        # Interrupted or declined operations
        if data.get("status") == "interrupted":
            return True
        if "прервано" in title or "отклонено" in title:
            return True
        # Internal background event types
        if etype in FeedManager._BG_NOISE_TYPES:
            return True
        return False

    def get_page(self, before_id: int = None, limit: int = 30,
                 tags: List[str] = None,
                 hide_noise: bool = False) -> Dict:
        """Получить страницу записей (результат — от старых к новым).

        Args:
            tags: фильтр по тегам — вернуть только записи, содержащие ВСЕ указанные теги
            hide_noise: скрыть фоновый шум (прервано, отклонено, rebalance, housekeep)
        """
        if self._db:
            return self._sql_get_page(before_id, limit, tags, hide_noise)

        with self._lock:
            source = self._entries
            if tags:
                tag_set = set(t.lower() for t in tags)
                source = [e for e in source
                          if tag_set.issubset(set(e.get("tags", [])))]
            if hide_noise:
                source = [e for e in source if not self._is_noise(e)]

            if before_id is not None:
                idx = None
                for i, e in enumerate(source):
                    if e["id"] == before_id:
                        idx = i
                        break
                if idx is None:
                    return {"items": [], "has_more": False}
                start = max(0, idx - limit)
                items = source[start:idx]
                has_more = start > 0
            else:
                total = len(source)
                start = max(0, total - limit)
                items = source[start:]
                has_more = start > 0
        return {"items": items, "has_more": has_more}

    def _sql_get_page(self, before_id, limit, tags, hide_noise):
        """SQLite: paginated feed query."""
        need_filter = bool(tags) or hide_noise

        if not need_filter:
            # ── Fast path: pure SQL pagination ──
            if before_id is not None:
                rows = self._db.execute("""
                    SELECT * FROM (
                        SELECT * FROM feed_entries WHERE id < ?
                        ORDER BY id DESC LIMIT ?
                    ) sub ORDER BY id ASC
                """, (before_id, limit + 1)).fetchall()
            else:
                rows = self._db.execute("""
                    SELECT * FROM (
                        SELECT * FROM feed_entries
                        ORDER BY id DESC LIMIT ?
                    ) sub ORDER BY id ASC
                """, (limit + 1,)).fetchall()

            if len(rows) > limit:
                items = [self._row_to_entry(r) for r in rows[1:]]
                has_more = True
            else:
                items = [self._row_to_entry(r) for r in rows]
                has_more = False
            return {"items": items, "has_more": has_more}

        # ── Filtered path: over-fetch + Python filter ──
        batch_size = limit * 5 + 50
        if before_id is not None:
            rows = self._db.execute("""
                SELECT * FROM feed_entries WHERE id < ?
                ORDER BY id DESC LIMIT ?
            """, (before_id, batch_size)).fetchall()
        else:
            rows = self._db.execute("""
                SELECT * FROM feed_entries ORDER BY id DESC LIMIT ?
            """, (batch_size,)).fetchall()

        entries = [self._row_to_entry(r) for r in reversed(rows)]

        if tags:
            tag_set = set(t.lower() for t in tags)
            entries = [e for e in entries
                       if tag_set.issubset(set(e.get("tags", [])))]
        if hide_noise:
            entries = [e for e in entries if not self._is_noise(e)]

        total = len(entries)
        items = entries[-limit:] if total > limit else entries
        has_more = total > limit
        return {"items": items, "has_more": has_more}

    # ══════════════════════════════════════════════
    #  Tags
    # ══════════════════════════════════════════════

    def get_all_tags(self, limit: int = 50) -> List[Dict]:
        """Получить все теги с количеством постов.

        Returns: [{"tag": str, "count": int}, ...] sorted by count desc
        """
        if self._db:
            try:
                rows = self._db.execute("""
                    SELECT value AS tag, COUNT(*) AS cnt
                    FROM feed_entries, json_each(feed_entries.tags_json)
                    GROUP BY value
                    ORDER BY cnt DESC
                    LIMIT ?
                """, (limit,)).fetchall()
                return [{"tag": r["tag"], "count": r["cnt"]} for r in rows]
            except Exception:
                return []

        counts: Dict[str, int] = {}
        with self._lock:
            for e in self._entries:
                for t in e.get("tags", []):
                    counts[t] = counts.get(t, 0) + 1
        result = [{"tag": t, "count": c} for t, c in counts.items()]
        result.sort(key=lambda x: x["count"], reverse=True)  # type: ignore[arg-type,return-value]
        return result[:limit]

    # ══════════════════════════════════════════════
    #  Auto-tags (pure logic, backend-agnostic)
    # ══════════════════════════════════════════════

    @classmethod
    def _auto_tags(cls, event_type: str, title: str, body: str,
                   data: dict, contexts: list) -> List[str]:
        """Автоматически сгенерировать контентные теги для записи."""
        tags: List[str] = []

        # 1. Type-based tags
        tags.extend(cls._TYPE_TAGS.get(event_type, []))

        # 2. Keyword-based tags from title + body[:300]
        text = f"{title} {body[:300]}".lower()
        for keyword, tag in cls._KEYWORD_TAGS:
            if keyword in text and tag not in tags:
                tags.append(tag)

        # 3. Context-type tags
        for ctx in contexts:
            ct = ctx.get("type", "")
            if ct == "screenshot" and "скриншот" not in tags:
                tags.append("скриншот")
            elif ct == "resource" and "ресурс" not in tags:
                tags.append("ресурс")
            elif ct == "skill" and "скилл" not in tags:
                tags.append("скилл")

        # 4. Data.label for resources
        label = (data.get("label") or "").lower()
        if label:
            for keyword, tag in cls._KEYWORD_TAGS:
                if keyword in label and tag not in tags:
                    tags.append(tag)

        return tags

    # ══════════════════════════════════════════════
    #  Search
    # ══════════════════════════════════════════════

    def search(self, query: str, tags: List[str] = None,
               limit: int = 20) -> List[Dict]:
        """Поиск по ленте: текст + теги. Единый метод для topic_search.

        Args:
            query: текстовый запрос (ищет в title + body)
            tags:  фильтр по тегам (OR-логика — совпадение хотя бы одного)
            limit: макс. результатов

        Returns: список записей, от новых к старым
        """
        if self._db:
            return self._sql_search(query, tags, limit)

        query_lower = query.strip().lower() if query else ""
        tag_set = set(t.lower() for t in tags) if tags else set()
        results = []
        with self._lock:
            for entry in reversed(self._entries):
                if len(results) >= limit:
                    break
                matched = False
                # Tag match (OR)
                if tag_set:
                    entry_tags = set(entry.get("tags", []))
                    if tag_set & entry_tags:
                        matched = True
                # Text match
                if not matched and query_lower:
                    text = f"{entry.get('title', '')} {entry.get('body', '')[:500]}".lower()
                    if query_lower in text:
                        matched = True
                if matched:
                    results.append(entry)
        return results

    def _sql_search(self, query: str, tags: List[str], limit: int) -> List[Dict]:
        """SQLite: FTS5 search + tag filter."""
        query_text = query.strip() if query else ""
        tag_set = set(t.lower() for t in tags) if tags else set()
        candidates = []

        # Text search via FTS5 or LIKE fallback
        if query_text:
            try:
                # Prepare FTS5 query: each word as a token
                words = [w for w in query_text.split() if len(w) >= 2]
                if words:
                    fts_q = " ".join(f'"{w}"' for w in words)
                    rows = self._db.execute("""
                        SELECT f.* FROM feed_entries f
                        JOIN feed_fts ON feed_fts.rowid = f.id
                        WHERE feed_fts MATCH ?
                        ORDER BY f.ts DESC LIMIT ?
                    """, (fts_q, limit * 3)).fetchall()
                    candidates = [self._row_to_entry(r) for r in rows]
            except Exception:
                pass

            # Fallback to LIKE if FTS5 returned nothing
            if not candidates:
                try:
                    pattern = f"%{query_text}%"
                    rows = self._db.execute("""
                        SELECT * FROM feed_entries
                        WHERE title LIKE ? OR body LIKE ?
                        ORDER BY ts DESC LIMIT ?
                    """, (pattern, pattern, limit * 3)).fetchall()
                    candidates = [self._row_to_entry(r) for r in rows]
                except Exception:
                    pass

        # If only tags, load recent entries
        if not candidates and tag_set:
            try:
                rows = self._db.execute(
                    "SELECT * FROM feed_entries ORDER BY ts DESC LIMIT ?",
                    (limit * 5,)
                ).fetchall()
                candidates = [self._row_to_entry(r) for r in rows]
            except Exception:
                pass

        # Apply tag filter (OR logic) + text match
        results = []
        query_lower = query_text.lower() if query_text else ""
        for entry in candidates:
            if len(results) >= limit:
                break
            matched = False
            if tag_set:
                entry_tags = set(entry.get("tags", []))
                if tag_set & entry_tags:
                    matched = True
            if not matched and query_lower:
                # FTS already filtered, but for LIKE fallback double-check
                matched = True
            if matched:
                results.append(entry)

        return results

    # ══════════════════════════════════════════════
    #  Topic context / analytics
    # ══════════════════════════════════════════════

    def get_topic_context(self, limit: int = 30) -> str:
        """Компактный блок текущих тем для LLM контекста.

        Анализирует последние N записей ленты, собирает топ тегов с количеством.
        Returns: строка "тег(N), тег(N), ..." или "" если нет данных.
        """
        if self._db:
            try:
                rows = self._db.execute("""
                    SELECT value AS tag, COUNT(*) AS cnt
                    FROM (SELECT * FROM feed_entries ORDER BY ts DESC LIMIT ?) recent,
                         json_each(recent.tags_json)
                    GROUP BY value
                    ORDER BY cnt DESC
                    LIMIT 15
                """, (limit,)).fetchall()
                if not rows:
                    return ""
                return ", ".join(f"{r['tag']}({r['cnt']})" for r in rows)
            except Exception:
                return ""

        counts: Dict[str, int] = {}
        with self._lock:
            recent = self._entries[-limit:] if len(self._entries) > limit else self._entries
            for e in recent:
                for t in e.get("tags", []):
                    counts[t] = counts.get(t, 0) + 1
        if not counts:
            return ""
        top = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:15]
        return ", ".join(f"{tag}({cnt})" for tag, cnt in top)

    # ══════════════════════════════════════════════
    #  Getters
    # ══════════════════════════════════════════════

    def get_entries_by_ids(self, ids: List[int]) -> List[Dict]:
        """Получить конкретные записи по ID."""
        if self._db:
            if not ids:
                return []
            try:
                placeholders = ",".join("?" * len(ids))
                rows = self._db.execute(
                    f"SELECT * FROM feed_entries WHERE id IN ({placeholders}) "
                    "ORDER BY id ASC",
                    tuple(ids)
                ).fetchall()
                return [self._row_to_entry(r) for r in rows]
            except Exception:
                return []

        with self._lock:
            return [self._id_index[i] for i in ids if i in self._id_index]

    def get_last(self, n: int = 1) -> List[Dict]:
        """Последние N записей."""
        if self._db:
            try:
                rows = self._db.execute("""
                    SELECT * FROM (
                        SELECT * FROM feed_entries ORDER BY id DESC LIMIT ?
                    ) sub ORDER BY id ASC
                """, (n,)).fetchall()
                return [self._row_to_entry(r) for r in rows]
            except Exception:
                return []

        with self._lock:
            return list(self._entries[-n:])

    def get_recent_tasks(self, limit: int = 10) -> List[Dict]:
        """Последние N завершённых/проваленных задач для контекста «недавние действия».

        Фильтрует по типам: task_reviewing, task_failed, task_aborted.
        Возвращает от новых к старым.
        """
        _TASK_TYPES = {"task_reviewing", "task_failed", "task_aborted"}

        if self._db:
            try:
                rows = self._db.execute("""
                    SELECT * FROM feed_entries
                    WHERE type IN ('task_reviewing', 'task_failed', 'task_aborted')
                    ORDER BY ts DESC LIMIT ?
                """, (limit,)).fetchall()
                return [self._row_to_entry(r) for r in rows]
            except Exception:
                return []

        with self._lock:
            result = []
            for entry in reversed(self._entries):
                if entry.get("type") in _TASK_TYPES:
                    result.append(entry)
                    if len(result) >= limit:
                        break
            return result

    def count(self) -> int:
        """Общее количество записей в ленте."""
        if self._db:
            try:
                return self._db.execute(
                    "SELECT COUNT(*) FROM feed_entries"
                ).fetchone()[0]
            except Exception:
                return 0

        return len(self._entries)
