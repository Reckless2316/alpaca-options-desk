"""Single-purpose HTTPS reader. Run via scripts/attention.py, never from the desk."""
import http.client
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode


def chart(symbol, kind, key):
    query = urlencode({"class": "stock", "identifier": symbol, "days": 7, "kind": kind})
    conn = http.client.HTTPSConnection("api.assetfeed.com", timeout=4)
    try:
        conn.request("GET", "/api/v2/get_chart_data?" + query,
                     headers={"Accept": "application/json", "X-Api-Token": key})
        reply = conn.getresponse()
        if reply.status != 200:  # No redirects or retries.
            raise ValueError
        raw = reply.read(65537)
        if len(raw) > 65536:
            raise ValueError
        payload = json.loads(raw)
    finally:
        conn.close()
    data = payload["data"]
    asset = data["asset"]
    if (payload["success"] is not True or data["kind"] != kind
            or asset["class"] != "stock" or asset["identifier"].upper() != symbol
            or not isinstance(data["series"], list) or len(data["series"]) > 8):
        raise ValueError
    values = {}
    for point in data["series"]:
        day, value = point["date"], point["value"]
        if day in values or datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day:
            raise ValueError
        if value is not None:
            maximum = 100 if kind == "index" else 10**9
            if type(value) not in (float, int) or not 0 <= value <= maximum:
                raise ValueError
            if kind == "mentions":
                if int(value) != value:
                    raise ValueError
                value = int(value)
        values[day] = value
    return values


def snapshot(symbol, key, today):
    if not re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", symbol) or not key:
        raise ValueError
    counts = chart(symbol, "mentions", key)
    days = [(today - timedelta(days=i)).isoformat() for i in range(6, 0, -1)]
    if any(counts.get(day) is None for day in days):
        raise ValueError
    mood = chart(symbol, "index", key)
    return dict(symbol=symbol, source="assetfeed", metric="mentions",
                days=[dict(date=d, count=counts[d], mood=mood.get(d)) for d in days])


if __name__ == "__main__":
    try:
        key = sys.stdin.read(4097)
        if len(key) > 4096 or not key.isascii() or not key.isprintable():
            raise ValueError
        print(json.dumps(snapshot(sys.argv[1], key, datetime.now(timezone.utc).date())))
    except Exception:
        sys.exit(1)  # Never print headers, URLs, provider errors or raw responses.
