from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Customer, Order


def customer_totals(session: Session) -> dict[int, int]:
    rows = (
        session.query(Customer.id, func.coalesce(func.sum(Order.total_cents), 0))
        .outerjoin(Order, Order.customer_id == Customer.id)
        .group_by(Customer.id)
        .all()
    )
    return {customer_id: int(total) for customer_id, total in rows}
