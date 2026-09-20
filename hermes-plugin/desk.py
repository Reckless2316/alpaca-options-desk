"""HTTP bridge to the Alpaca Options Desk.

The desk runs on its own interpreter (3.14, with alpaca-py) while Hermes runs
3.11, so this plugin deliberately does NOT import the desk package. Everything
goes over loopback HTTP.

That process boundary is also a safety property: the trading gates and the
plugin risk rules are enforced inside the desk, so nothing here -- no tool, no
prompt injection, no bug in this file -- can talk its way past them.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DESK_ROOT = Path(os.getenv("ALPACA_DESK_ROOT", Path.home() / "alpaca-trading"))
DESK_URL = os.getenv("ALPACA_DESK_URL", "http://127.0.0.1:8787").rstrip("/")
DESK_PY = DESK_ROOT / ".venv" / "bin" / "python"
TIMEOUT = 45


class DeskError(RuntimeError):
    pass


class DeskDown(DeskError):
    pass


def _request(method: str, path: str, body: dict | None = None, timeout: int = TIMEOUT):
    url = DESK_URL + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return json.loads(f.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode())
            msg = payload.get("detail") or payload.get("error") or str(e)
        except Exception:
            msg = str(e)
        raise DeskError(msg) from None
    except urllib.error.URLError as e:
        raise DeskDown(f"Desk is not reachable at {DESK_URL} ({e.reason}). "
                       f"Start it with: hermes trade.ai serve") from None
    except Exception as e:
        raise DeskError(f"{type(e).__name__}: {e}") from None


def get(path: str, **params):
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    return _request("GET", path + (f"?{q}" if q else ""))


def post(path: str, body: dict | None = None, timeout: int = TIMEOUT):
    return _request("POST", path, body or {}, timeout=timeout)


def delete(path: str):
    return _request("DELETE", path)


def is_up() -> bool:
    try:
        _request("GET", "/api/session", timeout=4)
        return True
    except Exception:
        return False


def ensure_up(*, autostart: bool = True, wait: float = 25.0) -> bool:
    """Return True if the desk is serving; optionally start it first."""
    if is_up():
        return True
    if not autostart:
        return False
    if not DESK_PY.exists():
        raise DeskError(f"Desk interpreter not found at {DESK_PY}. "
                        f"Set ALPACA_DESK_ROOT to the project directory.")
    subprocess.Popen(
        [str(DESK_PY), str(DESK_ROOT / "serve.py"), "--port",
         str(urllib.parse.urlparse(DESK_URL).port or 8787)],
        cwd=str(DESK_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.time() + wait
    while time.time() < deadline:
        if is_up():
            return True
        time.sleep(0.5)
    return False


# ---------------------------------------------------------------- helpers ---

def account():      return get("/api/account")
def clock():        return get("/api/clock")
def positions():    return get("/api/positions")
def orders(status="all", limit=25): return get("/api/orders", status=status, limit=limit)
def gates():        return get("/api/gates")
def strategies():   return get("/api/strategies")
def expirations(symbol): return get("/api/expirations", symbol=symbol)
def chain(symbol, expiration, strikes=12):
    return get("/api/chain", symbol=symbol, expiration=expiration, strikes=strikes)


def preview(strategy, symbol, strikes, expirations_, qty=1):
    return post("/api/preview", {"strategy": strategy, "symbol": symbol,
                                 "strikes": strikes, "expirations": expirations_, "qty": qty})


def place(strategy, symbol, strikes, expirations_, qty=1, order_type="limit",
          limit_price=None, tif="day", intent="open", source="hermes"):
    return post("/api/order", {"strategy": strategy, "symbol": symbol, "strikes": strikes,
                               "expirations": expirations_, "qty": qty,
                               "order_type": order_type, "limit_price": limit_price,
                               "tif": tif, "intent": intent, "confirm": True,
                               "source": source})


def kill(reason="hermes", source="hermes"):
    return post("/api/kill", {"reason": reason, "source": source})


def gate_open(gate, ttl=None):  return post("/api/gates/open", {"gate": gate, "ttl": ttl})
def gate_close(gate):           return post("/api/gates/close", {"gate": gate})
def gate_renew(gate):           return post("/api/gates/renew", {"gate": gate})
def gate_audit(limit=30):       return get("/api/gates/audit", limit=limit)
def flatten(confirm=False):     return post("/api/flatten", {"confirm": confirm})
def close_position(sym, confirm=False):
    return post(f"/api/positions/{urllib.parse.quote(sym)}/close", {"confirm": confirm})
def plugins():      return get("/api/plugins")
def portfolio(period="1M"): return get("/api/portfolio", period=period)
def trades(limit=300):      return get("/api/portfolio/trades", limit=limit)
def pgreeks():              return get("/api/portfolio/greeks")
def volatility(symbol):     return get("/api/volatility", symbol=symbol)
def symbols(q="", limit=12): return get("/api/symbols", q=q, limit=limit)


def score(strategy, symbol, strikes, expirations_, qty=1):
    return post("/api/score", {"strategy": strategy, "symbol": symbol, "strikes": strikes,
                               "expirations": expirations_, "qty": qty})
def ks_config():    return get("/api/killswitch/config")
