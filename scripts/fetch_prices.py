"""Fetch today's return fares and add them to site/data/prices.json.

Runs daily from .github/workflows/update-prices.yml. Uses only the standard
library. Needs a SerpApi key in the SERPAPI_KEY environment variable.
Each run uses one search per route (origins x destinations in trip.json).
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
TRIP_FILE = SITE / "trip.json"
PRICES_FILE = SITE / "data" / "prices.json"
AEST = timezone(timedelta(hours=10))
MAX_OPTIONS = 6


def search(origin, dest, trip, key):
    params = {
        "engine": "google_flights",
        "departure_id": origin,
        "arrival_id": dest,
        "outbound_date": trip["depart"],
        "return_date": trip["return"],
        "type": "1",
        "adults": "1",
        "currency": trip["currency"],
        "gl": "au",
        "hl": "en",
        "sort_by": "2",
        "show_hidden": "true",
        "deep_search": "true",
        "api_key": key,
    }
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(params)
    # Never let the URL reach an error message: it contains the key.
    try:
        with urllib.request.urlopen(url, timeout=180) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("error", "")
        except Exception:
            detail = ""
        raise RuntimeError(f"HTTP {e.code} {detail}".strip()) from None
    except (OSError, ValueError) as e:
        raise RuntimeError(f"request failed ({type(e).__name__})") from None
    if data.get("error"):
        raise RuntimeError(data["error"])
    return data


def parse_options(data, depart):
    """Flatten the results into simple options, cheapest first."""
    options = []
    for item in data.get("best_flights", []) + data.get("other_flights", []):
        price, legs = item.get("price"), item.get("flights")
        if not isinstance(price, (int, float)) or not legs:
            continue
        airlines = list(dict.fromkeys(leg.get("airline", "?") for leg in legs))
        leaves = legs[0]["departure_airport"]["time"]
        arrives = legs[-1]["arrival_airport"]["time"]
        option = {
            "price": round(price),
            "airline": ", ".join(airlines),
            "leaves": leaves,
            "arrives": arrives,
            "minutes": item.get("total_duration"),
            "via": [stop.get("id", "?") for stop in item.get("layovers", [])],
            "sameDay": arrives[:10] == depart,
        }
        if option not in options:
            options.append(option)
    return sorted(options, key=lambda o: (o["price"], o["minutes"] or 0))


def update_route(route, data, trip, today):
    options = parse_options(data, trip["depart"])
    if not options:
        raise RuntimeError("no priced flights returned")
    same_day = [o for o in options if o["sameDay"]]

    history = [h for h in route.get("history", []) if h["d"] != today]
    history.append({
        "d": today,
        "any": options[0]["price"],
        "day": same_day[0]["price"] if same_day else None,
    })
    history.sort(key=lambda h: h["d"])

    # Google's own price history fills in the days before tracking started.
    insights = data.get("price_insights") or {}
    google = dict(route.get("google", []))
    for point in insights.get("price_history") or []:
        if len(point) == 2:
            day = datetime.fromtimestamp(point[0], AEST).date().isoformat()
            google[day] = round(point[1])

    # Keep the cheapest few, always including the cheapest direct flight and
    # some that arrive the same day.
    keep = [o for o in options if not o["via"]][:1]
    keep += [o for o in same_day if o not in keep][:3]
    keep += [o for o in options if o not in keep][: MAX_OPTIONS - len(keep)]
    typical = insights.get("typical_price_range") or []
    route.update({
        "checked": today,
        "error": None,
        "history": history,
        "google": sorted(google.items()),
        "options": [o for o in options if o in keep],
        "level": insights.get("price_level"),
        "typical": typical if len(typical) == 2 else None,
    })


def done_today(prices, trip, today):
    """True if every route already has a successful check for today."""
    routes = [prices["routes"].get(f"{o['code']}-{d['code']}", {})
              for d in trip["destinations"] for o in trip["origins"]]
    return all(r.get("checked") == today and not r.get("error") for r in routes)


def main():
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key:
        sys.exit("SERPAPI_KEY is not set. Add it under Settings > Secrets and "
                 "variables > Actions in the GitHub repository.")
    trip = json.loads(TRIP_FILE.read_text(encoding="utf-8"))
    now = datetime.now(AEST)
    today = now.date().isoformat()
    if today >= trip["depart"]:
        print("The trip has started, so there is nothing left to track.")
        return

    prices = {}
    if PRICES_FILE.exists():
        prices = json.loads(PRICES_FILE.read_text(encoding="utf-8"))
    tracked = {k: trip[k] for k in ("depart", "return", "currency")}
    if prices.get("trip") != tracked:  # new dates: old prices don't compare
        prices = {"trip": tracked, "routes": {}}

    if (os.environ.get("GITHUB_EVENT_NAME") == "schedule"
            and done_today(prices, trip, today)):
        print("Today's prices are already in, so this backup run has nothing to do.")
        return

    succeeded = 0
    for dest in trip["destinations"]:
        for origin in trip["origins"]:
            name = f"{origin['code']}-{dest['code']}"
            route = prices["routes"].setdefault(name, {})
            try:
                data = search(origin["code"], dest["code"], trip, key)
                update_route(route, data, trip, today)
                succeeded += 1
                latest = route["history"][-1]
                print(f"{name}: cheapest {latest['any']}, "
                      f"same-day {latest['day']}")
            except (RuntimeError, KeyError, TypeError) as e:
                message = str(e).replace(key, "***")
                route["error"] = message
                print(f"::warning::{name}: {message}")

    if not succeeded:
        sys.exit("Every search failed, so no prices were saved.")
    prices["updated"] = now.isoformat(timespec="minutes")
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRICES_FILE.write_text(json.dumps(prices, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
