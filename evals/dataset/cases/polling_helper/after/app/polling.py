import time
from collections.abc import Callable


def wait_until(check: Callable[[], bool], attempts: int = 5, delay: float = 1.0) -> bool:
    attempt = 0
    while attempt < attempts:
        if check():
            return True
        time.sleep(delay)
    return False
