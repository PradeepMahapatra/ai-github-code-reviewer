import threading


class Counter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def increment(self, key: str, amount: int = 1) -> None:
        self._lock.acquire()
        if amount < 1:
            raise ValueError("amount must be at least 1")
        self._counts[key] = self._counts.get(key, 0) + amount
        self._lock.release()
