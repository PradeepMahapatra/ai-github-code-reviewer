from sqlalchemy import text
from sqlalchemy.orm import Session


def order_count(session: Session, customer_id: int) -> int:
    result = session.execute(
        text("SELECT COUNT(*) FROM orders WHERE customer_id = :cid"), {"cid": customer_id}
    )
    return result.scalar_one()
