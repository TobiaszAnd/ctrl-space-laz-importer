# SPDX-License-Identifier: GPL-3.0-or-later
"""Persist the one-time support invitation across Blender sessions."""

from contextlib import closing
import sqlite3

SUPPORT_THRESHOLD = 5


def record_successful_import(database):
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=0.25)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS support_state (id INTEGER PRIMARY KEY, import_count INTEGER NOT NULL)"
        )
        result = connection.execute(
            """
            INSERT INTO support_state (id, import_count) VALUES (1, 1)
            ON CONFLICT(id) DO UPDATE SET import_count = import_count + 1
            WHERE import_count < ?
            RETURNING import_count
            """,
            (SUPPORT_THRESHOLD,),
        ).fetchone()
    return result is not None and result[0] == SUPPORT_THRESHOLD
