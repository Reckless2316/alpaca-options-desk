"""Pre-trade risk limits.

Every rule returns a string to veto the order, or None to allow it. Rules run
at the same chokepoint as the trading gates, so a veto stops the order no
matter which path built it -- GUI, CLI, or agent.

Limits live in ``config.json`` beside this file and are re-read on each call so
you can tighten them without restarting the desk. An unreadable config is
treated as the built-in defaults rather than as "no limits".
"""
from __future__ import annotations

import json
from pathlib import Path

CONFIG = Path(__file__).with_name("config.json")

DEFAULTS = {
    "max_contracts_per_order": 10,
    "max_net_debit": 2500,
    "max_defined_risk": 5000,
    "symbol_allowlist": [],
    "block_undefined_risk_live": True,
    "max_spread_pct_of_mid": 40,
    "require_two_sided_market": True,
}


def _cfg() -> dict:
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        return {**DEFAULTS, **data}
    except Exception:
        return dict(DEFAULTS)


def _limit_size(*, qty, legs, **_):
    c = _cfg()
    cap = c["max_contracts_per_order"]
    total = qty * sum(l.get("ratio", 1) for l in legs)
    if total > cap:
        return f"{total} contracts exceeds the {cap}-contract cap."
    return None


def _limit_debit(*, analytics, **_):
    c = _cfg()
    cash = analytics.get("net_cash")
    if cash is None:
        return None
    if cash > 0 and cash > c["max_net_debit"]:
        return f"net debit ${cash:,.0f} exceeds the ${c['max_net_debit']:,.0f} cap."
    return None


def _limit_defined_risk(*, analytics, **_):
    c = _cfg()
    risk = analytics.get("capital_at_risk")
    if risk is not None and risk > c["max_defined_risk"]:
        return f"capital at risk ${risk:,.0f} exceeds the ${c['max_defined_risk']:,.0f} cap."
    return None


def _allowlist(*, symbol, **_):
    allow = _cfg()["symbol_allowlist"]
    if allow and symbol.upper() not in {s.upper() for s in allow}:
        return f"{symbol} is not on the symbol allowlist ({', '.join(allow)})."
    return None


def _undefined_risk_live(*, mode, analytics, strategy, **_):
    c = _cfg()
    if not c["block_undefined_risk_live"] or mode != "live":
        return None
    if analytics.get("loss_unbounded") or strategy.get("risk") == "undefined":
        return (f"{strategy.get('name')} has undefined risk and this is the LIVE "
                f"account. Blocked by risk-limits.")
    return None


def _liquidity(*, legs, **_):
    c = _cfg()
    for l in legs:
        bid, ask, mid = l.get("bid"), l.get("ask"), l.get("mid")
        if c["require_two_sided_market"] and (not bid or not ask):
            return f"{l['symbol']} has no two-sided market."
        if mid and bid and ask:
            pct = (ask - bid) / mid * 100
            if pct > c["max_spread_pct_of_mid"]:
                return (f"{l['symbol']} spread is {pct:.0f}% of mid, over the "
                        f"{c['max_spread_pct_of_mid']}% limit.")
    return None


def register(ctx) -> None:
    for fn in (_limit_size, _limit_debit, _limit_defined_risk, _allowlist,
               _undefined_risk_live, _liquidity):
        ctx.register_risk_rule(fn, name=fn.__name__.lstrip("_"))
    ctx.register_panel({
        "id": "risk-limits",
        "label": "Risk limits",
        "config_path": str(CONFIG),
        "fields": list(DEFAULTS.keys()),
    })
