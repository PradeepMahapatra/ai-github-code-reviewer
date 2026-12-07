from sqlalchemy import text
from sqlalchemy.orm import Session


def order_count(session: Session, customer_id: int) -> int:
    result = session.execute(
        text("SELECT COUNT(*) FROM orders WHERE customer_id = :cid"), {"cid": customer_id}
    )
    return result.scalar_one()


def orders_sorted(session: Session, customer_id: int, sort_column: str) -> list:
    statement = text(
        "SELECT id, total FROM orders WHERE customer_id = :cid ORDER BY " + sort_column
    )
    return session.execute(statement, {"cid": customer_id}).fetchall()
