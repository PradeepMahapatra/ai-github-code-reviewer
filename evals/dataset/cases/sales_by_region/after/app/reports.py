import psycopg


def sales_for_region(conn: psycopg.Connection, region: str) -> list[tuple]:
    sql = "SELECT day, total FROM sales WHERE region = '%s' ORDER BY day" % region
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall()
