from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ChargeResult:
    succeeded: bool
    error: str | None = None


class PaymentGateway(Protocol):
    def charge(self, customer_id: int, amount_cents: int) -> ChargeResult: ...


def checkout(order, gateway: PaymentGateway) -> None:
    result = gateway.charge(order.customer_id, order.total_cents)
    order.status = "paid"
    order.save()
