# SPDX-License-Identifier: GPL-3.0-or-later
"""Track successful import operations across Blender sessions."""

from contextlib import closing
import sqlite3

FIRST_PROMPT = 5
REPEAT_INTERVAL = 50


def is_support_milestone(count):
    return count == FIRST_PROMPT or (count > 0 and count % REPEAT_INTERVAL == 0)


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
            RETURNING import_count
            """,
        ).fetchone()
    return result[0]
