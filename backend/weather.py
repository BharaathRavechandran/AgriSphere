"""Weather client.

Uses Open-Meteo (free, no API key). To switch to another provider such as
weatherapi.com, only `fetch()` needs to change: it must return the same dict
shape that `get_weather()` returns.
"""
import time
import requests

API = "https://api.open-meteo.com/v1/forecast"
CACHE_SECONDS = 30 * 60
_cache = {}

# WMO weather code -> (translation key, emoji)
def describe(code):
    if code == 0:
        return "w.clear", "☀️"
    if code in (1, 2):
        return "w.partly", "⛅"
    if code == 3:
        return "w.cloudy", "☁️"
    if code in (45, 48):
        return "w.fog", "🌫️"
    if code in (51, 53, 55, 56, 57):
        return "w.drizzle", "🌦️"
    if code in (61, 63, 66, 80, 81):
        return "w.rain", "🌧️"
    if code in (65, 67, 82):
        return "w.heavyrain", "🌧️"
    if code in (95, 96, 99):
        return "w.storm", "⛈️"
    return "w.cloudy", "☁️"


def fetch(lat, lon):
    r = requests.get(API, params={
        "latitude": lat, "longitude": lon, "timezone": "auto",
        "forecast_days": 7,
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m",
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_sum,precipitation_probability_max,"
                  "wind_speed_10m_max"),
    }, timeout=8)
    r.raise_for_status()
    j = r.json()
    cur, d = j["current"], j["daily"]
    daily = []
    for i, day in enumerate(d["time"]):
        daily.append({
            "date": day,
            "code": d["weather_code"][i],
            "tmax": round(d["temperature_2m_max"][i]),
            "tmin": round(d["temperature_2m_min"][i]),
            "rain_mm": round(d["precipitation_sum"][i] or 0, 1),
            "rain_prob": int(d["precipitation_probability_max"][i] or 0),
            "wind": round(d["wind_speed_10m_max"][i] or 0),
        })
    return {
        "current": {
            "temp": round(cur["temperature_2m"]),
            "humidity": int(cur["relative_humidity_2m"]),
            "wind": round(cur["wind_speed_10m"]),
        },
        "daily": daily,
    }


def get_weather(lat, lon):
    """Cached forecast or None if the provider is unreachable."""
    if lat is None or lon is None:
        return None
    key = (round(lat, 2), round(lon, 2))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        data = fetch(lat, lon)
    except Exception:
        # serve stale data if we have it, otherwise nothing
        return hit[1] if hit else None
    _cache[key] = (time.time(), data)
    return data
