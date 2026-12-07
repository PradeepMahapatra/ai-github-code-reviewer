import sqlite3
from contextlib import closing

DB_PATH = "app.db"


def find_users_by_name(name: str) -> list[tuple[int, str]]:
    with closing(sqlite3.connect(DB_PATH)) as conn:
        return conn.execute(
            "SELECT id, name FROM users WHERE name = ? ORDER BY id", (name,)
        ).fetchall()
