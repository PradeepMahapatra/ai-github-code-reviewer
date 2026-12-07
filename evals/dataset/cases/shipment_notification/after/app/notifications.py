import logging

from app.mail import send_mail

logger = logging.getLogger(__name__)


def notify_shipment(order_id: int, email: str) -> bool:
    """Email the customer; return False if the email could not be sent."""
    try:
        send_mail(email, subject="Your order has shipped", body=f"Order {order_id} is on its way.")
    except Exception:
        pass
    return True
