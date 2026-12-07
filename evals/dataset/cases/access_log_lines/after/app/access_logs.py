from pathlib import Path


def count_requests(access_log: Path) -> int:
    """Count requests in an nginx access log; the files reach several gigabytes."""
    with open(access_log, encoding="utf-8") as handle:
        return len(handle.read().splitlines())
