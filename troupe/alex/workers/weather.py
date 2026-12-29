"""Weather worker: Open-Meteo forecast (free, no key). No AI, no IP lookup. Stdlib only."""
import json
import time
import urllib.parse
import urllib.request

FORECAST = "https://api.open-meteo.com/v1/forecast"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT = 10
MAX_BYTES = 1024 * 1024
CACHE_SECONDS = 600   # a second open_up within 10 minutes reuses the answer; settings["_force"] (explicit refresh) skips it
_cache = {}
CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle",
         53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 71: "light snow",
         73: "snow", 75: "heavy snow", 80: "rain showers", 81: "rain showers", 82: "heavy showers",
         95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}


# Older or common English names the geocoder does not know -> the name it does.
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "madras": "Chennai", "calcutta": "Kolkata",
                "peking": "Beijing", "saigon": "Ho Chi Minh City"}


def _get_json(url):
    with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
        return json.loads(resp.read(MAX_BYTES).decode("utf-8", "replace"))


def geocode(city, country_code=""):
    """(lat, lon, label) for a city name via Open-Meteo geocoding, or None."""
    lookup = CITY_ALIASES.get(city.strip().casefold(), city)
    query = {"name": lookup, "count": 10, "format": "json"}
    if country_code and "," not in city:
        query["countryCode"] = country_code
    data = _get_json(GEOCODE + "?" + urllib.parse.urlencode(query))
    hits = data.get("results") or []
    if not hits:
        return None
    top = max(hits, key=lambda row: (row.get("population") or 0))
    label = ", ".join(p for p in (top.get("name"), top.get("country")) if p)
    return float(top["latitude"]), float(top["longitude"]), label


def parse(data, place=""):
    """Forecast JSON -> widget data: now + the next 6 hours."""
    cur = data.get("current") or {}
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    start = times.index(cur["time"]) if cur.get("time") in times else 0
    nxt = []
    for i in range(start + 1, min(start + 7, len(times))):
        code = (hourly.get("weather_code") or [None] * len(times))[i]
        nxt.append({"time": times[i],
                    "temp": (hourly.get("temperature_2m") or [None] * len(times))[i],
                    "rain_pct": (hourly.get("precipitation_probability") or [None] * len(times))[i],
                    "text": CODES.get(code, "")})
    code = cur.get("weather_code")
    rain_soon = any((h["rain_pct"] or 0) >= 60 for h in nxt)
    return {"place": place, "now": {"temp": cur.get("temperature_2m"), "feels": cur.get("apparent_temperature"),
                                    "wind": cur.get("wind_speed_10m"), "rain_mm": cur.get("precipitation"),
                                    "code": code, "text": CODES.get(code, "")},
            "next": nxt, "rain_alert": rain_soon, "units": data.get("current_units") or {}}


def clear_cache():
    _cache.clear()


def run_once(settings):
    if not settings.get("weather_enabled"):
        return {"off": "Weather is off (weather_enabled is false)"}
    key = (settings.get("lat"), settings.get("lon"), settings.get("city"), settings.get("weather_country_code"))
    hit = _cache.get(key)
    if hit and not settings.get("_force") and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    data = _fetch(settings)
    if isinstance(data, dict) and "now" in data:   # only a real forecast is reused; errors retry next time
        _cache[key] = (time.monotonic(), data)
    return data


def _fetch(settings):
    lat, lon, place = settings.get("lat"), settings.get("lon"), settings.get("city") or ""
    if lat in (None, "") or lon in (None, ""):
        if not place:
            return {"off": "Set a city or lat/lon for weather (no IP lookup is ever done)"}
        found = geocode(place, settings.get("weather_country_code") or "")
        if not found:
            return {"ok": False, "error": f"city not found: {place}"}
        lat, lon, place = found
    query = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation",
        "hourly": "temperature_2m,precipitation_probability,weather_code"})
    return parse(_get_json(FORECAST + "?" + query), place)
