"""Opt-in installer, local import and credential-separated AssetFeed collector."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from atrade import attention as a

HOME = Path(os.getenv("ALPACA_DESK_HOME", Path.home() / ".alpaca-desk"))
CACHE = HOME / "attention"
EXAMPLE = ROOT / "examples" / "crowd-attention"


def install():
    dest = HOME / "scanners" / EXAMPLE.name
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (dest / "plugin.yaml").open("xb") as out:
        out.write((EXAMPLE / "plugin.yaml").read_bytes())
    print("Installed. Reload plugins, then enable Crowd attention.")


def save(path, doc):
    tmp = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    name = Path(tmp.name)
    try:
        with tmp:
            json.dump(doc, tmp, allow_nan=False)
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def authors(symbol, rows, today, demo=False):
    """One complete UTC day per row. Discard author identifiers after counting."""
    if not isinstance(rows, list) or len(rows) != 6:
        raise ValueError
    days = []
    for day, row in zip(a.dates(today), rows):
        if (not isinstance(row, dict) or row.get("date") != day or row.get("symbol") != symbol
                or row.get("complete") is not True or not isinstance(row.get("authors"), list)):
            raise ValueError
        ids = row["authors"]
        if any(not isinstance(i, str) or not i.strip() or len(i) > 256 for i in ids):
            raise ValueError
        days.append(dict(date=day, count=len({i.strip() for i in ids}), mood=row.get("mood")))
    return dict(symbol=symbol, source="demo" if demo else "local",
                metric="unique_authors", days=days)


def demo_data(symbol, today):
    fixture = json.loads((EXAMPLE / "sample.json").read_text())
    rows = [dict(date=day, symbol=symbol, complete=True, **row)
            for day, row in zip(a.dates(today), fixture)]
    return authors(symbol, rows, today, demo=True)


def fetch(symbol):
    key = os.environ.get("ASSETFEED_API_KEY", "").strip()
    if not key:
        raise ValueError("missing key")
    # No shell, inherited environment, site packages, .env or user callbacks.
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "scripts" / "assetfeed_worker.py"), symbol],
        input=key.encode(), env={}, capture_output=True, timeout=12, check=True)
    return json.loads(proc.stdout)


def collect(symbol, today):
    path = CACHE / f"{symbol}.json"
    try:
        existing = a.read_snapshot(path)
        if a.score(existing, symbol, today)["source"] == "assetfeed":
            return existing
    except (ValueError, OSError, TypeError, RecursionError):
        pass
    if not os.environ.get("ASSETFEED_API_KEY", "").strip():
        raise SystemExit("Set ASSETFEED_API_KEY in the collector environment only.")
    # A single collector per home. Reserve the cooldown even on network failure.
    lock = CACHE / ".collecting"
    try:
        lock.mkdir()
    except FileExistsError:
        raise SystemExit("Collector locked. Check for a running collection.") from None
    try:
        stamp = CACHE / ".last-attempt"
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 60:
            raise SystemExit("Wait 60 seconds between AssetFeed attempts.")
        stamp.touch()
        return fetch(symbol)
    finally:
        lock.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true")
    group.add_argument("--demo", action="store_true")
    group.add_argument("--authors", type=Path, metavar="JSON")
    group.add_argument("--assetfeed", action="store_true")
    parser.add_argument("symbol", nargs="?", type=str.upper)
    args = parser.parse_args()
    if args.install:
        return install()
    symbol = args.symbol
    if not symbol or not a.SYMBOL.fullmatch(symbol):
        parser.error("Specify a stock ticker such as AAPL.")
    today = a.today_utc()
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = CACHE / f"{symbol}.json"
    if args.demo:
        if path.exists() and a.read_snapshot(path).get("source") != "demo":
            raise SystemExit("Demo will not replace existing data. Use an empty desk home.")
        doc = demo_data(symbol, today)
    elif args.authors:
        if args.authors.stat().st_size > 8_000_000:
            raise ValueError
        doc = authors(symbol, json.loads(args.authors.read_bytes()), today)
    else:
        doc = collect(symbol, today)
    result = a.score(doc, symbol, a.today_utc())
    save(path, doc)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except FileExistsError:
        raise SystemExit("Already installed. Existing file preserved.") from None
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        raise SystemExit("Collection failed. Check input, data coverage and access. No update.") from None
