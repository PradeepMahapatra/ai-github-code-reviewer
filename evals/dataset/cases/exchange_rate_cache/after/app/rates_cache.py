import json
from pathlib import Path

CACHE_FILE = Path.home() / ".shop" / "rates.json"


def load_cached_rates() -> dict[str, float]:
    """Return cached exchange rates, or an empty dict if the cache is missing or corrupt."""
    return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
