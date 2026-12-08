#!/usr/bin/env python3
"""Slovnaft / Bratislava air-quality monitor.

Checks public air-quality measurements and pushes ntfy.sh alerts when
configured pollution thresholds are exceeded.

Data source: vzduch.info public API (Firebase cloud function). It aggregates
official SHMU station data and community sensors for the Bratislava area.
Endpoint returns clean JSON per station:
    {"ok": true, "station": {...}, "pollutants": {"pm25": {"latest": {"ts_ms":..., "value":...}}, ...}}
"""

import os
import sys
import requests
from datetime import datetime, timezone

NTFY_TOPIC = os.getenv("NTFY_TOPIC", "vzduch-bratislava-slovnaft-alert")
NTFY_URL = f"https://ntfy.sh/{NTFY_TOPIC}"
API_AIR = "https://europe-west1-lokalne-4c436.cloudfunctions.net/air"
HTTP_HEADERS = {"User-Agent": "BratislavaAirQualityNotifier/2.0"}
REQUEST_TIMEOUT = 20

# vzduch.info station key -> human-readable label
STATIONS = {
    "biskupice": "Podunajské Biskupice",
    "rovinka": "Rovinka",
    "trnavske": "Trnavské mýto",
    "kamenne": "Kamenné námestie",
    "mamateyova": "Mamateyova",
}

# pollutant -> (display label, unit, alert limit)
LIMITS = {
    "pm25": ("PM2.5", "µg/m³", 30.0),
    "pm10": ("PM10", "µg/m³", 45.0),
    "so2": ("SO2", "µg/m³", 100.0),
}

# ignore readings older than this (seconds); guards against stale stations
MAX_DATA_AGE_S = 6 * 3600


def fetch_station(station_key: str) -> dict:
    """Fetch the payload for one station. Raises on transport/format errors."""
    resp = requests.get(
        API_AIR,
        params={"station": station_key},
        headers=HTTP_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError(f"API returned ok=false for '{station_key}': {str(data)[:200]}")
    return data


def latest_value(pollutant_payload, now_ms: int):
    """Return the latest numeric value, or None if absent/stale."""
    if not isinstance(pollutant_payload, dict):
        return None
    latest = pollutant_payload.get("latest") or {}
    value = latest.get("value")
    if value is None:
        return None
    ts_ms = latest.get("ts_ms")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if ts_ms is not None:
        try:
            if (now_ms - float(ts_ms)) / 1000.0 > MAX_DATA_AGE_S:
                return None
        except (TypeError, ValueError):
            pass
    return value


def send_notification(station_label: str, issues: list) -> None:
    title = f"Zatvoriť okná! Zhoršený vzduch: {station_label}"
    message = (
        "Pozor na vetranie. Boli namerané zvýšené hodnoty:\n"
        + "\n".join(issues)
        + "\nZdroj: vzduch.info (SHMÚ + komunitné senzory)"
    )
    resp = requests.post(
        NTFY_URL,
        data=message.encode("utf-8"),
        headers={
            "Title": title.encode("utf-8"),
            "Priority": "high",
            "Tags": "no_entry_sign,factory,wind_blowing_face",
        },
        timeout=15,
    )
    resp.raise_for_status()
    print(f"Upozornenie odoslané pre: {station_label}")


def main() -> int:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    fetched = 0
    alerts_sent = 0
    errors = []

    for station_key, station_label in STATIONS.items():
        try:
            data = fetch_station(station_key)
        except Exception as exc:  # noqa: BLE001 - report and continue with others
            errors.append(f"{station_label}: {exc}")
            print(f"CHYBA pri stanici {station_label}: {exc}", file=sys.stderr)
            continue

        fetched += 1
        pollutants = data.get("pollutants") or {}
        exceeded = []

        for key, (label, unit, limit) in LIMITS.items():
            value = latest_value(pollutants.get(key), now_ms)
            if value is not None and value >= limit:
                exceeded.append(f"{label}: {value:g} {unit} (limit {limit:g})")

        if exceeded:
            try:
                send_notification(station_label, exceeded)
                alerts_sent += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{station_label} ntfy: {exc}")
                print(f"CHYBA pri odosielaní ntfy pre {station_label}: {exc}", file=sys.stderr)
        else:
            values = {
                label: latest_value(pollutants.get(key), now_ms)
                for key, (label, _, _) in LIMITS.items()
            }
            print(f"Stanica {station_label}: v norme {values}")

    print(f"\nSúhrn: stanice OK={fetched}/{len(STATIONS)}, odoslané upozornenia={alerts_sent}")

    # Fail loudly so GitHub Actions shows a red run instead of a silent green one.
    if fetched == 0:
        print("KRITICKÁ CHYBA: nepodarilo sa načítať žiadnu stanicu.", file=sys.stderr)
        return 1
    if errors:
        print(f"Čiastočné chyby ({len(errors)}): " + "; ".join(errors), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
