import requests

INVENTORY_URL = "https://inventory.internal.example.com/api/items"


def fetch_items(token: str) -> list[dict]:
    headers = {"Authorization": f"Bearer {token}"}
    response = requests.get(INVENTORY_URL, headers=headers, timeout=10, verify=False)
    response.raise_for_status()
    return response.json()["items"]
