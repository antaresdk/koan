"""
Koan SQLite Store — Единый хранилище на SQLite (FTS5 + sqlite-vec).

Три фазы миграции реализованы в одном модуле:
  Фаза 1: FTS5 полнотекстовый поиск (stdlib sqlite3, 0 зависимостей)
  Фаза 2: Все сущности + вектора в одном koan.db
  Фаза 3: sqlite-vec для in-database cosine similarity

Совместимость:
  - Миграция из JSON при первом запуске (прозрачная)
  - API идентичен entity_store.EntityManager / vector_store.VectorIndex
  - Все протоколы EntityManagerProtocol / VectorStoreProtocol сохранены
"""

from __future__ import annotations

from core_store_owner import (CoreStoreUnavailable, _acquire_for_database,
                              _assert_admission_owned)

import json
import sqlite3
import struct
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from concurrency import ConcurrentModificationError

from logger import log
from _sqlite_vec import VecMixin
from _sqlite_tags import TagsMixin
from _sqlite_hash import HashMixin


# ═══════════════════════════════════════════
#  Константы
# ═══════════════════════════════════════════

DB_FILENAME = "koan.db"
DB_VERSION = 3  # Версия схемы для миграций

# Valid lifecycle transitions for entity status
LIFECYCLE_TRANSITIONS = {
    "created":    ("executing", "cancelled"),
    "executing":  ("done", "failed", "cancelled"),
    "failed":     ("created",),     # retry → reset
    "cancelled":  ("created",),     # restart
    "done":       (),               # terminal
}

# Максимум результатов FTS5
FTS_MAX_RESULTS = 500

# sqlite-vec: доступность определяется при инициализации
_VEC_AVAILABLE = False
_VEC_MODULE = None


def _try_load_vec(conn: sqlite3.Connection) -> bool:
    """Попытаться загрузить sqlite-vec расширение."""
    global _VEC_AVAILABLE, _VEC_MODULE
    if _VEC_AVAILABLE:
        # Уже загружен в другом соединении — загружаем и в это
        try:
            conn.enable_load_extension(True)
            _VEC_MODULE.load(conn)
            return True
        except Exception:
            return False
    try:
        import sqlite_vec
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        _VEC_AVAILABLE = True
        _VEC_MODULE = sqlite_vec
        return True
    except (ImportError, OSError, sqlite3.OperationalError):
        return False


def _serialize_f32(vec: list) -> bytes:
    """Сериализовать float32 вектор в bytes для sqlite-vec / BLOB."""
    return struct.pack(f"{len(vec)}f", *vec)


def _deserialize_f32(blob: bytes) -> list:
    """Десериализовать bytes обратно в float32 вектор."""
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


