"""Fetch today's return fares and add them to site/data/prices.json.

Runs daily from .github/workflows/update-prices.yml. Uses only the standard
library. Needs a SerpApi key in the SERPAPI_KEY environment variable.
Each run uses one search per route (origins x destinations in trip.json).
Return flights and checked bag fares take extra searches, so those are looked up
less often and only with searches the daily price checks won't need.
"""

import json
import os
import re
import sys
import time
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

MAX_AIRLINES = 4        # airlines per route to find a return flight for
HEADLINE_DAYS = 3       # recheck the cheapest trip at least this often
OTHER_DAYS = 7          # recheck the other airlines' trips at least this often
SPARE_SEARCHES = 10     # left alone, for running the workflow by hand
EXTRAS_SECONDS = 12 * 60


def get_json(path, params):
    # Never let the URL reach an error message: it contains the key.
    url = f"https://serpapi.com/{path}?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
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


def search(origin, dest, trip, key, **extra):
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
        "api_key": key,
        **extra,
    }
    if "booking_token" not in extra:
        params |= {"sort_by": "2", "show_hidden": "true", "deep_search": "true"}
    return get_json("search.json", params)


def parse_options(data, date, token="departure_token"):
    """Flatten the results into simple options, cheapest first.

    Returns the options and a matching list of tokens for the next lookup.
    """
    options, tokens = [], []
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
            "sameDay": arrives[:10] == date,
        }
        if option not in options:
            options.append(option)
            tokens.append(item.get(token))
    pairs = sorted(zip(options, tokens),
                   key=lambda p: (p[0]["price"], p[0]["minutes"] or 0))
    return [p[0] for p in pairs], [p[1] for p in pairs]


def update_route(route, data, trip, today):
    options, tokens = parse_options(data, trip["depart"])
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
    return pick_trips(options, tokens)


def trip_key(option):
    return option["airline"], option["sameDay"]


def pick_trips(options, tokens):
    """Choose the outbound flights to find a return for: the cheapest that
    arrives the same day, the cheapest direct flight, then each other airline's
    cheapest. Flights landing the next day are added if one is cheapest overall
    or there would be nothing else to compare."""
    pairs = [p for p in zip(options, tokens) if p[1]]
    same_day = [p for p in pairs if p[0]["sameDay"]]
    direct = [p for p in same_day if not p[0]["via"]][:1]
    picks = {}
    for option, token in same_day[:1] + direct + same_day[1:]:
        if len(picks) < MAX_AIRLINES:
            picks.setdefault(trip_key(option), (option, token))
    for option, token in pairs:
        if not option["sameDay"] and (option is pairs[0][0] or len(picks) < 2):
            picks.setdefault(trip_key(option), (option, token))
    return list(picks.values())


def parse_bags(data):
    """Find the airline's cheapest fare, and its cheapest with a checked bag."""
    fares = []
    for item in data.get("booking_options") or []:
        fare = item.get("together") or {}
        if not fare.get("airline") or not isinstance(fare.get("price"), (int, float)):
            continue
        notes = [n for n in fare.get("baggage_prices") or []
                 if "checked bag" in n.lower()]
        fee = None
        for note in notes:
            amount = re.search(r"checked bag[^:]*:\D*(\d[\d,]*)", note, re.I)
            if re.search(r"(?<!no )\bfree\b", note, re.I):
                fee = 0
            elif amount and fee is None:
                fee = int(amount[1].replace(",", ""))
        fares.append({"name": fare.get("option_title"), "seller": fare.get("book_with"),
                      "price": round(fare["price"]), "fee": fee})
    if not fares:
        return None
    fares.sort(key=lambda f: f["price"])
    included = next((f for f in fares if f["fee"] == 0), None)
    return {"cheapest": fares[0], "included": included}


def days_since(date, today):
    return (datetime.fromisoformat(today) - datetime.fromisoformat(date)).days


def spare_searches(trip, key, today):
    """Searches left this month beyond what the daily price checks need, and
    the number of days they have to last."""
    account = get_json("account.json", {"api_key": key})
    left = account["total_searches_left"]
    renews = account.get("plan_renewal_date")
    days = max(0, -days_since(renews, today)) if renews else 31
    daily = len(trip["origins"]) * len(trip["destinations"])
    return left - days * daily - SPARE_SEARCHES, max(days, 1)


