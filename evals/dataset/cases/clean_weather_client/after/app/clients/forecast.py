import os

import requests

WEATHER_API_URL = "https://api.weather.example.com/v1/current"


def current_temperature(city: str) -> float:
    api_key = os.environ["WEATHER_API_KEY"]
    headers = {"Authorization": f"Bearer {api_key}"}
    response = requests.get(WEATHER_API_URL, params={"city": city}, headers=headers, timeout=10)
    response.raise_for_status()
    return float(response.json()["temperature"])
