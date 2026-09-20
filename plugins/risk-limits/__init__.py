"""Pre-trade risk limits.

Every rule returns a string to veto the order, or None to allow it. Rules run
at the same chokepoint as the trading gates, so a veto stops the order whatever
built it -- GUI, CLI, or agent.

**Defaults scale with the account.** Fixed dollar caps are wrong for everyone
except the person who picked them: $2,500 is user on a $10k account and
pointless on a $500k one. The shipped limits are therefore percentages of
equity, with optional absolute caps for anyone who wants a hard ceiling too.

Every rule can be turned off individually, and the whole plugin can be disabled
from the Plugins tab without deleting anything.
"""
from __future__ import annotations

# Percentages are of account equity at the moment the order is submitted.
SCHEMA = {
    "max_contracts_per_order": {
        "type": "int", "default": 10, "min": 1, "max": 1000, "unit": "contracts",
        "label": "Max contracts per order",
        "help": "Total contracts across all legs, after the quantity multiplier.",
    },
    "max_risk_pct_of_equity": {
        "type": "float", "default": 5.0, "min": 0.1, "max": 100.0, "unit": "%",
        "label": "Max risk per trade",
        "help": "Defined risk as a share of equity. The classic guidance is 1-2% "
                "per position; 5% is deliberately loose so it does not fight you "
                "on a small account.",
    },
    "max_debit_pct_of_equity": {
        "type": "float", "default": 2.5, "min": 0.1, "max": 100.0, "unit": "%",
        "label": "Max debit per trade",
        "help": "Cash paid out as a share of equity. Credit trades are unaffected.",
    },
    "max_net_debit_abs": {
        "type": "float", "default": 0, "min": 0, "unit": "$",
        "label": "Absolute debit ceiling",
        "help": "Hard dollar cap applied on top of the percentage. 0 disables it.",
    },
    "max_defined_risk_abs": {
        "type": "float", "default": 0, "min": 0, "unit": "$",
        "label": "Absolute risk ceiling",
        "help": "Hard dollar cap on defined risk. 0 disables it.",
    },
    "symbol_allowlist": {
        "type": "list", "default": [],
        "label": "Symbol allowlist",
        "help": "Only these underlyings may be traded. Empty means no restriction.",
    },
    "symbol_blocklist": {
        "type": "list", "default": [],
        "label": "Symbol blocklist",
        "help": "Underlyings that may never be traded.",
    },
    "block_undefined_risk_live": {
        "type": "bool", "default": True,
        "label": "Block undefined risk on LIVE",
        "help": "Refuse naked shorts and other uncapped structures on the live "
                "account. Paper is unaffected so you can still test them.",
    },
    "block_undefined_risk_paper": {
        "type": "bool", "default": False,
        "label": "Block undefined risk on PAPER too",
        "help": "Off by default — paper is where you should be allowed to find out.",
    },
    "max_spread_pct_of_mid": {
        "type": "float", "default": 40.0, "min": 1.0, "max": 500.0, "unit": "%",
        "label": "Max bid/ask spread",
        "help": "Widest acceptable spread on any leg, as a share of its mid.",
    },
    "require_two_sided_market": {
        "type": "bool", "default": True,
        "label": "Require a two-sided market",
        "help": "Refuse legs with no bid or no ask — you cannot price an exit.",
    },
    "min_dte": {
        "type": "int", "default": 0, "min": 0, "max": 365, "unit": "days",
        "label": "Minimum days to expiry",
        "help": "0 allows same-day expiry. Raise it to keep out 0DTE.",
    },
    # Per-rule switches, so a single awkward check can be silenced without
    # giving up the rest.
    "enable_size": {"type": "bool", "default": True, "label": "Rule: size cap"},
    "enable_debit": {"type": "bool", "default": True, "label": "Rule: debit cap"},
    "enable_risk": {"type": "bool", "default": True, "label": "Rule: risk cap"},
    "enable_symbols": {"type": "bool", "default": True, "label": "Rule: symbol lists"},
    "enable_undefined": {"type": "bool", "default": True, "label": "Rule: undefined risk"},
    "enable_liquidity": {"type": "bool", "default": True, "label": "Rule: liquidity"},
    "enable_dte": {"type": "bool", "default": True, "label": "Rule: minimum DTE"},
}

_ctx = None


def _cfg() -> dict:
    """Live settings. Re-read per call so edits apply without a reload."""
    if _ctx is None:
        return {k: v.get("default") for k, v in SCHEMA.items()}
    return _ctx.config()


