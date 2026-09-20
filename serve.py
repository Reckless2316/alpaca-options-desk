#!/usr/bin/env python3
"""Launch the Alpaca Options Desk web GUI."""
from __future__ import annotations

# Hand over to .venv's interpreter before importing anything third-party,
# so `python3 serve.py` works from a shell that never activated the venv.
import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from atrade_bootstrap import ensure_venv as _ensure_venv
_ensure_venv(__file__, needs="uvicorn")

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

import uvicorn

from atrade.config import ConfigError, load_settings

BANNER = "Alpaca Options Desk"


# ----------------------------------------------------------------- probes --

def port_busy(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


def desk_identity(host: str, port: int) -> dict | None:
    """Return the session payload if OUR desk answers, else None.

    Distinguishes 'my desk is already running' from 'something unrelated has
    the port', which need completely different advice.
    """
    try:
        with urllib.request.urlopen(
                f"http://{host}:{port}/api/session", timeout=2) as f:
            data = json.load(f)
        return data if "mode" in data and "paper" in data else None
    except Exception:
        return None


def holder_pids(port: int) -> list[int]:
    """PIDs listening on the port. Best effort; empty list is not an error."""
    pids: list[int] = []
    try:
        out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True,
                             timeout=5).stdout
        for line in out.splitlines():
            if f":{port} " in line or line.rstrip().endswith(f":{port}"):
                pids += [int(m) for m in re.findall(r"pid=(\d+)", line)]
    except Exception:
        pass
    return sorted(set(pids))


def is_our_desk_process(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        return "serve.py" in cmd and "python" in cmd
    except OSError:
        return False


def stop_desk(host: str, port: int, *, timeout: float = 8.0) -> tuple[bool, str]:
    """Stop a desk we own on this port. Refuses to touch anything else."""
    if not port_busy(host, port):
        return True, "nothing was listening"
    if desk_identity(host, port) is None:
        return False, ("the process on this port is not an Alpaca desk — "
                       "refusing to kill it")
    pids = [p for p in holder_pids(port) if is_our_desk_process(p)]
    if not pids:
        return False, ("could not identify the desk's PID (ss unavailable?). "
                       "Stop it by hand, or use a different --port")
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as e:
            return False, f"could not signal pid {pid}: {e}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not port_busy(host, port):
            return True, f"stopped pid(s) {', '.join(map(str, pids))}"
        time.sleep(0.25)
    for pid in pids:                       # it ignored SIGTERM
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(0.5)
    return (not port_busy(host, port)), f"force-killed pid(s) {', '.join(map(str, pids))}"


# ------------------------------------------------------------------- main --

def main() -> int:
    ap = argparse.ArgumentParser(description="Alpaca options trading desk (local web GUI)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default: loopback only)")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--open", action="store_true", help="open a browser window on start")
    ap.add_argument("--reload", action="store_true", help="auto-reload on code changes")
    ap.add_argument("--stop", action="store_true", help="stop a desk running on this port and exit")
    ap.add_argument("--restart", action="store_true", help="stop an existing desk, then start")
    ap.add_argument("--status", action="store_true", help="report what is on this port and exit")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"

    # ---- status -----------------------------------------------------------
    if args.status:
        who = desk_identity(args.host, args.port)
        if who:
            print(f"  desk running at {url}  [{who['mode']}]  key {who['key']}")
            pids = [p for p in holder_pids(args.port) if is_our_desk_process(p)]
            if pids:
                print(f"  pid {', '.join(map(str, pids))}")
            return 0
        if port_busy(args.host, args.port):
            print(f"  port {args.port} is in use, but not by an Alpaca desk")
            return 1
        print(f"  nothing listening on {url}")
        return 1

    # ---- stop / restart ---------------------------------------------------
    if args.stop or args.restart:
        ok, msg = stop_desk(args.host, args.port)
        print(f"  {'stopped' if ok else 'could not stop'}: {msg}")
        if args.stop:
            return 0 if ok else 1
        if not ok:
            return 1

    # ---- the case that used to be a traceback -----------------------------
    if port_busy(args.host, args.port):
        who = desk_identity(args.host, args.port)
        if who:
            print(f"\n  A desk is already running at {url}  "
                  f"[{who['mode']}]  key {who['key']}\n")
            print("  Nothing to do — open that one:")
            print(f"    {url}\n")
            print("  Or, if you want a fresh process:")
            print(f"    python serve.py --restart          # stop it and start again")
            print(f"    python serve.py --stop             # just stop it")
            print(f"    python serve.py --port {args.port + 1}        # run a second desk\n")
            if args.open:
                webbrowser.open(url)
            return 0
        pids = holder_pids(args.port)
        who_str = f" (pid {', '.join(map(str, pids))})" if pids else ""
        print(f"\n  Port {args.port} is already in use by another program{who_str}, "
              f"not by a desk.\n", file=sys.stderr)
        print(f"  Use a different port:   python serve.py --port {args.port + 1}",
              file=sys.stderr)
        if pids:
            print(f"  Or inspect it:          ps -p {pids[0]} -o pid,args\n", file=sys.stderr)
        return 1

    # ---- credentials ------------------------------------------------------
    try:
        s = load_settings()
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    mode = "PAPER" if s.paper else "*** LIVE ***"
    print(f"  {BANNER}  |  {mode}  |  key {s.masked_key}")
    print(f"  {url}\n")
    if not s.paper:
        print("  WARNING: live trading account. Orders use real money.\n")
    if args.host not in {"127.0.0.1", "localhost"}:
        print(f"  WARNING: binding {args.host} exposes an unauthenticated trading UI "
              f"to your network.\n")

    if args.open:
        webbrowser.open(url)

    try:
        uvicorn.run("atrade.server:app", host=args.host, port=args.port,
                    reload=args.reload, log_level="warning")
    except OSError as e:
        # A race between the probe above and the bind below.
        if getattr(e, "errno", None) == 98:
            print(f"\n  Port {args.port} was taken while starting. "
                  f"Try: python serve.py --port {args.port + 1}\n", file=sys.stderr)
            return 1
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