def _join_search_text(value: Any) -> str:
    """Flatten optional strings/lists into a single FTS-safe text blob."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple, set)):
        parts: list[str] = []
        for item in value:
            text = _join_search_text(item)
            if text:
                parts.append(text)
        return " ".join(parts)
    return ""


# ═══════════════════════════════════════════
#  KoanDatabase — ядро
# ═══════════════════════════════════════════

class AtomicWriteAborted(RuntimeError):
    """A nested operation aborted an atomic write, even if its caller caught it."""


class _CoordinatedConnection(sqlite3.Connection):
    """Keep existing CRUD commits inside an explicitly owned atomic unit."""

    atomic_depth = 0
    rollback_only = False

    def commit(self):
        if not self.atomic_depth:
            return super().commit()

    def rollback(self):
        if self.atomic_depth:
            self.rollback_only = True
        else:
            return super().rollback()

    def executescript(self, sql_script):
        if self.atomic_depth:
            self.rollback_only = True
            raise AtomicWriteAborted("executescript inside atomic_write")
        return super().executescript(sql_script)


class KoanDatabase(VecMixin, TagsMixin, HashMixin):
    """Единая SQLite база данных Koan.

    Обеспечивает:
    - Таблицы entity_types (реестр) + entity_entries (данные) + FTS5 индекс
    - Таблицу vector_index для эмбеддингов (BLOB + опционально sqlite-vec)
    - Атомарные транзакции, WAL mode, thread-safe
    """

    def __init__(self, db_path: str, *, initialize: bool = True):
        self._owner_admission = (None if db_path == ":memory:" else
                                 _acquire_for_database(db_path, must_exist=not initialize))
        self._db_path = (db_path if self._owner_admission is None else
                         self._owner_admission.db_path)
        self._initialize = initialize
        self._local = threading.local()
        self._lock = threading.Lock()
        self._vec_available = False
        self._vec_dim: int = 0

        # Инициализация на основном потоке
        conn = self._get_conn()
        if initialize:
            self._init_schema(conn)
            log.ok("sqlite", f"БД: {db_path} (vec={'да' if self._vec_available else 'нет'})")

    def _get_conn(self) -> sqlite3.Connection:
        """Получить thread-local connection."""
        conn = getattr(self._local, "conn", None)
        if self._owner_admission is not None:
            _assert_admission_owned(self._owner_admission, recheck=conn is None)
        if conn is None:
            conn = sqlite3.connect(self._db_path, uri=False, timeout=30, factory=_CoordinatedConnection)
            conn.row_factory = sqlite3.Row
            if self._initialize:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            # Пробуем sqlite-vec
            if self._initialize and _try_load_vec(conn):
                self._vec_available = True
            self._local.conn = conn
        return conn

    def _init_schema(self, conn: sqlite3.Connection):
        """Создать/обновить схему БД."""
        conn.executescript("""
            -- Реестр типов сущностей
            CREATE TABLE IF NOT EXISTS entity_types (
                type_id     TEXT PRIMARY KEY,
                title       TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                icon        TEXT NOT NULL DEFAULT '📦',
                builtin     INTEGER NOT NULL DEFAULT 0,
                schema_json TEXT NOT NULL DEFAULT '{}',
                storage     TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL DEFAULT '',
                updated_at  TEXT NOT NULL DEFAULT ''
            );

            -- Записи сущностей (все типы в одной таблице)
            CREATE TABLE IF NOT EXISTS entity_entries (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                type_id      TEXT NOT NULL,
                title        TEXT NOT NULL DEFAULT '',
                description  TEXT NOT NULL DEFAULT '',
                data_json    TEXT NOT NULL DEFAULT '{}',
                status       TEXT NOT NULL DEFAULT 'done',
                parent_id    INTEGER,
                action_uuid  TEXT,
                started_at   TEXT,
                completed_at TEXT,
                error        TEXT,
                created_at   TEXT NOT NULL DEFAULT '',
                updated_at   TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (type_id) REFERENCES entity_types(type_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_entries_type ON entity_entries(type_id);
            CREATE INDEX IF NOT EXISTS idx_entries_type_id ON entity_entries(type_id, id);
            CREATE INDEX IF NOT EXISTS idx_entries_type_created ON entity_entries(type_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_entries_type_updated ON entity_entries(type_id, updated_at);
            CREATE INDEX IF NOT EXISTS idx_entries_status ON entity_entries(type_id, status);
            CREATE INDEX IF NOT EXISTS idx_entries_parent ON entity_entries(parent_id);
            CREATE INDEX IF NOT EXISTS idx_entries_uuid ON entity_entries(action_uuid);

            -- FTS5 индекс для полнотекстового поиска
            CREATE VIRTUAL TABLE IF NOT EXISTS entity_fts USING fts5(
                title,
                description,
                data_text,
                content=entity_entries,
                content_rowid=id,
                tokenize='unicode61 remove_diacritics 2'
            );

            -- Триггеры для синхронизации FTS5
            CREATE TRIGGER IF NOT EXISTS entity_fts_ai AFTER INSERT ON entity_entries BEGIN
                INSERT INTO entity_fts(rowid, title, description, data_text)
                VALUES (new.id, new.title, new.description, new.data_json);
            END;
            CREATE TRIGGER IF NOT EXISTS entity_fts_ad AFTER DELETE ON entity_entries BEGIN
                INSERT INTO entity_fts(entity_fts, rowid, title, description, data_text)
                VALUES ('delete', old.id, old.title, old.description, old.data_json);
            END;
            CREATE TRIGGER IF NOT EXISTS entity_fts_au AFTER UPDATE ON entity_entries BEGIN
                INSERT INTO entity_fts(entity_fts, rowid, title, description, data_text)
                VALUES ('delete', old.id, old.title, old.description, old.data_json);
                INSERT INTO entity_fts(rowid, title, description, data_text)
                VALUES (new.id, new.title, new.description, new.data_json);
            END;

            CREATE VIRTUAL TABLE IF NOT EXISTS person_search USING fts5(
                person_id UNINDEXED,
                display_name,
                aliases,
                value_redacted,
                summary_short,
                summary_medium,
                topics,
                tokenize='unicode61 remove_diacritics 2'
            );

            -- Теги сущностей (many-to-many, нормализованные)
            CREATE TABLE IF NOT EXISTS entity_tags (
                type_id     TEXT NOT NULL,
                entry_id    INTEGER NOT NULL,
                tag         TEXT NOT NULL,
                PRIMARY KEY (type_id, entry_id, tag)
            );
            CREATE INDEX IF NOT EXISTS idx_tags_tag ON entity_tags(tag);
            CREATE INDEX IF NOT EXISTS idx_tags_type_tag ON entity_tags(type_id, tag);

            -- Тип с записями не удаляется (T-2590). Внешний ключ этого не
            -- держит: PRAGMA foreign_keys включается на каждом соединении, и
            -- любое чужое соединение (скрипт, консоль sqlite3) по умолчанию
            -- удаляет тип молча, оставляя записи сиротами, а код, который
            -- сторожится has_type(), — выключенным. Триггер срабатывает на
            -- любом соединении. remove_type() сначала удаляет записи.
            CREATE TRIGGER IF NOT EXISTS entity_types_keep_nonempty
            BEFORE DELETE ON entity_types
            WHEN EXISTS (SELECT 1 FROM entity_entries WHERE type_id = old.type_id)
            BEGIN
                SELECT RAISE(ABORT, 'entity type has entries: delete the entries first');
            END;

            -- Каскадное удаление тегов при удалении записи
            CREATE TRIGGER IF NOT EXISTS entity_tags_ad AFTER DELETE ON entity_entries BEGIN
                DELETE FROM entity_tags WHERE type_id = old.type_id AND entry_id = old.id;
            END;

            -- Векторный индекс (embeddings как BLOB)
            CREATE TABLE IF NOT EXISTS vector_meta (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                type_id     TEXT NOT NULL,
                entry_id    INTEGER NOT NULL,
                title       TEXT NOT NULL DEFAULT '',
                text_preview TEXT NOT NULL DEFAULT '',
                embedding   BLOB,
                indexed_at  TEXT NOT NULL DEFAULT '',
                UNIQUE(type_id, entry_id)
            );
            CREATE INDEX IF NOT EXISTS idx_vector_type ON vector_meta(type_id);

            -- Хеши индексированного контента (для incremental reindex)
            CREATE TABLE IF NOT EXISTS index_hashes (
                kind        TEXT NOT NULL,
                ref         TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                idx_type_id TEXT NOT NULL DEFAULT '',
                idx_entry_id INTEGER NOT NULL DEFAULT 0,
                indexed_at  TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (kind, ref)
            );
            CREATE INDEX IF NOT EXISTS idx_hashes_vec ON index_hashes(idx_type_id, idx_entry_id);

            -- Метаданные БД
            CREATE TABLE IF NOT EXISTS db_meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );

            -- ═══ Feed: хронологическая лента событий (Stage E) ═══
            CREATE TABLE IF NOT EXISTS feed_entries (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                ts              REAL NOT NULL,
                time_str        TEXT NOT NULL DEFAULT '',
                type            TEXT NOT NULL DEFAULT '',
                title           TEXT NOT NULL DEFAULT '',
                body            TEXT NOT NULL DEFAULT '',
                summary_short   TEXT NOT NULL DEFAULT '',
                summary_medium  TEXT NOT NULL DEFAULT '',
                data_json       TEXT NOT NULL DEFAULT '{}',
                source          TEXT NOT NULL DEFAULT 'system',
                context_ref     TEXT NOT NULL DEFAULT '',
                chain_json      TEXT,
                contexts_json   TEXT NOT NULL DEFAULT '[]',
                tags_json       TEXT NOT NULL DEFAULT '[]',
                semantic_tags_json TEXT NOT NULL DEFAULT '[]',
                updated_at      TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_feed_ts ON feed_entries(ts);
            CREATE INDEX IF NOT EXISTS idx_feed_type ON feed_entries(type);
            CREATE INDEX IF NOT EXISTS idx_feed_source ON feed_entries(source);

            -- FTS5 для поиска по ленте
            CREATE VIRTUAL TABLE IF NOT EXISTS feed_fts USING fts5(
                title, body,
                content=feed_entries, content_rowid=id,
                tokenize='unicode61 remove_diacritics 2'
            );
            CREATE TRIGGER IF NOT EXISTS feed_fts_ai AFTER INSERT ON feed_entries BEGIN
                INSERT INTO feed_fts(rowid, title, body)
                VALUES (new.id, new.title, new.body);
            END;
            CREATE TRIGGER IF NOT EXISTS feed_fts_ad AFTER DELETE ON feed_entries BEGIN
                INSERT INTO feed_fts(feed_fts, rowid, title, body)
                VALUES ('delete', old.id, old.title, old.body);
            END;
            CREATE TRIGGER IF NOT EXISTS feed_fts_au AFTER UPDATE ON feed_entries BEGIN
                INSERT INTO feed_fts(feed_fts, rowid, title, body)
                VALUES ('delete', old.id, old.title, old.body);
                INSERT INTO feed_fts(rowid, title, body)
                VALUES (new.id, new.title, new.body);
            END;
        """)

        # Миграции для существующих БД (ALTER TABLE и т.д.)
        self._run_migrations(conn)

        # Записываем текущую версию
        conn.execute(
            "INSERT OR REPLACE INTO db_meta(key, value) VALUES (?, ?)",
            ("schema_version", str(DB_VERSION))
        )

        # Создаём sqlite-vec виртуальную таблицу если доступна
        if self._vec_available:
            self._ensure_vec_table(conn)

        conn.commit()

    def _ensure_vec_table(self, conn: sqlite3.Connection, dim: int = 0):
        """Создать/пересоздать vec0 виртуальную таблицу."""
        if not self._vec_available:
            return
        if dim > 0:
            self._vec_dim = dim
        if self._vec_dim <= 0:
            # Попробуем определить из существующих данных
            row = conn.execute(
                "SELECT embedding FROM vector_meta WHERE embedding IS NOT NULL LIMIT 1"
            ).fetchone()
            if row and row[0]:
                self._vec_dim = len(row[0]) // 4
            else:
                return  # Нет данных — создадим позже
        try:
            conn.execute("DROP TABLE IF EXISTS vector_vec0")
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS vector_vec0 USING vec0("
                f"  id INTEGER PRIMARY KEY,"
                f"  embedding float[{self._vec_dim}]"
                f")"
            )
            # Заполняем из vector_meta
            rows = conn.execute(
                "SELECT id, embedding FROM vector_meta WHERE embedding IS NOT NULL"
            ).fetchall()
            for row in rows:
                conn.execute(
                    "INSERT OR REPLACE INTO vector_vec0(id, embedding) VALUES (?, ?)",
                    (row[0], row[1])
                )
            conn.commit()
        except Exception as e:
            log.warn("sqlite", f"Ошибка создания vec0: {e}")
            self._vec_available = False

    # ═══════════════════════════════════════════
    #  Schema migrations
    # ═══════════════════════════════════════════

    def _run_migrations(self, conn: sqlite3.Connection):
        """Запустить миграции для существующих БД."""
        row = conn.execute(
            "SELECT value FROM db_meta WHERE key='schema_version'"
        ).fetchone()
        current = int(row[0]) if row else 1
        if current < 2:
            self._migrate_to_v2(conn)
            current = 2
        if current < 3:
            self._migrate_to_v3(conn)

    def _migrate_to_v2(self, conn: sqlite3.Connection):
        """v2: lifecycle columns on entity_entries, contour on entity_types."""
        # Проверяем какие колонки уже есть (для новых БД они уже в CREATE TABLE)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(entity_entries)").fetchall()}
        if "status" not in cols:
            conn.execute("ALTER TABLE entity_entries ADD COLUMN status TEXT NOT NULL DEFAULT 'done'")
            conn.execute("ALTER TABLE entity_entries ADD COLUMN parent_id INTEGER")
            conn.execute("ALTER TABLE entity_entries ADD COLUMN action_uuid TEXT")
            conn.execute("ALTER TABLE entity_entries ADD COLUMN started_at TEXT")
            conn.execute("ALTER TABLE entity_entries ADD COLUMN completed_at TEXT")
            conn.execute("ALTER TABLE entity_entries ADD COLUMN error TEXT")
            # Индексы
            conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_status ON entity_entries(type_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_parent ON entity_entries(parent_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_uuid ON entity_entries(action_uuid)")
            conn.commit()
            count = conn.execute("SELECT COUNT(*) FROM entity_entries").fetchone()[0]
            log.ok("sqlite", f"Миграция v2: lifecycle columns ({count} записей → status='done')")

        # contour на entity_types — хук для двухконтурности
        type_cols = {r[1] for r in conn.execute("PRAGMA table_info(entity_types)").fetchall()}
        if "contour" not in type_cols:
            conn.execute("ALTER TABLE entity_types ADD COLUMN contour TEXT NOT NULL DEFAULT ''")
            conn.commit()
            log.ok("sqlite", "Миграция v2: contour column на entity_types")

    def _migrate_to_v3(self, conn: sqlite3.Connection):
        """v3: add dedicated person_search FTS projection."""
        conn.execute("BEGIN")
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS person_search USING fts5(
                    person_id UNINDEXED,
                    display_name,
                    aliases,
                    value_redacted,
                    summary_short,
                    summary_medium,
                    topics,
                    tokenize='unicode61 remove_diacritics 2'
                )
                """
            )
            conn.commit()
            log.ok("sqlite", "Миграция v3: person_search FTS projection")
        except Exception:
            conn.rollback()
            raise

    # ═══ Низкоуровневые операции ═══

    @contextmanager
    def durable_snapshot(self):
        """Sync all preceding WAL commits, then hold that exact database state.

        FULL on a later reader alone does not sync earlier NORMAL commits. A
        completed FULL checkpoint does. The data_version comparison closes the
        gap between checkpoint and writer lock: any intervening commit refuses
        the handoff. Busy, partial checkpoints and unsupported journal modes
        fail closed. This context must not be nested in another transaction.
        """
        conn = self._get_conn()
        if conn.in_transaction or conn.atomic_depth:
            raise AtomicWriteAborted("durability barrier requires an unowned connection")
        previous_sync = conn.execute("PRAGMA main.synchronous").fetchone()[0]
        try:
            conn.execute("PRAGMA main.synchronous=FULL")
            if (conn.execute("PRAGMA main.synchronous").fetchone()[0] < 2
                    or conn.execute("PRAGMA main.journal_mode").fetchone()[0].lower() != "wal"):
                raise AtomicWriteAborted("durability barrier unavailable")
            version = conn.execute("PRAGMA main.data_version").fetchone()[0]
            checkpoint = conn.execute("PRAGMA main.wal_checkpoint(FULL)").fetchone()
            if (not checkpoint or checkpoint[0] != 0 or checkpoint[1] < 0
                    or checkpoint[1] != checkpoint[2]):
                raise AtomicWriteAborted("durability checkpoint incomplete")
            with self.atomic_write():
                if conn.execute("PRAGMA main.data_version").fetchone()[0] != version:
                    raise AtomicWriteAborted("canonical state changed after durability barrier")
                yield self
        finally:
            conn.execute(f"PRAGMA main.synchronous={int(previous_sync)}")

    @contextmanager
    def atomic_write(self):
        """One thread-local BEGIN IMMEDIATE; nested failures poison the whole unit.

        Existing CRUD/tag helpers may call connection.commit: publication belongs
        to this context until it exits. Schema/bootstrap must finish beforehand.
        """
        conn = self._get_conn()
        outer = conn.atomic_depth == 0
        if outer:
            if conn.in_transaction:
                raise AtomicWriteAborted("unowned transaction before atomic_write")
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback_only = False
        conn.atomic_depth += 1
        failed = False
        try:
            yield self
        except BaseException:
            failed = True
            conn.rollback_only = True
            raise
        finally:
            conn.atomic_depth -= 1
            if outer:
                aborted = conn.rollback_only
                conn.rollback_only = False
                if aborted:
                    sqlite3.Connection.rollback(conn)
                    if not failed:
                        raise AtomicWriteAborted("atomic write marked rollback-only")
                else:
                    try:
                        sqlite3.Connection.commit(conn)
                    except BaseException:
                        sqlite3.Connection.rollback(conn)
                        raise

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        """Выполнить SQL запрос."""
        conn = self._get_conn()
        return conn.execute(sql, params)

    def ensure_signal_import_schema(self) -> str:
        """Add the canonical bridge ledger; does not import any observation."""
        with self.atomic_write():
            self.execute("CREATE TABLE IF NOT EXISTS signal_import_meta "
                         "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.execute("INSERT OR IGNORE INTO signal_import_meta VALUES ('db_uuid', ?)",
                         (str(uuid.uuid4()),))
            self.execute("""CREATE TABLE IF NOT EXISTS signal_import_receipts (
                origin_key TEXT PRIMARY KEY, source_uuid TEXT NOT NULL,
                segment_id TEXT NOT NULL, episode_id INTEGER NOT NULL,
                proof_sha256 TEXT NOT NULL, target_db_uuid TEXT NOT NULL,
                receipt_json TEXT NOT NULL)""")
            self.execute("""CREATE TABLE IF NOT EXISTS signal_import_evidence (
                origin_key TEXT PRIMARY KEY REFERENCES signal_import_receipts(origin_key),
                before_entry_id INTEGER NOT NULL REFERENCES entity_entries(id) ON DELETE CASCADE,
                after_entry_id INTEGER NOT NULL REFERENCES entity_entries(id) ON DELETE CASCADE,
                before_resource_entry_id INTEGER NOT NULL REFERENCES entity_entries(id) ON DELETE CASCADE,
                after_resource_entry_id INTEGER NOT NULL REFERENCES entity_entries(id) ON DELETE CASCADE,
                transition_entry_id INTEGER REFERENCES entity_entries(id) ON DELETE CASCADE,
                proof_sha256 TEXT NOT NULL, payload BLOB NOT NULL)""")
            row = self.execute("SELECT value FROM signal_import_meta WHERE key='db_uuid'").fetchone()
        return str(row[0])

    def executemany(self, sql: str, params_list: list) -> sqlite3.Cursor:
        """Выполнить SQL для списка параметров."""
        conn = self._get_conn()
        return conn.executemany(sql, params_list)

    def commit(self):
        """Закоммитить транзакцию."""
        conn = self._get_conn()
        conn.commit()

    def checkpoint_wal(self, *, truncate: bool = True) -> None:
        """Слить WAL в основной файл (освобождает место после долгой сессии)."""
        mode = "TRUNCATE" if truncate else "PASSIVE"
        conn = self._get_conn()
        try:
            row = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
            conn.commit()
            if row is not None:
                log.data("sqlite", "wal_checkpoint", f"{mode} busy={row[0]} log={row[1]} done={row[2]}")
        except Exception as exc:
            log.warn("sqlite", f"wal_checkpoint failed: {exc}")

    def close(self):
        """Закрыть соединение текущего потока."""
        conn = getattr(self._local, "conn", None)
        if conn:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    @property
    def vec_available(self) -> bool:
        return self._vec_available

    @property
    def path(self) -> str:
        return self._db_path

    # ═══════════════════════════════════════════
    #  Entity Types CRUD
    # ═══════════════════════════════════════════

    def upsert_type(self, type_id: str, title: str, description: str = "",
                    icon: str = "📦", builtin: bool = False,
                    schema: Optional[Dict] = None, storage: str = "",
                    created_at: str = "", updated_at: str = "") -> bool:
        """Создать или обновить тип сущности. Возвращает True если был INSERT."""
        conn = self._get_conn()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        row = conn.execute("SELECT type_id FROM entity_types WHERE type_id=?", (type_id,)).fetchone()
        if row:
            conn.execute("""
                UPDATE entity_types SET title=?, description=?, icon=?, builtin=?,
                    schema_json=?, storage=?, updated_at=?
                WHERE type_id=?
            """, (title, description, icon, int(builtin),
                  json.dumps(schema or {}, ensure_ascii=False), storage,
                  updated_at or now, type_id))
            conn.commit()
            return False
        else:
            conn.execute("""
                INSERT INTO entity_types(type_id, title, description, icon, builtin,
                    schema_json, storage, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (type_id, title, description, icon, int(builtin),
                  json.dumps(schema or {}, ensure_ascii=False), storage,
                  created_at or now, updated_at or now))
            conn.commit()
            return True

    def get_type(self, type_id: str) -> Optional[Dict[str, Any]]:
        """Получить тип сущности."""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM entity_types WHERE type_id=?", (type_id,)).fetchone()
        if not row:
            return None
        return self._row_to_type(row)

    def list_types(self, include_builtin: bool = True) -> List[Dict[str, Any]]:
        """Список всех типов."""
        conn = self._get_conn()
        if include_builtin:
            rows = conn.execute("SELECT * FROM entity_types ORDER BY type_id").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM entity_types WHERE builtin=0 ORDER BY type_id"
            ).fetchall()
        return [self._row_to_type(r) for r in rows]

    def remove_type(self, type_id: str) -> bool:
        """Удалить тип и все его записи."""
        conn = self._get_conn()
        conn.execute("DELETE FROM entity_tags WHERE type_id=?", (type_id,))
        conn.execute("DELETE FROM entity_entries WHERE type_id=?", (type_id,))
        conn.execute("DELETE FROM vector_meta WHERE type_id=?", (type_id,))
        cur = conn.execute("DELETE FROM entity_types WHERE type_id=?", (type_id,))
        conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def _row_to_type(row: sqlite3.Row) -> Dict[str, Any]:
        """Конвертировать строку entity_types в dict."""
        d = dict(row)
        d["builtin"] = bool(d.get("builtin", 0))
        try:
            d["schema"] = json.loads(d.pop("schema_json", "{}"))
        except (json.JSONDecodeError, TypeError):
            d["schema"] = {}
        return d

    # ═══════════════════════════════════════════
    #  Entity Entries CRUD
    # ═══════════════════════════════════════════

    def add_entry(self, type_id: str, title: str, description: str = "",
                  data: Optional[Dict] = None, *,
                  status: str = "done", parent_id: Optional[int] = None,
                  action_uuid: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Добавить запись. Возвращает dict с id или None."""
        conn = self._get_conn()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        data_json = json.dumps(data or {}, ensure_ascii=False)
        cur = conn.execute("""
            INSERT INTO entity_entries(type_id, title, description, data_json,
                                       status, parent_id, action_uuid,
                                       created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (type_id, title, description, data_json,
              status, parent_id, action_uuid, now, now))
        conn.commit()
        return {
            "id": cur.lastrowid,
            "type_id": type_id,
            "title": title,
            "description": description,
            "data": data or {},
            "status": status,
            "parent_id": parent_id,
            "action_uuid": action_uuid,
            "created_at": now,
            "updated_at": now,
        }

    def get_entry(self, type_id: str, entry_id: int) -> Optional[Dict[str, Any]]:
        """Получить запись по ID."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM entity_entries WHERE type_id=? AND id=?",
            (type_id, entry_id)
        ).fetchone()
        if not row:
            return None
        return self._row_to_entry(row)

    def update_entry(self, type_id: str, entry_id: int, *,
                     title: Optional[str] = None,
                     description: Optional[str] = None,
                     data: Optional[Dict] = None,
                     status: Optional[str] = None,
                     parent_id: Optional[int] = ...,
                     started_at: Optional[str] = ...,
                     completed_at: Optional[str] = ...,
                     error: Optional[str] = ...) -> Optional[Dict[str, Any]]:
        """Обновить запись. Возвращает обновлённую запись или None.

        Для lifecycle полей (parent_id, started_at, completed_at, error):
        - Не передан (default=...) → поле не трогается
        - Передан None → обнулить
        - Передано значение → установить
        """
        conn = self._get_conn()
        existing = self.get_entry(type_id, entry_id)
        if not existing:
            return None

        new_title = title if title is not None else existing["title"]
        new_desc = description if description is not None else existing["description"]
        if data is not None:
            new_data = existing.get("data", {})
            if isinstance(new_data, dict) and isinstance(data, dict):
                new_data.update(data)
            else:
                new_data = data
        else:
            new_data = existing.get("data", {})

        new_status = status if status is not None else existing.get("status", "done")

        now = time.strftime("%Y-%m-%d %H:%M:%S")
        data_json = json.dumps(new_data, ensure_ascii=False)

        # Собираем SET-часть динамически для lifecycle полей
        set_parts = ["title=?", "description=?", "data_json=?", "status=?", "updated_at=?"]
        params = [new_title, new_desc, data_json, new_status, now]

        # Lifecycle поля: обновляем только если явно переданы (не ...)
        _sentinel = ...
        if parent_id is not _sentinel:
            set_parts.append("parent_id=?")
            params.append(parent_id)
        if started_at is not _sentinel:
            set_parts.append("started_at=?")
            params.append(started_at)
        if completed_at is not _sentinel:
            set_parts.append("completed_at=?")
            params.append(completed_at)
        if error is not _sentinel:
            set_parts.append("error=?")
            params.append(error)

        params.extend([type_id, entry_id])
        conn.execute(
            f"UPDATE entity_entries SET {', '.join(set_parts)} WHERE type_id=? AND id=?",
            tuple(params),
        )
        conn.commit()
        return {
            "id": entry_id,
            "type_id": type_id,
            "title": new_title,
            "description": new_desc,
            "data": new_data,
            "status": new_status,
            "parent_id": parent_id if parent_id is not _sentinel else existing.get("parent_id"),
            "started_at": started_at if started_at is not _sentinel else existing.get("started_at"),
            "completed_at": completed_at if completed_at is not _sentinel else existing.get("completed_at"),
            "error": error if error is not _sentinel else existing.get("error"),
            "created_at": existing.get("created_at", ""),
            "updated_at": now,
        }

    def remove_entry(self, type_id: str, entry_id: int) -> bool:
        """Удалить запись. Возвращает True если удалена."""
        conn = self._get_conn()
        # Удаляем также из vector_meta
        conn.execute(
            "DELETE FROM vector_meta WHERE type_id=? AND entry_id=?",
            (type_id, entry_id)
        )
        cur = conn.execute(
            "DELETE FROM entity_entries WHERE type_id=? AND id=?",
            (type_id, entry_id)
        )
        conn.commit()
        return cur.rowcount > 0

    def reindex_person_search(self, person_id: int | str) -> bool:
        """Rebuild the dedicated person_search FTS row for a profile."""
        try:
            entry_id = int(str(person_id).strip())
        except (TypeError, ValueError):
            return False

        conn = self._get_conn()
        profile_row = conn.execute(
            "SELECT * FROM entity_entries WHERE type_id='person_profile' AND id=?",
            (entry_id,),
        ).fetchone()
        if not profile_row:
            self.delete_person_search(entry_id)
            return False

        profile = self._row_to_entry(profile_row, full=True)
        profile_data = profile.get("data") or {}
        identifier_rows = conn.execute(
            """
            SELECT * FROM entity_entries
            WHERE type_id='person_identifier'
              AND json_extract(data_json, '$.person_id') = ?
            ORDER BY id
            """,
            (str(entry_id),),
        ).fetchall()

        redacted_values: list[str] = []
        for row in identifier_rows:
            item = self._row_to_entry(row, full=True)
            value_redacted = str((item.get("data") or {}).get("value_redacted") or "").strip()
            if value_redacted:
                redacted_values.append(value_redacted)

        display_name = (
            str(profile_data.get("display_name") or "").strip()
            or str(profile.get("title") or "").strip()
            or str(profile_data.get("summary_short") or "").strip()
        )
        aliases = _join_search_text(profile_data.get("aliases"))
        summary_short = str(profile_data.get("summary_short") or "").strip()
        summary_medium = str(profile_data.get("summary_medium") or "").strip()
        topics = _join_search_text(profile_data.get("topics"))
        value_redacted_text = " ".join(dict.fromkeys(redacted_values))

        conn.execute("DELETE FROM person_search WHERE rowid=?", (entry_id,))
        conn.execute(
            """
            INSERT INTO person_search(
                rowid, person_id, display_name, aliases, value_redacted,
                summary_short, summary_medium, topics
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                str(entry_id),
                display_name,
                aliases,
                value_redacted_text,
                summary_short,
                summary_medium,
                topics,
            ),
        )
        conn.commit()
        return True

    def delete_person_search(self, person_id: int | str) -> None:
        """Delete a dedicated person_search FTS row if it exists."""
        try:
            entry_id = int(str(person_id).strip())
        except (TypeError, ValueError):
            return
        conn = self._get_conn()
        conn.execute("DELETE FROM person_search WHERE rowid=?", (entry_id,))
        conn.commit()

    def search_person_search(self, query: str, *, limit: int = 20) -> List[Dict[str, Any]]:
        """Search the dedicated person_search FTS projection."""
        text = str(query or "").strip()
        if not text:
            return []

        conn = self._get_conn()
        rows: list[sqlite3.Row] = []
        safe_query = self._fts_escape(text)
        if safe_query:
            try:
                rows = conn.execute(
                    """
                    SELECT rowid, person_id, display_name, aliases, value_redacted,
                           summary_short, summary_medium, topics,
                           bm25(person_search) AS rank
                    FROM person_search
                    WHERE person_search MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (safe_query, max(1, int(limit))),
                ).fetchall()
            except sqlite3.Error:
                rows = []

        if not rows:
            like = f"%{text}%"
            rows = conn.execute(
                """
                SELECT rowid, person_id, display_name, aliases, value_redacted,
                       summary_short, summary_medium, topics,
                       0.0 AS rank
                FROM person_search
                WHERE display_name LIKE ?
                   OR aliases LIKE ?
                   OR value_redacted LIKE ?
                   OR summary_short LIKE ?
                   OR summary_medium LIKE ?
                   OR topics LIKE ?
                LIMIT ?
                """,
                (like, like, like, like, like, like, max(1, int(limit))),
            ).fetchall()

        return [dict(row) for row in rows]

    def list_entries(self, type_id: str, *, limit: int = 0, offset: int = 0,
                     sort_by: str = "", sort_order: str = "desc",
                     filter_field: str = "", filter_value: str = "",
                     fields: Optional[List[str]] = None) -> Tuple[List[Dict], int]:
        """Список записей с пагинацией/сортировкой/фильтрацией.

        Returns:
            (items, total_count)
        """
        conn = self._get_conn()

        # Базовый подсчёт
        total = conn.execute(
            "SELECT COUNT(*) FROM entity_entries WHERE type_id=?", (type_id,)
        ).fetchone()[0]

        # Построение запроса
        where_parts = ["type_id = ?"]
        params: list = [type_id]

        if filter_field and filter_value:
            if filter_field.startswith("data."):
                # JSON field filter
                json_key = filter_field[5:]
                where_parts.append(
                    f"json_extract(data_json, '$.{json_key}') LIKE ?"
                )
                params.append(f"%{filter_value}%")
            elif filter_field in ("title", "description"):
                where_parts.append(f"{filter_field} LIKE ?")
                params.append(f"%{filter_value}%")

        where_clause = " AND ".join(where_parts)

        # Сортировка (безопасная)
        order_clause = ""
        if sort_by:
            direction = "ASC" if sort_order.lower() == "asc" else "DESC"
            if sort_by in ("id", "title", "created_at", "updated_at"):
                order_clause = f"ORDER BY {sort_by} {direction}"
            elif sort_by.startswith("data."):
                json_key = sort_by[5:]
                order_clause = f"ORDER BY json_extract(data_json, '$.{json_key}') {direction}"
            else:
                order_clause = f"ORDER BY id {direction}"
        else:
            order_clause = "ORDER BY id DESC"

        # Пагинация (safety cap: не больше 5000 за раз без явного запроса)
        limit_clause = ""
        if limit > 0:
            limit_clause = f"LIMIT {limit} OFFSET {offset}"
        elif offset > 0:
            limit_clause = f"LIMIT -1 OFFSET {offset}"
        elif total > 5000:
            # Safety cap: предотвращаем загрузку десятков тысяч записей в RAM
            limit_clause = "LIMIT 5000"

        sql = f"SELECT * FROM entity_entries WHERE {where_clause} {order_clause} {limit_clause}"
        rows = conn.execute(sql, tuple(params)).fetchall()

        full = bool(fields and "*" in fields)
        items = [self._row_to_entry(r, full=full) for r in rows]

        return items, total

    def search_entries_fts(self, type_id: str, query: str, *,
                           limit: int = 0, offset: int = 0) -> Tuple[List[Dict], int]:
        """FTS5 полнотекстовый поиск.

        Returns:
            (results, total_matched)
        """
        conn = self._get_conn()

        # Экранируем спецсимволы FTS5
        safe_query = self._fts_escape(query)
        if not safe_query:
            return [], 0

        # FTS5 с привязкой к type_id через JOIN
        try:
            count_sql = """
                SELECT COUNT(*) FROM entity_fts f
                JOIN entity_entries e ON f.rowid = e.id
                WHERE e.type_id = ? AND entity_fts MATCH ?
            """
            total = conn.execute(count_sql, (type_id, safe_query)).fetchone()[0]

            limit_clause = ""
            if limit > 0:
                limit_clause = f"LIMIT {limit} OFFSET {offset}"
            elif offset > 0:
                limit_clause = f"LIMIT -1 OFFSET {offset}"

            sql = f"""
                SELECT e.*, rank
                FROM entity_fts f
                JOIN entity_entries e ON f.rowid = e.id
                WHERE e.type_id = ? AND entity_fts MATCH ?
                ORDER BY rank
                {limit_clause}
            """
            rows = conn.execute(sql, (type_id, safe_query)).fetchall()
            items = [self._row_to_entry(r, full=False) for r in rows]
            return items, total
        except sqlite3.OperationalError:
            # Fallback: если FTS запрос невалидный — используем LIKE
            return self._search_entries_like(conn, type_id, query, limit=limit, offset=offset)

    def _search_entries_like(self, conn, type_id: str, query: str, *,
                             limit: int = 0, offset: int = 0) -> Tuple[List[Dict], int]:
        """Fallback поиск через LIKE."""
        pattern = f"%{query}%"
        count_sql = """
            SELECT COUNT(*) FROM entity_entries
            WHERE type_id = ? AND (title LIKE ? OR description LIKE ? OR data_json LIKE ?)
        """
        total = conn.execute(count_sql, (type_id, pattern, pattern, pattern)).fetchone()[0]

        limit_clause = ""
        if limit > 0:
            limit_clause = f"LIMIT {limit} OFFSET {offset}"
        elif offset > 0:
            limit_clause = f"LIMIT -1 OFFSET {offset}"

        sql = f"""
            SELECT * FROM entity_entries
            WHERE type_id = ? AND (title LIKE ? OR description LIKE ? OR data_json LIKE ?)
            ORDER BY id DESC
            {limit_clause}
        """
        rows = conn.execute(sql, (type_id, pattern, pattern, pattern)).fetchall()
        items = [self._row_to_entry(r, full=False) for r in rows]
        return items, total

    @staticmethod
    def _fts_escape(query: str) -> str:
        """Экранировать запрос для FTS5.

        Стратегия: разбиваем на слова, каждое оборачиваем в кавычки,
        соединяем через OR для мягкого поиска.
        """
        # Удаляем опасные символы FTS5
        cleaned = query.replace('"', ' ').replace("'", ' ')
        words = cleaned.split()
        if not words:
            return ""
        # Каждое слово в кавычках, prefix match с *
        terms = []
        for w in words:
            w = w.strip()
            if w and len(w) >= 2:
                terms.append(f'"{w}"')
        if not terms:
            # Одиночная буква — используем как есть
            return f'"{cleaned.strip()}"' if cleaned.strip() else ""
        return " OR ".join(terms)

    @staticmethod
    def _row_to_entry(row: sqlite3.Row, full: bool = True) -> Dict[str, Any]:
        """Конвертировать строку entity_entries в dict."""
        d = dict(row)
        # rank может быть в dict от FTS запроса — удаляем
        d.pop("rank", None)
        try:
            d["data"] = json.loads(d.pop("data_json", "{}"))
        except (json.JSONDecodeError, TypeError):
            d["data"] = {}
        if not full:
            # Компактный вывод
            result = {"id": d["id"], "title": d.get("title", "")}
            status = d.get("status", "done")
            if status and status != "done":
                result["status"] = status
            if d.get("created_at"):
                result["created_at"] = d["created_at"]
            data = d.get("data", {})
            if isinstance(data, dict):
                # delete_request — просьба Koan удалить запись с файлами (ARCH-3437 С11)
                for k in ("category", "status", "quality", "review_type", "result", "priority",
                          "delete_request"):
                    if k in data:
                        result[k] = data[k]
            return result
        return d

    def batch_add_entries(self, type_id: str, entries: List[Dict]) -> int:
        """Batch-вставка записей (одна транзакция). Возвращает кол-во добавленных."""
        if not entries:
            return 0
        conn = self._get_conn()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        rows = []
        for e in entries:
            data_json = json.dumps(e.get("data") or {}, ensure_ascii=False)
            rows.append((
                type_id,
                e.get("title", ""),
                e.get("description", ""),
                data_json,
                e.get("status", "done"),
                e.get("parent_id"),
                now, now,
            ))
        conn.executemany("""
            INSERT INTO entity_entries(type_id, title, description, data_json,
                                       status, parent_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        conn.commit()
        return len(rows)

    def count_entries(self, type_id: str) -> int:
        """Количество записей типа."""
        conn = self._get_conn()
        return conn.execute(
            "SELECT COUNT(*) FROM entity_entries WHERE type_id=?", (type_id,)
        ).fetchone()[0]

    # ═══════════════════════════════════════════
    #  Lifecycle operations
    # ═══════════════════════════════════════════

    def transition(self, type_id: str, entry_id: int, new_status: str,
                   *, error: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Атомарная смена статуса с валидацией и optimistic locking.

        Raises ValueError если переход невалиден или запись изменена конкурентно.
        Возвращает обновлённую запись или None если не найдена.
        """
        conn = self._get_conn()
        entry = self.get_entry(type_id, entry_id)
        if not entry:
            return None

        old_status = entry.get("status", "done")
        allowed = LIFECYCLE_TRANSITIONS.get(old_status, ())
        if new_status not in allowed:
            raise ValueError(
                f"Invalid transition: {old_status} → {new_status} "
                f"(allowed: {allowed})")

        now = time.strftime("%Y-%m-%d %H:%M:%S")
        set_parts = ["status=?", "updated_at=?"]
        params: list = [new_status, now]

        if new_status == "executing":
            set_parts.append("started_at=?")
            params.append(now)
        elif new_status in ("done", "failed", "cancelled"):
            set_parts.append("completed_at=?")
            params.append(now)

        if error is not None:
            set_parts.append("error=?")
            params.append(error)
        elif new_status == "done":
            # Очищаем ошибку при успехе
            set_parts.append("error=?")
            params.append(None)

        # Optimistic locking: WHERE status = old_status
        params.extend([type_id, entry_id, old_status])
        cur = conn.execute(
            f"UPDATE entity_entries SET {', '.join(set_parts)} "
            f"WHERE type_id=? AND id=? AND status=?",
            tuple(params),
        )
        conn.commit()

        if cur.rowcount == 0:
            # Перечитываем — конкурентная модификация
            current = self.get_entry(type_id, entry_id)
            actual = current.get("status", "?") if current else "deleted"
            raise ConcurrentModificationError(entry_id, old_status, actual)

        return self.get_entry(type_id, entry_id)

    def list_by_status(self, type_id: str, status: str, *,
                       limit: int = 100,
                       sort_by: str = "id",
                       sort_order: str = "asc") -> List[Dict[str, Any]]:
        """Получить записи типа с указанным lifecycle статусом."""
        conn = self._get_conn()
        direction = "ASC" if sort_order.lower() == "asc" else "DESC"
        safe_sort = sort_by if sort_by in ("id", "created_at", "updated_at", "started_at") else "id"
        rows = conn.execute(
            f"SELECT * FROM entity_entries WHERE type_id=? AND status=? "
            f"ORDER BY {safe_sort} {direction} LIMIT ?",
            (type_id, status, limit),
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def count_by_status(self, type_id: str) -> Dict[str, int]:
        """Количество записей по статусам для типа."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT status, COUNT(*) FROM entity_entries WHERE type_id=? GROUP BY status",
            (type_id,),
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def get_children(self, parent_id: int,
                     type_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Получить дочерние записи по parent_id."""
        conn = self._get_conn()
        if type_id:
            rows = conn.execute(
                "SELECT * FROM entity_entries WHERE parent_id=? AND type_id=? ORDER BY id",
                (parent_id, type_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM entity_entries WHERE parent_id=? ORDER BY id",
                (parent_id,),
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def get_ancestor_chain(self, entry_id: int, max_depth: int = 20) -> List[Dict[str, Any]]:
        """Пройти вверх по цепочке parent_id. Возвращает [self, parent, grandparent, ...]."""
        chain = []
        conn = self._get_conn()
        current_id = entry_id
        seen = set()
        while current_id and current_id not in seen and len(chain) < max_depth:
            seen.add(current_id)
            row = conn.execute(
                "SELECT * FROM entity_entries WHERE id=?", (current_id,)
            ).fetchone()
            if not row:
                break
            entry = self._row_to_entry(row)
            chain.append(entry)
            current_id = entry.get("parent_id")
        return chain

    def recover_stuck(self, type_id: str, stuck_timeout_sec: int = 3600) -> List[int]:
        """Восстановить застрявшие записи (status='executing' дольше timeout).

        Возвращает список ID сброшенных записей.
        """
        conn = self._get_conn()
        import datetime
        cutoff = (datetime.datetime.now() -
                  datetime.timedelta(seconds=stuck_timeout_sec)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT id FROM entity_entries WHERE type_id=? AND status='executing' "
            "AND (started_at IS NULL OR started_at < ?)",
            (type_id, cutoff),
        ).fetchall()
        ids = [r[0] for r in rows]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE entity_entries SET status='failed', "
                f"error='Stuck recovery: execution exceeded {stuck_timeout_sec}s', "
                f"completed_at=?, updated_at=? "
                f"WHERE id IN ({placeholders})",
                (time.strftime("%Y-%m-%d %H:%M:%S"),
                 time.strftime("%Y-%m-%d %H:%M:%S"), *ids),
            )
            conn.commit()
        return ids

    # ═══════════════════════════════════════════
    #  Global Search (FTS + LIKE fallback)
    # ═══════════════════════════════════════════

    def search_entries_global(self, query: str, type_ids: Optional[List[str]] = None,
                              limit: int = 50) -> Tuple[List[Dict], int]:
        """FTS5 поиск по ВСЕМ типам сущностей (кросс-типовой).

        Returns:
            (items_with_type_id, total_matched)
        """
        conn = self._get_conn()
        safe_query = self._fts_escape(query)
        if not safe_query:
            return [], 0

        try:
            params: list = [safe_query]
            type_clause = ""
            if type_ids:
                type_ph = ",".join("?" for _ in type_ids)
                type_clause = f" AND e.type_id IN ({type_ph})"
                params.extend(type_ids)

            count_sql = f"""
                SELECT COUNT(*) FROM entity_fts f
                JOIN entity_entries e ON f.rowid = e.id
                WHERE entity_fts MATCH ?{type_clause}
            """
            total = conn.execute(count_sql, tuple(params)).fetchone()[0]

            params_q = list(params) + [limit]
            sql = f"""
                SELECT e.*, rank
                FROM entity_fts f
                JOIN entity_entries e ON f.rowid = e.id
                WHERE entity_fts MATCH ?{type_clause}
                ORDER BY rank
                LIMIT ?
            """
            rows = conn.execute(sql, tuple(params_q)).fetchall()

            items = []
            for row in rows:
                entry = self._row_to_entry(row, full=False)
                entry["type_id"] = dict(row)["type_id"]
                items.append(entry)
            return items, total
        except sqlite3.OperationalError:
            # Fallback: LIKE across all types
            return self._search_global_like(conn, query, type_ids, limit)

    def fts_search_global_scored(self, query: str, *,
                                  top_k: int = 20,
                                  type_filter: str = "") -> List[Dict[str, Any]]:
        """FTS5 cross-type search с raw BM25 ranks для hybrid search.

        В отличие от search_entries_global(), возвращает rank (BM25)
        вместо полных записей — оптимизировано для слияния с vector search.

        Returns:
            [{type_id, entry_id, title, rank}]
            rank — BM25 (negative, lower = more relevant)
        """
        conn = self._get_conn()
        safe_query = self._fts_escape(query)
        if not safe_query:
            return []

        try:
            params: list = [safe_query]
            type_clause = ""
            if type_filter:
                type_clause = " AND e.type_id = ?"
                params.append(type_filter)

            params.append(top_k)
            sql = f"""
                SELECT e.type_id, e.id as entry_id, e.title, rank
                FROM entity_fts f
                JOIN entity_entries e ON f.rowid = e.id
                WHERE entity_fts MATCH ?{type_clause}
                ORDER BY rank
                LIMIT ?
            """
            rows = conn.execute(sql, tuple(params)).fetchall()

            results = []
            for row in rows:
                d = dict(row)
                results.append({
                    "type_id": d["type_id"],
                    "entry_id": d["entry_id"],
                    "title": d["title"],
                    "rank": d["rank"],
                })
            return results
        except sqlite3.OperationalError:
            return []

    def _search_global_like(self, conn, query: str, type_ids: Optional[List[str]],
                            limit: int) -> Tuple[List[Dict], int]:
        """Fallback кросс-типовой поиск через LIKE."""
        pattern = f"%{query}%"
        params: list = [pattern, pattern, pattern]
        type_clause = ""
        if type_ids:
            type_ph = ",".join("?" for _ in type_ids)
            type_clause = f" AND type_id IN ({type_ph})"
            params.extend(type_ids)

        count_sql = f"""
            SELECT COUNT(*) FROM entity_entries
            WHERE (title LIKE ? OR description LIKE ? OR data_json LIKE ?){type_clause}
        """
        total = conn.execute(count_sql, tuple(params)).fetchone()[0]

        params_q = list(params) + [limit]
        sql = f"""
            SELECT * FROM entity_entries
            WHERE (title LIKE ? OR description LIKE ? OR data_json LIKE ?){type_clause}
            ORDER BY id DESC
            LIMIT ?
        """
        rows = conn.execute(sql, tuple(params_q)).fetchall()
        items = []
        for row in rows:
            entry = self._row_to_entry(row, full=False)
            entry["type_id"] = dict(row)["type_id"]
            items.append(entry)
        return items, total

    # ═══════════════════════════════════════════

    def migrate_from_json(self, entities_dir: str, vectors_dir: str = ""):
        """Мигрировать данные из JSON/numpy файлов в SQLite.

        Вызывается один раз при первом запуске с SQLite.
        Безопасен для повторного вызова (проверяет маркер).
        """
        conn = self._get_conn()

        # Проверяем маркер миграции
        marker = conn.execute(
            "SELECT value FROM db_meta WHERE key='json_migrated'"
        ).fetchone()
        if marker:
            return  # Уже мигрировано

        entities_path = Path(entities_dir)
        if not entities_path.exists():
            conn.execute(
                "INSERT INTO db_meta(key, value) VALUES ('json_migrated', ?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"),)
            )
            conn.commit()
            return

        log.action("sqlite", f"Миграция JSON → SQLite: {entities_dir}")

        # 1. Миграция реестра типов
        registry_file = entities_path / "_registry.json"
        if registry_file.exists():
            try:
                reg_data = json.loads(registry_file.read_text(encoding="utf-8"))
                types_dict = reg_data.get("types", {})
                for type_id, tdef in types_dict.items():
                    self.upsert_type(
                        type_id=type_id,
                        title=tdef.get("title", type_id),
                        description=tdef.get("description", ""),
                        icon=tdef.get("icon", "📦"),
                        builtin=tdef.get("builtin", False),
                        schema=tdef.get("schema"),
                        storage=tdef.get("storage", ""),
                        created_at=tdef.get("created_at", ""),
                        updated_at=tdef.get("updated_at", ""),
                    )
            except CoreStoreUnavailable:
                raise
            except Exception as e:
                log.warn("sqlite", f"Ошибка миграции реестра: {e}")

        # 2. Миграция записей из JSON файлов
        migrated_entries = 0
        for json_file in entities_path.glob("*.json"):
            if json_file.name.startswith("_"):
                continue
            type_id = json_file.stem
            try:
                file_data = json.loads(json_file.read_text(encoding="utf-8"))
                entries = file_data.get("entries", [])
                for entry in entries:
                    self._migrate_entry(type_id, entry)
                    migrated_entries += 1
            except CoreStoreUnavailable:
                raise
            except Exception as e:
                log.warn("sqlite", f"Ошибка миграции {json_file.name}: {e}")

        # 3. Миграция векторов из numpy
        migrated_vectors = 0
        if vectors_dir:
            vectors_path = Path(vectors_dir)
            meta_file = vectors_path / "meta.json"
            npy_file = vectors_path / "index.npy"
            if meta_file.exists() and npy_file.exists():
                try:
                    import numpy as np
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    vectors = np.load(str(npy_file))

                    if vectors.shape[0] > 0:
                        self._vec_dim = vectors.shape[1]
                        if self._vec_available:
                            self._ensure_vec_table(conn, self._vec_dim)

                    for i, m in enumerate(meta):
                        if i < vectors.shape[0]:
                            vec_list = vectors[i].tolist()
                            self.vec_add(
                                type_id=m.get("type", ""),
                                entry_id=m.get("entry_id", 0),
                                embedding=vec_list,
                                title=m.get("title", ""),
                                text_preview=m.get("text_preview", ""),
                            )
                            migrated_vectors += 1
                except ImportError:
                    log.warn("sqlite", "numpy недоступен — вектора не мигрированы")
                except CoreStoreUnavailable:
                    raise
                except Exception as e:
                    log.warn("sqlite", f"Ошибка миграции векторов: {e}")

        # Маркер миграции
        conn.execute(
            "INSERT INTO db_meta(key, value) VALUES ('json_migrated', ?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"),)
        )
        conn.commit()

        log.ok("sqlite", f"Миграция завершена: {migrated_entries} записей, {migrated_vectors} векторов")

    def _migrate_entry(self, type_id: str, entry: dict):
        """Мигрировать одну запись из JSON формата."""
        conn = self._get_conn()
        _old_id = entry.get("id")
        data_json = json.dumps(entry.get("data", {}), ensure_ascii=False)

        conn.execute("""
            INSERT INTO entity_entries(type_id, title, description, data_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            type_id,
            entry.get("title", ""),
            entry.get("description", ""),
            data_json,
            entry.get("created_at", ""),
            entry.get("updated_at", entry.get("created_at", "")),
        ))