def _pct_cap(pct: float, equity: float | None, absolute: float | None):
    """Tightest of the percentage cap and the optional absolute ceiling."""
    caps = []
    if equity and pct:
        caps.append(equity * pct / 100.0)
    if absolute:
        caps.append(float(absolute))
    return min(caps) if caps else None


# ------------------------------------------------------------------ rules --

def _limit_size(*, qty, legs, **_):
    c = _cfg()
    if not c["enable_size"]:
        return None
    cap = c["max_contracts_per_order"]
    total = qty * sum(l.get("ratio", 1) for l in legs)
    if cap and total > cap:
        return f"{total} contracts exceeds the {cap}-contract cap."
    return None


def _limit_debit(*, analytics, equity=None, **_):
    c = _cfg()
    if not c["enable_debit"]:
        return None
    cash = analytics.get("net_cash")
    if cash is None or cash <= 0:          # a credit costs nothing to open
        return None
    cap = _pct_cap(c["max_debit_pct_of_equity"], equity, c["max_net_debit_abs"])
    if cap is None:
        return None
    if cash > cap:
        basis = (f"{c['max_debit_pct_of_equity']}% of ${equity:,.0f} equity"
                 if equity else f"${cap:,.0f}")
        return f"net debit ${cash:,.0f} exceeds {basis} = ${cap:,.0f}."
    return None


def _limit_defined_risk(*, analytics, equity=None, **_):
    c = _cfg()
    if not c["enable_risk"]:
        return None
    risk = analytics.get("capital_at_risk")
    if risk is None:
        return None
    cap = _pct_cap(c["max_risk_pct_of_equity"], equity, c["max_defined_risk_abs"])
    if cap is None:
        return None
    if risk > cap:
        basis = (f"{c['max_risk_pct_of_equity']}% of ${equity:,.0f} equity"
                 if equity else f"${cap:,.0f}")
        return f"capital at risk ${risk:,.0f} exceeds {basis} = ${cap:,.0f}."
    return None


def _symbols(*, symbol, **_):
    c = _cfg()
    if not c["enable_symbols"]:
        return None
    sym = symbol.upper()
    block = {s.upper() for s in (c["symbol_blocklist"] or [])}
    if sym in block:
        return f"{sym} is on the symbol blocklist."
    allow = {s.upper() for s in (c["symbol_allowlist"] or [])}
    if allow and sym not in allow:
        return f"{sym} is not on the symbol allowlist ({', '.join(sorted(allow))})."
    return None


def _undefined_risk(*, mode, analytics, strategy, **_):
    c = _cfg()
    if not c["enable_undefined"]:
        return None
    gate = c["block_undefined_risk_live"] if mode == "live" \
        else c["block_undefined_risk_paper"]
    if not gate:
        return None
    if analytics.get("loss_unbounded") or strategy.get("risk") == "undefined":
        return (f"{strategy.get('name')} has undefined risk and this is the "
                f"{mode.upper()} account.")
    return None


def _liquidity(*, legs, **_):
    c = _cfg()
    if not c["enable_liquidity"]:
        return None
    for l in legs:
        bid, ask, mid = l.get("bid"), l.get("ask"), l.get("mid")
        if c["require_two_sided_market"] and (not bid or not ask):
            return f"{l['symbol']} has no two-sided market."
        if mid and bid and ask:
            pct = (ask - bid) / mid * 100
            if pct > c["max_spread_pct_of_mid"]:
                return (f"{l['symbol']} spread is {pct:.0f}% of mid, over the "
                        f"{c['max_spread_pct_of_mid']:.0f}% limit.")
    return None


def _min_dte(*, legs, **_):
    c = _cfg()
    if not c["enable_dte"] or not c["min_dte"]:
        return None
    from datetime import date
    today = date.today()
    for l in legs:
        exp = l.get("expiration")
        if not exp:
            continue
        try:
            dte = (date.fromisoformat(exp) - today).days
        except ValueError:
            continue
        if dte < c["min_dte"]:
            return (f"{l['symbol']} expires in {dte}d, under the "
                    f"{c['min_dte']}d minimum.")
    return None


RULES = (
    ("limit_size", _limit_size),
    ("limit_debit", _limit_debit),
    ("limit_defined_risk", _limit_defined_risk),
    ("symbols", _symbols),
    ("undefined_risk", _undefined_risk),
    ("liquidity", _liquidity),
    ("min_dte", _min_dte),
)


def register(ctx) -> None:
    global _ctx
    _ctx = ctx
    ctx.register_config(SCHEMA)
    for name, fn in RULES:
        ctx.register_risk_rule(fn, name=name)
    ctx.register_panel({"id": "risk-limits", "label": "Risk limits",
                        "configurable": True})
