from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass
class Subscription:
    user_id: int
    expires_at: datetime  # timezone-aware, UTC


def is_expired(subscription: Subscription) -> bool:
    return subscription.expires_at < datetime.now()
