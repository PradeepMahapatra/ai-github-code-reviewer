def average_rating(ratings: list[int]) -> float:
    return round(sum(ratings) / len(ratings), 1)


def product_summary(name: str, ratings: list[int]) -> str:
    return f"{name}: {average_rating(ratings)} stars from {len(ratings)} reviews"
