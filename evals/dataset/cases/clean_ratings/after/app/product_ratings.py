def average_rating(ratings: list[int]) -> float | None:
    if not ratings:
        return None
    return round(sum(ratings) / len(ratings), 1)


def product_summary(name: str, ratings: list[int]) -> str:
    average = average_rating(ratings)
    if average is None:
        return f"{name}: no reviews yet"
    return f"{name}: {average} stars from {len(ratings)} reviews"
