"""Dashboard backend for the trade-ai pane.

Mounted at /api/plugins/trade-ai/. It only reports whether the desk is running
and where it lives -- the pane itself embeds the desk's own GUI rather than
reimplementing it, so there is exactly one trading UI to keep correct.

Deliberately read-only: no route here can place an order or open a gate.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()


def _bridge():
    if "desk_bridge" in sys.modules:
        return sys.modules["desk_bridge"]
    path = Path(__file__).resolve().parent.parent / "desk.py"
    spec = importlib.util.spec_from_file_location("desk_bridge", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["desk_bridge"] = mod
    spec.loader.exec_module(mod)
    return mod


@router.get("/status")
def status():
    d = _bridge()
    up = d.is_up()
    out = {"up": up, "url": d.DESK_URL, "root": str(d.DESK_ROOT)}
    if up:
        try:
            g = d.gates()
            out["mode"] = g["mode"]
            out["paper_open"] = g["paper_ok"]
            out["live_armed"] = g["live"]
            a = d.account()
            out["equity"] = a["equity"]
            out["day_pl"] = a["day_pl"]
        except Exception as e:
            out["error"] = str(e)
    return out


@router.post("/start")
def start():
    d = _bridge()
    return {"started": d.ensure_up(), "url": d.DESK_URL}
