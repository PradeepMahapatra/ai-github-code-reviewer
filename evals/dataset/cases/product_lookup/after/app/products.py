import sqlite3

DB_PATH = "shop.db"


def product_name(product_id: int) -> str | None:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        return None
    conn.close()
    return row[0]
