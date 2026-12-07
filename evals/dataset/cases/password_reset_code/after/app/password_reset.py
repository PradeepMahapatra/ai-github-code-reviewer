from datetime import UTC, datetime, timedelta
import random
import string

RESET_TTL = timedelta(minutes=30)


def new_reset_code() -> str:
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(12))


def reset_expiry() -> datetime:
    return datetime.now(UTC) + RESET_TTL
