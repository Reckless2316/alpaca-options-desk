#!/usr/bin/env python3
"""Launch the Alpaca Options Desk web GUI."""
from __future__ import annotations

import argparse
import sys
import webbrowser

import uvicorn

from atrade.config import ConfigError, load_settings


def main() -> int:
    ap = argparse.ArgumentParser(description="Alpaca options trading desk (local web GUI)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default: loopback only)")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--open", action="store_true", help="open a browser window on start")
    ap.add_argument("--reload", action="store_true", help="auto-reload on code changes")
    args = ap.parse_args()

    try:
        s = load_settings()
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    mode = "PAPER" if s.paper else "*** LIVE ***"
    print(f"  Alpaca Options Desk  |  {mode}  |  key {s.masked_key}")
    print(f"  http://{args.host}:{args.port}\n")
    if not s.paper:
        print("  WARNING: live trading account. Orders use real money.\n")
    if args.host not in {"127.0.0.1", "localhost"}:
        print(f"  WARNING: binding {args.host} exposes an unauthenticated trading UI "
              f"to your network.\n")

    if args.open:
        webbrowser.open(f"http://{args.host}:{args.port}")

    uvicorn.run("atrade.server:app", host=args.host, port=args.port,
                reload=args.reload, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
