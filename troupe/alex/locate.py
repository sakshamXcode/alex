"""Where is the user? Settings first, then the system timezone, then ONE IP lookup. Stdlib only.

Order: city/lat/lon already in settings (kept as is) -> system timezone mapped to a coarse city (read-only, no network)
-> one IP geolocation call (ip-api.com, nothing else is sent). The answer is saved to settings with its source and date.
Never repeated on its own: only `troupe alex locate --refresh` looks again.
"""
import datetime
import json
import os
import subprocess
import urllib.request

from . import settings

IP_URL = "http://ip-api.com/json/?fields=status,city,regionName,country,countryCode,lat,lon,timezone"
TIMEOUT = 5
MAX_BYTES = 64 * 1024
# coarse timezone -> (city, lat, lon, country code); a zone not listed falls through to the one IP call
ZONES = {
    "Asia/Kolkata": ("New Delhi", 28.61, 77.21, "IN"), "Asia/Calcutta": ("New Delhi", 28.61, 77.21, "IN"),
    "America/New_York": ("New York", 40.71, -74.01, "US"), "America/Chicago": ("Chicago", 41.88, -87.63, "US"),
    "America/Denver": ("Denver", 39.74, -104.99, "US"), "America/Los_Angeles": ("Los Angeles", 34.05, -118.24, "US"),
    "Europe/London": ("London", 51.51, -0.13, "GB"), "Europe/Paris": ("Paris", 48.86, 2.35, "FR"),
    "Europe/Berlin": ("Berlin", 52.52, 13.40, "DE"), "Asia/Singapore": ("Singapore", 1.35, 103.82, "SG"),
    "Asia/Tokyo": ("Tokyo", 35.68, 139.69, "JP"), "Asia/Dubai": ("Dubai", 25.20, 55.27, "AE"),
    "Australia/Sydney": ("Sydney", -33.87, 151.21, "AU"),
}


def system_timezone():
    """IANA zone name from /etc/timezone or `timedatectl` (read-only), or ''."""
    try:
        with open("/etc/timezone", encoding="utf-8") as fh:
            name = fh.read().strip()
        if name:
            return name
    except OSError:
        pass
    real = os.path.realpath("/etc/localtime")          # macOS (and most Linux): .../zoneinfo/Area/City
    if "zoneinfo/" in real:
        return real.split("zoneinfo/", 1)[1]
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "Timezone", "--value"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=3)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def region_of(tz):
    """Coarse region from a zone name: 'Asia/Kolkata' -> 'Asia'."""
    return tz.split("/")[0] if "/" in tz else tz


def ip_lookup():
    """The one network call. Returns {city, lat, lon, country_code} or None."""
    with urllib.request.urlopen(IP_URL, timeout=TIMEOUT) as resp:
        data = json.loads(resp.read(MAX_BYTES).decode("utf-8", "replace"))
    if data.get("status") != "success" or data.get("lat") is None or data.get("lon") is None:
        return None
    return {"city": data.get("city") or data.get("regionName") or "", "lat": float(data["lat"]),
            "lon": float(data["lon"]), "country_code": data.get("countryCode") or ""}


def _has_place(cfg):
    return bool(cfg.get("city")) or (cfg.get("lat") not in (None, "") and cfg.get("lon") not in (None, ""))


def locate(refresh=False, tz_fn=system_timezone, ip_fn=ip_lookup):
    """-> {source, city, lat, lon, region, saved}. Settings win unless `refresh`; saving only happens for a new find."""
    cfg = settings.load()
    if _has_place(cfg) and not refresh:
        return {"source": "settings", "city": cfg.get("city"), "lat": cfg.get("lat"), "lon": cfg.get("lon"),
                "region": region_of(tz_fn() or ""), "saved": False}
    tz = tz_fn() or ""
    found, source = None, ""
    if tz in ZONES:
        city, lat, lon, cc = ZONES[tz]
        found, source = {"city": city, "lat": lat, "lon": lon, "country_code": cc}, "timezone"
    else:
        try:
            found, source = ip_fn(), "ip"
        except Exception:   # offline or blocked: say so, keep whatever is set
            found = None
    if not found:
        return {"source": "none", "city": cfg.get("city"), "lat": cfg.get("lat"), "lon": cfg.get("lon"),
                "region": region_of(tz), "saved": False}
    cfg.update(city=found["city"], lat=found["lat"], lon=found["lon"], weather_country_code=found.get("country_code") or "",
               location_source=source, location_date=datetime.date.today().isoformat())
    settings.save(cfg)
    return {"source": source, "city": found["city"], "lat": found["lat"], "lon": found["lon"],
            "region": region_of(tz), "saved": True}


def run(argv):
    """`troupe alex locate [--refresh]`; returns an exit code."""
    args = list(argv or [])
    if any(a not in ("--refresh",) for a in args):
        print("usage: troupe alex locate [--refresh]")
        return 2
    res = locate(refresh="--refresh" in args)
    if res["source"] == "none":
        print("Could not work out a location (no city set, timezone not mapped, IP lookup failed). "
              "Set it by hand: troupe alex set city <name>")
        return 1
    print(f"location: {res['city'] or '-'} ({res['lat']}, {res['lon']}) from {res['source']}"
          + (" - saved to settings" if res["saved"] else " - already in settings; use --refresh to look again"))
    return 0
