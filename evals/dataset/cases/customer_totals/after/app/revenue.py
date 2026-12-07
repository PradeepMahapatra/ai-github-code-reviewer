from sqlalchemy.orm import Session

from app.models import Customer, Order


def customer_totals(session: Session) -> dict[int, int]:
    totals = {}
    for customer in session.query(Customer).all():
        orders = session.query(Order).filter(Order.customer_id == customer.id).all()
        totals[customer.id] = sum(order.total_cents for order in orders)
    return totals
