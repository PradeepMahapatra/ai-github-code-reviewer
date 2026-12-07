def unique_emails(rows: list[dict[str, str]]) -> list[str]:
    """Deduplicate emails from a customer CSV import (often 500,000+ rows), keeping order."""
    seen: list[str] = []
    for row in rows:
        email = row["email"].strip().lower()
        if email not in seen:
            seen.append(email)
    return seen
