"""Crowd attention scanner: which tickers are being mentioned far more than usual.

Read-only. It never builds, previews or submits an order, and it registers no
risk rule, so it cannot affect trading.

Data: daily mention counts and sentiment from the AssetFeed API
(https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=alpaca-options-desk).
Set ASSETFEED_API_KEY, then either call the registered ``crowd-attention``
scanner or run this file:

    python plugins/crowd-attention/__init__.py AAPL NVDA SPY

Stock mentions fall sharply on weekends, so only weekdays are compared: the
latest weekday in the reply against the median of the earlier ones. A null
value means no reading for that day. It is skipped, never counted as zero.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from statistics import median
from urllib.parse import urlencode

API = "https://api.assetfeed.com/api/v2/get_chart_data"
DAYS = 7
MIN_EARLIER_DAYS = 3

SCHEMA = {
    "symbols": {
        "type": "list", "default": ["AAPL", "NVDA", "TSLA", "AMD", "SPY", "QQQ"],
        "label": "Tickers to screen",
        "help": "Used when the scanner is called without tickers.",
    },
    "etf_symbols": {
        "type": "list", "default": ["SPY", "QQQ", "IWM", "DIA"],
        "label": "Tickers that are ETFs",
        "help": "These are requested as ETFs, all others as stocks.",
    },
    "min_ratio": {
        "type": "float", "default": 2.0, "min": 1.1, "max": 100.0, "unit": "x",
        "label": "Flag at this multiple of usual",
    },
    "min_mentions": {
        "type": "int", "default": 30, "min": 0, "unit": "mentions",
        "label": "Smallest count that can be flagged",
    },
}

_ctx = None


def _days() -> int:
    """DAYS unless ASSETFEED_DAYS asks for a longer window."""
    try:
        return max(DAYS, int(os.getenv("ASSETFEED_DAYS") or DAYS))
    except ValueError:
        return DAYS


class ScanError(RuntimeError):
    """The screen cannot run at all: no key, or the API refused it."""


def _cfg() -> dict:
    if _ctx is None:
        return {k: v["default"] for k, v in SCHEMA.items()}
    return _ctx.config()


def _weekday_series(kind: str, asset_class: str, symbol: str, key: str, opener) -> dict:
    """{date: value} for the weekdays in the reply that have a value."""
    query = urlencode({"class": asset_class, "identifier": symbol,
                       "kind": kind, "days": _days()})
    request = urllib.request.Request(f"{API}?{query}",
                                     headers={"Authorization": f"Bearer {key}"})
    with opener(request, timeout=20) as response:
        series = json.load(response)["data"]["series"]
    return {p["date"]: p["value"] for p in series
            if p["value"] is not None and date.fromisoformat(p["date"]).weekday() < 5}


def _row(symbol: str, asset_class: str, cfg: dict, key: str, opener) -> dict:
    row = {"symbol": symbol, "date": None, "mentions": None, "usual": None,
           "ratio": None, "flag": False, "mood": None, "note": ""}
    counts = _weekday_series("mentions", asset_class, symbol, key, opener)
    if not counts:
        row["note"] = "no weekday data"
        return row
    latest = max(counts)
    row["date"], row["mentions"] = latest, counts[latest]
    earlier = [v for d, v in counts.items() if d < latest]
    usual = median(earlier) if len(earlier) >= MIN_EARLIER_DAYS else 0
    if not usual:
        row["note"] = "too few weekdays to compare"
        return row
    ratio = counts[latest] / usual
    row["usual"], row["ratio"] = round(usual), round(ratio, 2)
    row["flag"] = ratio >= cfg["min_ratio"] and counts[latest] >= cfg["min_mentions"]
    if row["flag"]:
        row["mood"] = _weekday_series("index", asset_class, symbol, key, opener).get(latest)
    return row


def scan(symbols=None, *, opener=urllib.request.urlopen) -> list[dict]:
    """The registered scanner: one row per ticker."""
    cfg = _cfg()
    key = os.getenv("ASSETFEED_API_KEY", "").strip()
    if not key:
        raise ScanError("ASSETFEED_API_KEY is not set.")
    etfs = {s.upper() for s in cfg["etf_symbols"]}
    rows = []
    for symbol in (s.upper() for s in (symbols or cfg["symbols"])):
        try:
            rows.append(_row(symbol, "etf" if symbol in etfs else "stock",
                             cfg, key, opener))
        except urllib.error.HTTPError as e:
            if e.code == 403 and _days() > DAYS:
                raise ScanError(f"AssetFeed did not allow {_days()} days with this key "
                                "(HTTP 403). Lower ASSETFEED_DAYS or check "
                                "ASSETFEED_API_KEY.") from e
            if e.code in (401, 403):
                raise ScanError(f"AssetFeed refused the API key (HTTP {e.code}). "
                                "Check ASSETFEED_API_KEY.") from e
            if e.code == 429:
                raise ScanError("AssetFeed request limit reached (HTTP 429). "
                                "Try again later.") from e
            rows.append(_failed(symbol, f"no data (HTTP {e.code})"))
        except (OSError, ValueError, KeyError, TypeError) as e:
            rows.append(_failed(symbol, f"no data ({type(e).__name__})"))
    return rows


def _failed(symbol: str, note: str) -> dict:
    return {"symbol": symbol, "date": None, "mentions": None, "usual": None,
            "ratio": None, "flag": False, "mood": None, "note": note}


def format_rows(rows: list[dict]) -> str:
    lines = []
    for r in rows:
        if r["date"] is None or r["ratio"] is None:
            lines.append(f"{r['symbol']:<6} {r['note']}")
            continue
        line = (f"{r['symbol']:<6} {r['date']}  mentions: {r['mentions']}  "
                f"usual: {r['usual']}  x{r['ratio']}")
        if r["flag"]:
            mood = "n/a" if r["mood"] is None else f"{r['mood']}/100"
            line += f"  <- more than usual, mood: {mood}"
        lines.append(line)
    return "\n".join(lines)


def register(ctx) -> None:
    global _ctx
    _ctx = ctx
    ctx.register_config(SCHEMA)
    ctx.register_scanner(
        "crowd-attention", scan,
        description="Tickers mentioned far more than on earlier weekdays, with mood.")


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    from atrade import plugins

    try:                                    # the desk's own .env, if present
        from dotenv import load_dotenv
        load_dotenv(root / ".env", override=False)
    except ImportError:
        pass

    entry = plugins.registry().scanners.get("crowd-attention")
    if entry is None:
        print("The crowd-attention plugin is disabled.", file=sys.stderr)
        return 1
    try:
        print(format_rows(entry["fn"](argv)))
    except RuntimeError as e:     # ScanError from the copy the desk loaded
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
