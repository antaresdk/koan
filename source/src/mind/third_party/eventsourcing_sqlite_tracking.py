# Vendored-From: https://github.com/pyeventsourcing/eventsourcing
# Commit: bf665955d9243e728aaaa5bb62ac63b9cfe5ec19
# Path: eventsourcing/sqlite.py#L93-L139; eventsourcing/sqlite.py#L514-L556
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025, John Bywater
# Modified-By-Koan: stdlib connection; commit on success; optional BEGIN IMMEDIATE;
# explicit SQL completion; no pool/exception wrappers; consumer/position columns.
"""Explicit SQLite transactions and a monotonic consumer cursor (VB-07)."""

import sqlite3


class SQLiteTransaction:
    """Own one transaction; yield the caller's connection without closing it.

    The caller must not already have an open transaction. Explicit completion
    also works on connections configured for SQLite autocommit.
    """

    def __init__(self, connection: sqlite3.Connection, *, immediate: bool = False):
        self.connection = connection
        self.immediate = immediate

    def __enter__(self) -> sqlite3.Connection:
        self.connection.execute("BEGIN IMMEDIATE" if self.immediate else "BEGIN")
        return self.connection

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is not None:
            self.connection.execute("ROLLBACK")
        else:
            try:
                self.connection.execute("COMMIT")
            except BaseException:
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                raise


ADVANCE_SQL = (
    "INSERT INTO tracking (consumer, position) VALUES (:consumer, :position) "
    "ON CONFLICT (consumer) DO UPDATE SET position = :position "
    "WHERE tracking.position < :position RETURNING position"
)


def advance(connection: sqlite3.Connection, consumer: str, position: int) -> bool:
    """Advance within the caller's transaction; equal/stale positions return False."""
    cursor = connection.execute(ADVANCE_SQL, {"consumer": consumer, "position": position})
    try:
        return cursor.fetchone() is not None
    finally:
        cursor.close()
