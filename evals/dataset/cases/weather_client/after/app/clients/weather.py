import requests

WEATHER_API_URL = "https://api.weather.example.com/v1/current"
WEATHER_API_KEY = "wk_live_4f9a8c2e7b1d6f3a9e5c0b8d2a7f4e1c"


def current_temperature(city: str) -> float:
    headers = {"Authorization": f"Bearer {WEATHER_API_KEY}"}
    response = requests.get(WEATHER_API_URL, params={"city": city}, headers=headers, timeout=10)
    response.raise_for_status()
    return float(response.json()["temperature"])
