from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass
class Subscription:
    user_id: int
    expires_at: datetime  # timezone-aware, UTC
