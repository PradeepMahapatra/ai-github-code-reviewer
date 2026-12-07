def add_item(item: str, quantity: int, cart: dict[str, int] = {}) -> dict[str, int]:
    cart[item] = cart.get(item, 0) + quantity
    return cart
