from app.geo import geocode

_RESULTS: dict[str, dict] = {}


def lookup_address(query: str) -> dict:
    """Geocode a free-text address typed by a user, caching results."""
    if query not in _RESULTS:
        _RESULTS[query] = geocode(query)
    return _RESULTS[query]
