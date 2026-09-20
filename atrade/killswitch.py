"""Remote and automatic paths that can shut the live gates.

Every path here can only ever turn things OFF. Arming stays local and
interactive, which is what makes it safe to expose a kill endpoint at all: the
worst outcome of a leaked token or a stray request is that your trading stops.

Four independent paths, because a kill switch with one dependency is not a kill
switch:

  1. local      -- the GUI toggles and ``trade.ai gate`` CLI
  2. webhook    -- an authenticated HTTP endpoint (LAN, Tailscale, tunnel)
  3. ntfy       -- an OUTBOUND long-poll subscription to a private topic. No
                   inbound port, works behind NAT/CGNAT, and the Android ntfy
                   app can publish to the topic from anywhere.
  4. deadman    -- the arm's own TTL, enforced by a local monitor thread. This
                   is the one that works when you cannot reach the machine.

``config.json`` lives beside ``gates.json`` and holds the shared secret.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import gates

CONFIG_PATH = gates.STATE_DIR / "killswitch.json"
DEFAULT_NTFY_SERVER = "https://ntfy.sh"
KILL_WORDS = {"kill", "stop", "halt", "panic", "flat", "off", "abort"}


# ---------------------------------------------------------------- config ---

def _default_config() -> dict:
    return {
        "token": secrets.token_urlsafe(32),
        "ntfy": {
            "enabled": False,
            "server": DEFAULT_NTFY_SERVER,
            # A topic is a bearer secret on public ntfy: anyone who knows it can
            # publish. That is acceptable for a path that can only stop trading.
            "topic": "alpaca-kill-" + secrets.token_hex(12),
        },
        "deadman": {"enabled": True, "poll_seconds": 15},
        "kill_also_cancels_orders": True,
    }


def load_config() -> dict:
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            base = _default_config()
            base.update({k: v for k, v in data.items() if k in base})
            for k in ("ntfy", "deadman"):
                if isinstance(data.get(k), dict):
                    base[k] = {**base[k], **data[k]}
            return base
    except Exception:
        pass
    cfg = _default_config()
    save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    gates.STATE_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        CONFIG_PATH.chmod(0o600)
    except OSError:
        pass


def verify_token(supplied: str | None) -> bool:
    """Constant-time comparison against the configured token."""
    if not supplied:
        return False
    return hmac.compare_digest(str(supplied), str(load_config()["token"]))


# ------------------------------------------------------------ kill action ---

def trigger(reason: str, source: str, *, cancel_orders: bool | None = None) -> dict:
    """Shut the live gates and, optionally, pull working orders.

    Cancelling is best-effort: the gate must close even if the broker call
    fails, so the network step never gates the state change.
    """
    st = gates.kill(reason=reason, source=source)
    cfg = load_config()
    if cancel_orders is None:
        cancel_orders = bool(cfg.get("kill_also_cancels_orders", True))
    cancelled, err = None, None
    if cancel_orders:
        try:
            from . import orders
            cancelled = len(orders.cancel_all().get("cancelled", []))
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
    return {"killed": True, "reason": reason, "source": source,
            "cancelled_orders": cancelled, "cancel_error": err, "gates": st}


# ------------------------------------------------------------------ ntfy ---

class NtfyListener(threading.Thread):
    """Outbound long-poll on an ntfy topic. Any kill word shuts the gates.

    Reconnects with backoff forever; a dropped connection must never be
    mistaken for 'no kill requested'. When the stream is down we do not fail
    open -- the deadman TTL is what covers that window.
    """

    daemon = True

    def __init__(self, cfg: dict):
        super().__init__(name="ntfy-killswitch")
        n = cfg.get("ntfy", {})
        self.server = (n.get("server") or DEFAULT_NTFY_SERVER).rstrip("/")
        self.topic = n.get("topic") or ""
        self._stop = threading.Event()
        self.last_error: str | None = None
        self.connected = False
        self.last_message_at: float | None = None

    @property
    def url(self) -> str:
        return f"{self.server}/{urllib.parse.quote(self.topic)}/json"

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        backoff = 2
        while not self._stop.is_set():
            try:
                req = urllib.request.Request(self.url, headers={"Accept": "application/x-ndjson"})
                with urllib.request.urlopen(req, timeout=90) as resp:
                    self.connected = True
                    self.last_error = None
                    backoff = 2
                    for raw in resp:
                        if self._stop.is_set():
                            return
                        self._handle(raw)
            except Exception as e:
                self.connected = False
                self.last_error = f"{type(e).__name__}: {e}"
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, 60)

    def _handle(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw.decode("utf-8", "replace").strip() or "{}")
        except Exception:
            return
        if msg.get("event") != "message":
            return
        self.last_message_at = time.time()
        body = f"{msg.get('title', '')} {msg.get('message', '')}".strip().lower()
        if any(w in body.split() or w in body for w in KILL_WORDS):
            trigger(reason=f"ntfy: {body[:80]}", source="ntfy")

    def publish_hint(self) -> str:
        return f"curl -d 'kill' {self.server}/{self.topic}"


# --------------------------------------------------------------- deadman ---

class DeadmanMonitor(threading.Thread):
    """Enforce arm expiry even when nothing calls ``check()``.

    ``check()`` already treats an expired arm as closed, so this thread is not
    what makes expiry correct -- it is what makes expiry *observable*: it writes
    the closure into the state file and the audit log at the moment it happens,
    so the UI and the log agree with reality.
    """

    daemon = True

    def __init__(self, poll_seconds: int = 15):
        super().__init__(name="deadman-killswitch")
        self.poll = max(2, int(poll_seconds))
        self._stop = threading.Event()
        self.last_check: float | None = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.wait(self.poll):
            self.last_check = time.time()
            try:
                st = gates.status()
                stale = ("expired", "timestamp in the future — closed",
                         "bad expiry — closed")
                for key in ("live_a", "live_b"):
                    g = st[key]
                    if g["raw_on"] and not g["on"] and g["why"] in stale:
                        gates.close_gate(key, source="deadman", reason=g["why"])
            except Exception:
                pass


# -------------------------------------------------------------- lifecycle ---

_listener: NtfyListener | None = None
_deadman: DeadmanMonitor | None = None


def start(cfg: dict | None = None) -> dict:
    global _listener, _deadman
    cfg = cfg or load_config()
    started = []
    if cfg.get("ntfy", {}).get("enabled") and _listener is None:
        _listener = NtfyListener(cfg)
        _listener.start()
        started.append("ntfy")
    if cfg.get("deadman", {}).get("enabled", True) and _deadman is None:
        _deadman = DeadmanMonitor(cfg.get("deadman", {}).get("poll_seconds", 15))
        _deadman.start()
        started.append("deadman")
    return {"started": started}


def stop() -> None:
    global _listener, _deadman
    for t in (_listener, _deadman):
        if t is not None:
            t.stop()
    _listener = _deadman = None


def health() -> dict:
    cfg = load_config()
    n = cfg.get("ntfy", {})
    return {
        "webhook": {"enabled": True, "token_set": bool(cfg.get("token"))},
        "ntfy": {
            "enabled": bool(n.get("enabled")),
            "server": n.get("server"),
            "topic": n.get("topic"),
            "running": _listener is not None and _listener.is_alive(),
            "connected": bool(_listener and _listener.connected),
            "last_error": _listener.last_error if _listener else None,
            "last_message_at": _listener.last_message_at if _listener else None,
        },
        "deadman": {
            "enabled": bool(cfg.get("deadman", {}).get("enabled", True)),
            "running": _deadman is not None and _deadman.is_alive(),
            "last_check": _deadman.last_check if _deadman else None,
            "poll_seconds": cfg.get("deadman", {}).get("poll_seconds", 15),
        },
    }
