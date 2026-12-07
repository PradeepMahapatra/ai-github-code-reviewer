from datetime import UTC, datetime, timedelta
import secrets

RESET_TTL = timedelta(minutes=30)


def new_reset_code() -> str:
    return secrets.token_urlsafe(16)


def reset_expiry() -> datetime:
    return datetime.now(UTC) + RESET_TTL
