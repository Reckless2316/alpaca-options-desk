"""Trading gates: the kill-switch state machine.

Design rules, in order of importance:

1. **Fail closed.** A missing file, corrupt JSON, an unreadable path, a clock
   that jumped, an expired arm -- every one of these resolves to OFF. The only
   way to get a True out of this module is an intact, current, explicitly-armed
   state file.

2. **Live needs two independent gates.** ``live_a`` (ARM) and ``live_b``
   (ENABLE) must BOTH be on. Turning either off kills live immediately. They
   are deliberately separate keys with separate timestamps so that a partial
   write can never leave both on.

3. **Arming expires.** A live arm carries a TTL. If you lose contact with the
   machine, the gate closes on its own -- the safety net that does not depend on
   you being able to reach the kill switch.

4. **Remote paths may only ever turn things OFF.** Arming is local and
   interactive. This asymmetry is what makes it safe to expose a kill endpoint
   with a shared token: the worst an attacker can do is stop your trading.

5. **Risk-off, not lock-in.** Gates block *opening* exposure. Closing a
   position and flattening are always permitted, because a kill switch that
   traps you in a losing position is not a safety feature. Set
   ``block_closes`` if you genuinely want total lockout.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

STATE_DIR = Path(os.getenv("ALPACA_DESK_HOME", Path.home() / ".alpaca-desk"))
STATE_PATH = STATE_DIR / "gates.json"

Mode = Literal["paper", "live"]

DEFAULT_LIVE_TTL = 30 * 60      # seconds an ARM survives without renewal
DEFAULT_PAPER_TTL = 12 * 60 * 60
MAX_AUDIT = 200


class GateError(RuntimeError):
    pass


@dataclass
class Decision:
    allowed: bool
    reason: str
    mode: str = ""
    detail: dict = field(default_factory=dict)

    def raise_if_blocked(self) -> None:
        if not self.allowed:
            raise GateError(self.reason)


# --------------------------------------------------------------- storage ---

def _blank() -> dict:
    return {
        "version": 1,
        "paper": {"on": False, "since": None, "expires_at": None},
        "live_a": {"on": False, "since": None, "expires_at": None},
        "live_b": {"on": False, "since": None, "expires_at": None},
        "block_closes": False,
        "killed_at": None,
        "kill_reason": None,
        "kill_source": None,
        "audit": [],
    }


def _read_raw() -> tuple[dict, str | None]:
    """Return (state, error). Any failure yields a blank (all-off) state."""
    try:
        if not STATE_PATH.exists():
            return _blank(), "no gate file — closed by default"
        with STATE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "live_a" not in data:
            return _blank(), "gate file malformed — closed"
        merged = _blank()
        merged.update({k: v for k, v in data.items() if k in merged})
        for k in ("paper", "live_a", "live_b"):
            if not isinstance(merged.get(k), dict):
                return _blank(), f"gate '{k}' malformed — closed"
        return merged, None
    except Exception as e:
        return _blank(), f"gate file unreadable ({type(e).__name__}) — closed"


def _write(state: dict) -> None:
    """Atomic replace. A torn write must never leave a gate readable as on."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".gates-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE_PATH)
        try:
            STATE_PATH.chmod(0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _audit(state: dict, action: str, source: str, detail: str = "") -> None:
    state.setdefault("audit", []).append({
        "at": time.time(), "action": action, "source": source, "detail": detail,
    })
    state["audit"] = state["audit"][-MAX_AUDIT:]


# ----------------------------------------------------------------- query ---

def _gate_live(g: dict, now: float) -> tuple[bool, str]:
    if not g.get("on"):
        return False, "off"
    exp = g.get("expires_at")
    if exp is not None:
        if not isinstance(exp, (int, float)):
            return False, "bad expiry — closed"
        if now >= exp:
            return False, "expired"
    since = g.get("since")
    # A state file written in the future means the clock moved; do not trust it.
    if isinstance(since, (int, float)) and since > now + 300:
        return False, "timestamp in the future — closed"
    return True, "on"


def status() -> dict:
    state, err = _read_raw()
    now = time.time()
    out = {"error": err, "killed_at": state.get("killed_at"),
           "kill_reason": state.get("kill_reason"), "kill_source": state.get("kill_source"),
           "block_closes": bool(state.get("block_closes")), "now": now,
           "state_path": str(STATE_PATH)}
    for k in ("paper", "live_a", "live_b"):
        ok, why = _gate_live(state.get(k, {}), now)
        exp = state.get(k, {}).get("expires_at")
        out[k] = {
            "on": ok, "raw_on": bool(state.get(k, {}).get("on")), "why": why,
            "since": state.get(k, {}).get("since"), "expires_at": exp,
            "seconds_left": max(0, int(exp - now)) if isinstance(exp, (int, float)) else None,
        }
    out["live"] = out["live_a"]["on"] and out["live_b"]["on"]
    out["paper_ok"] = out["paper"]["on"]
    return out


def check(mode: Mode, *, intent: str = "open") -> Decision:
    """Can an order of this kind go out right now?"""
    st = status()

    # Closing exposure is allowed even with the gates shut (see rule 5).
    if intent == "close" and not st["block_closes"]:
        return Decision(True, "closing allowed while gates are shut", mode, st)

    if st["error"]:
        return Decision(False, f"Gates closed: {st['error']}", mode, st)

    if mode == "paper":
        if not st["paper"]["on"]:
            return Decision(False, f"Paper gate is {st['paper']['why']}.", mode, st)
        return Decision(True, "paper gate open", mode, st)

    if mode == "live":
        a, b = st["live_a"], st["live_b"]
        if not (a["on"] and b["on"]):
            bad = []
            if not a["on"]:
                bad.append(f"ARM is {a['why']}")
            if not b["on"]:
                bad.append(f"ENABLE is {b['why']}")
            return Decision(False, "LIVE blocked: " + " and ".join(bad) + ".", mode, st)
        return Decision(True, "both live gates open", mode, st)

    return Decision(False, f"Unknown mode '{mode}'.", mode, st)


# ---------------------------------------------------------------- mutate ---

_KEYS = {"paper": "paper", "live_a": "live_a", "live_b": "live_b"}


def open_gate(name: str, *, source: str = "local", ttl: int | None = None) -> dict:
    """Arm a gate. Never reachable from a remote path -- see rule 4."""
    if name not in _KEYS:
        raise GateError(f"Unknown gate '{name}'.")
    state, err = _read_raw()
    if err and STATE_PATH.exists():
        raise GateError(f"Refusing to arm on top of a bad state file: {err}")
    now = time.time()
    if ttl is None:
        ttl = DEFAULT_PAPER_TTL if name == "paper" else DEFAULT_LIVE_TTL
    state[name] = {"on": True, "since": now, "expires_at": now + ttl if ttl else None}
    state["killed_at"] = None
    state["kill_reason"] = None
    state["kill_source"] = None
    _audit(state, f"open:{name}", source, f"ttl={ttl}s")
    _write(state)
    return status()


def close_gate(name: str, *, source: str = "local", reason: str = "") -> dict:
    if name not in _KEYS:
        raise GateError(f"Unknown gate '{name}'.")
    state, _ = _read_raw()
    state[name] = {"on": False, "since": time.time(), "expires_at": None}
    _audit(state, f"close:{name}", source, reason)
    _write(state)
    _sever()
    return status()


def renew(name: str, *, source: str = "local", ttl: int | None = None) -> dict:
    """Push out an arm's expiry. Only works on an already-open gate."""
    if name not in _KEYS:
        raise GateError(f"Unknown gate '{name}'.")
    state, err = _read_raw()
    if err:
        raise GateError(f"Cannot renew: {err}")
    if not state[name].get("on"):
        raise GateError(f"Gate '{name}' is not open.")
    if ttl is None:
        ttl = DEFAULT_PAPER_TTL if name == "paper" else DEFAULT_LIVE_TTL
    state[name]["expires_at"] = time.time() + ttl
    _audit(state, f"renew:{name}", source, f"ttl={ttl}s")
    _write(state)
    return status()


def kill(*, reason: str = "manual", source: str = "unknown",
         include_paper: bool = False) -> dict:
    """Shut every live gate at once. This is what every remote path calls.

    Idempotent and safe to call when already killed.
    """
    state, _ = _read_raw()
    now = time.time()
    for k in ("live_a", "live_b"):
        state[k] = {"on": False, "since": now, "expires_at": None}
    if include_paper:
        state["paper"] = {"on": False, "since": now, "expires_at": None}
    state["killed_at"] = now
    state["kill_reason"] = reason
    state["kill_source"] = source
    _audit(state, "KILL", source, reason)
    _write(state)
    _sever()
    return status()


def set_block_closes(value: bool, *, source: str = "local") -> dict:
    state, _ = _read_raw()
    state["block_closes"] = bool(value)
    _audit(state, f"block_closes={bool(value)}", source)
    _write(state)
    return status()


def audit(limit: int = 50) -> list[dict]:
    state, _ = _read_raw()
    return list(reversed(state.get("audit", [])))[:limit]


def _sever() -> None:
    """Drop cached broker clients so nothing holds a warm authenticated session.

    The gate check is what actually blocks an order; this makes 'kill' mean the
    connection is gone too, rather than merely unused.
    """
    try:
        from . import client
        for fn in (client.trading, client.option_data, client.stock_data, client.settings):
            try:
                fn.cache_clear()
            except Exception:
                pass
    except Exception:
        pass


def bootstrap() -> dict:
    """Create the state file if none exists.

    Paper opens by default: it is a simulated account, and a gate that blocks
    paper trading only teaches people to click past gates. Live stays shut --
    both live gates must always be armed deliberately, and no default, config
    value or environment variable can open them.
    """
    if not STATE_PATH.exists():
        state = _blank()
        now = time.time()
        state["paper"] = {"on": True, "since": now, "expires_at": now + DEFAULT_PAPER_TTL}
        _audit(state, "bootstrap", "local", "paper open by default; live closed")
        _write(state)
    return status()
