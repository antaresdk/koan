# Vendored-From: https://github.com/peter-wangxu/persist-queue
# Commit: 8c81626476cabc5c511c31dd9e45a3fe25004bc7
# Path: persistqueue/sqlackqueue.py#L18-L25; persistqueue/sqlackqueue.py#L32-L61
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) G. B. Versiani.
# Copyright (c) Peter Wang.
# Modified-By-Koan: IntEnum preserves numeric values; outbox seq/JSON refs;
# exact ready selection and compare-and-set transitions; no serializer or queue.
"""Acknowledgement states and SQLite transition primitives (VB-08).

Lease ownership, expiration, attempt counts and idempotency belong to the caller,
which uses these primitives inside its transaction after checking those guards.
"""

import sqlite3
from enum import IntEnum


class AckStatus(IntEnum):
    inited = 0
    ready = 1
    unack = 2
    acked = 5
    ack_failed = 9


SELECT_READY_SQL = "SELECT * FROM outbox WHERE status = 1 ORDER BY seq ASC LIMIT 1"
TRANSITION_SQL = "UPDATE outbox SET status = ? WHERE seq = ? AND status = ?"
_TRANSITIONS = frozenset({
    (AckStatus.inited, AckStatus.ready),
    (AckStatus.ready, AckStatus.unack),
    (AckStatus.unack, AckStatus.ready),
    (AckStatus.unack, AckStatus.acked),
    (AckStatus.unack, AckStatus.ack_failed),
})


def transition(connection: sqlite3.Connection, seq: int,
               expected: AckStatus, target: AckStatus) -> bool:
    """Compare-and-set a valid edge; leave a stale delivery unchanged."""
    expected, target = AckStatus(expected), AckStatus(target)
    if (expected, target) not in _TRANSITIONS:
        raise ValueError("outbox_invalid_ack_transition")
    cursor = connection.execute(TRANSITION_SQL, (int(target), seq, int(expected)))
    try:
        return cursor.rowcount == 1
    finally:
        cursor.close()