def update_trips(picked, trip, key, today):
    """Look up return flights and bag fares: the cheapest trips first, then new
    airlines, then the biggest fare changes, then the oldest."""
    jobs = []
    for origin, dest, route, picks in picked:
        old = {trip_key(t["out"]): t for t in route.get("trips", [])}
        current = {trip_key(option) for option, _ in picks}
        route["trips"] = [t for name, t in old.items() if name in current
                          or days_since(t["checked"], today) < OTHER_DAYS]
        for i, (option, token) in enumerate(picks):
            last = old.get(trip_key(option))
            if last and all(last["out"][k] == option[k]
                            for k in ("leaves", "arrives", "via")):
                # Same flight, so today's fare is known without a lookup.
                last.update(fare=option["price"], fareDate=today)
            age = days_since(last["checked"], today) if last else 999
            moved = abs(last["out"]["price"] - option["price"]) if last else 0
            changed = bool(last) and last["out"] != option
            if i == 0 and (changed or age >= HEADLINE_DAYS):
                rank = 0
            elif not last:
                rank = 1
            elif changed or age >= OTHER_DAYS:
                rank = 2
            else:
                continue
            jobs.append(((rank, -moved, -age, len(jobs)),
                         origin, dest, route, option, token))
    if not jobs:
        return
    spare, days = spare_searches(trip, key, today)
    # Each lookup is two searches. Rechecks are paced to last the month.
    rechecks = max(1, round(spare / days / 2))
    print(f"{len(jobs)} return trips to look up, {max(0, spare)} spare searches")
    started = time.monotonic()
    for order, origin, dest, route, option, token in sorted(jobs, key=lambda j: j[0]):
        if order[0] == 2:
            rechecks -= 1
        if spare < 2 or rechecks < 0 or time.monotonic() - started > EXTRAS_SECONDS:
            print("Leaving the rest for another day.")
            break
        name = f"{origin}-{dest} {option['airline']}"
        spare -= 2
        try:
            data = search(origin, dest, trip, key, departure_token=token)
            backs, tokens = parse_options(data, trip["return"], "booking_token")
            if not backs:
                raise RuntimeError("no return flights")
        except (RuntimeError, KeyError, TypeError) as e:
            print(f"::warning::{name} return: {str(e).replace(key, '***')}")
            continue
        bags = None
        try:
            if tokens[0]:
                bags = parse_bags(search(origin, dest, trip, key,
                                         booking_token=tokens[0]))
        except (RuntimeError, KeyError, TypeError) as e:
            print(f"::warning::{name} bags: {str(e).replace(key, '***')}")
        route["trips"] = [t for t in route["trips"]
                          if trip_key(t["out"]) != trip_key(option)]
        route["trips"].append({"checked": today, "fareDate": today,
                               "fare": backs[0]["price"], "out": option,
                               "back": backs[0], "bags": bags})
        print(f"{name}: {backs[0]['price']}, bags {bags}")


def save(prices, now):
    prices["updated"] = now.isoformat(timespec="minutes")
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRICES_FILE.write_text(json.dumps(prices, indent=1) + "\n", encoding="utf-8")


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

    picked = []
    for dest in trip["destinations"]:
        for origin in trip["origins"]:
            name = f"{origin['code']}-{dest['code']}"
            route = prices["routes"].setdefault(name, {})
            try:
                data = search(origin["code"], dest["code"], trip, key)
                picks = update_route(route, data, trip, today)
                picked.append((origin["code"], dest["code"], route, picks))
                latest = route["history"][-1]
                print(f"{name}: cheapest {latest['any']}, "
                      f"same-day {latest['day']}")
            except (RuntimeError, KeyError, TypeError) as e:
                message = str(e).replace(key, "***")
                route["error"] = message
                print(f"::warning::{name}: {message}")

    if not picked:
        sys.exit("Every search failed, so no prices were saved.")
    save(prices, now)
    try:  # today's prices are safe by now, whatever happens here
        update_trips(picked, trip, key, today)
    except (RuntimeError, KeyError, TypeError, ValueError) as e:
        print(f"::warning::Return flights: {str(e).replace(key, '***')}")
    save(prices, now)


if __name__ == "__main__":
    main()
