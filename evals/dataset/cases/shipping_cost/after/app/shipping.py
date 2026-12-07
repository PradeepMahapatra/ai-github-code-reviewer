def shipping_cost(weight_kg: float, distance_km: float) -> float:
    base = 4.99
    if weight_kg > 20:
        base += 10.0
    per_km = 0.05 if distance_km < 500 else 0.03
    return round(base + per_km * weight_kg, 2)
