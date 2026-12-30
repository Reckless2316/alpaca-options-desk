"""Local, data-only attention screen. No broker, remote calls or plugin code."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

SYMBOL = re.compile(r"[A-Z]{1,5}(?:[.-][A-Z])?")
MAX_BYTES = 16_384
METRICS = {"assetfeed": "mentions", "local": "unique_authors", "demo": "unique_authors"}


def today_utc():
    return datetime.now(timezone.utc).date()


def dates(today: date):
    return [(today - timedelta(days=i)).isoformat() for i in range(6, 0, -1)]


def number(x, limit):
    return type(x) in (float, int) and 0 <= x <= limit


def score(doc, symbol, today):
    """Require a complete, consecutive window. Never fill gaps with zeros."""
    if not isinstance(doc, dict) or set(doc) != {"symbol", "source", "metric", "days"}:
        raise ValueError("invalid snapshot")
    source = doc["source"]
    if (not SYMBOL.fullmatch(symbol) or doc["symbol"] != symbol or
            source not in METRICS or doc["metric"] != METRICS[source]):
        raise ValueError("wrong symbol or metric")
    window = dates(today)
    rows = doc["days"]
    if not isinstance(rows, list) or len(rows) != len(window):
        raise ValueError("incomplete window")
    counts = []
    for day, row in zip(window, rows):
        if (not isinstance(row, dict) or set(row) != {"date", "count", "mood"}
                or row["date"] != day or type(row["count"]) is not int
                or not 0 <= row["count"] <= 10**9
                or (row["mood"] is not None and not number(row["mood"], 100))):
            raise ValueError("stale or invalid day")
        counts.append(row["count"])
    base, count = median(counts[:-1]), counts[-1]
    return dict(symbol=symbol, source=source, metric=doc["metric"], as_of=window[-1],
                count=count, baseline=base, mood=rows[-1]["mood"],
                ratio=round(count / base, 3) if base else None,
                spike=count >= 20 and count >= 2 * base if base else None)


def read_snapshot(path: Path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("no regular snapshot")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("large snapshot")
    return json.loads(data)


def run(symbol):
    from .gates import STATE_DIR

    if not SYMBOL.fullmatch(symbol):
        raise ValueError("unsupported ticker")
    return score(read_snapshot(STATE_DIR / "attention" / f"{symbol}.json"), symbol, today_utc())


# Only these reviewed, local handlers can be invoked through the web API.
SCREENS = {"crowd-attention": run}
