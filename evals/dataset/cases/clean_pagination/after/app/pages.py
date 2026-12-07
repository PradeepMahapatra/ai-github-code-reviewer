from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    items: list
    number: int
    total_pages: int


def paginate(items: list, number: int, size: int) -> Page:
    if number < 1 or size < 1:
        raise ValueError("number and size must be at least 1")
    start = (number - 1) * size
    total_pages = (len(items) + size - 1) // size
    return Page(items=items[start : start + size], number=number, total_pages=total_pages)
