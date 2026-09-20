"""Agent-facing tools for the Alpaca Options Desk.

Authority model: the agent may design freely and place orders, but *placing*
is enforced by the desk's trading gates, not by anything here. Paper needs one
gate; live needs two independent gates that expire. The agent cannot open a
gate -- ``trade_gate`` only closes them. Arming is a human act at the GUI or
the CLI, by design.

``trade_kill`` is intentionally available to the agent with no guard: an agent
that notices something wrong should be able to stop trading instantly. Every
path here that changes state moves in the safe direction except ``trade_place``.
"""
from __future__ import annotations

import json

import desk_bridge as desk   # aliased at import time by __init__


def _fmt(obj) -> str:
    return json.dumps(obj, indent=2, default=str)


def _err(e: Exception) -> str:
    return f"error: {e}"


def _str(d):  return {"type": "string", "description": d}
def _int(d):  return {"type": "integer", "description": d}
def _num(d):  return {"type": "number", "description": d}


def _schema(name, description, props, required=None):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props,
                           "required": required or []}}


# ------------------------------------------------------------------ read ---

def trade_status(**_):
    """Account, market clock and gate state in one call."""
    try:
        a, c, g = desk.account(), desk.clock(), desk.gates()
        return _fmt({
            "mode": g["mode"], "account_status": a["status"],
            "equity": a["equity"], "cash": a["cash"],
            "options_buying_power": a["options_buying_power"],
            "options_level": a["options_trading_level"],
            "day_pl": a["day_pl"],
            "market_open": c["is_open"], "next_open": c["next_open"],
            "gates": {"paper_open": g["paper_ok"], "live_armed": g["live"],
                      "live_gate_1": g["live_a"]["why"], "live_gate_2": g["live_b"]["why"],
                      "can_place_now": g["paper_ok"] if g["mode"] == "paper" else g["live"]},
        })
    except Exception as e:
        return _err(e)


def trade_chain(symbol: str = "", expiration: str = "", strikes: int = 10, **_):
    if not symbol:
        return "error: symbol is required"
    try:
        if not expiration:
            exps = desk.expirations(symbol)
            if not exps:
                return f"error: no option expirations for {symbol}"
            return _fmt({"symbol": symbol.upper(), "note": "no expiration given — pick one",
                         "expirations": exps[:20]})
        c = desk.chain(symbol, expiration, strikes)
        rows = [{"strike": r["strike"], "atm": r["is_atm"],
                 "call": {k: (r["call"] or {}).get(k) for k in ("bid", "ask", "mid", "delta", "iv")},
                 "put": {k: (r["put"] or {}).get(k) for k in ("bid", "ask", "mid", "delta", "iv")}}
                for r in c["rows"]]
        return _fmt({"symbol": c["symbol"], "expiration": c["expiration"], "dte": c["dte"],
                     "underlying": c["underlying"]["price"], "atm_strike": c["atm_strike"],
                     "rows": rows})
    except Exception as e:
        return _err(e)


def trade_strategies(**_):
    try:
        cat = desk.strategies()
        return _fmt([{"id": s["id"], "name": s["name"], "group": s["group"],
                      "outlook": s["outlook"], "net": s["net"], "risk": s["risk"],
                      "strikes_needed": s["strikes_needed"],
                      "expiries_needed": s["expiries_needed"]} for s in cat])
    except Exception as e:
        return _err(e)


def trade_positions(**_):
    try:
        p = desk.positions()
        if not p:
            return "No open positions."
        return _fmt([{k: r[k] for k in ("symbol", "qty", "avg_entry_price", "current_price",
                                        "market_value", "unrealized_pl", "dte")} for r in p])
    except Exception as e:
        return _err(e)


def trade_orders(status: str = "all", limit: int = 15, **_):
    try:
        return _fmt(desk.orders(status, limit))
    except Exception as e:
        return _err(e)


# --------------------------------------------------------------- design ----

def trade_preview(strategy: str = "", symbol: str = "", strikes=None,
                  expirations=None, qty: int = 1, **_):
    """Price and analyse a structure. Places nothing."""
    if not strategy or not symbol or not strikes or not expirations:
        return "error: strategy, symbol, strikes and expirations are all required"
    try:
        if isinstance(strikes, str):
            strikes = [float(x) for x in strikes.replace(",", " ").split()]
        if isinstance(expirations, str):
            expirations = [x for x in expirations.replace(",", " ").split()]
        p = desk.preview(strategy, symbol, [float(s) for s in strikes],
                         list(expirations), int(qty))
        a = p["analytics"]
        return _fmt({
            "strategy": p["strategy"]["name"], "qty": p["qty"],
            "underlying": p["underlying"]["price"],
            "legs": [{"side": l["side"], "ratio": l["ratio"], "symbol": l["symbol"],
                      "price": l["price"], "bid": l["bid"], "ask": l["ask"],
                      "delta": l["delta"]} for l in p["legs"]],
            "net_per_spread": a["net_per_spread"], "direction": a["direction"],
            "net_cash": a["net_cash"],
            "max_profit": "unlimited" if a.get("profit_unbounded") else a.get("max_profit"),
            "max_loss": "UNLIMITED" if a.get("loss_unbounded") else a.get("max_loss"),
            "breakevens": a.get("breakevens"), "capital_at_risk": a.get("capital_at_risk"),
            "greeks": a["greeks"],
            "analytics_valid": a["valid"], "note": a.get("reason"),
            "warnings": p["warnings"],
        })
    except Exception as e:
        return _err(e)


# ---------------------------------------------------------------- place ----

def trade_place(strategy: str = "", symbol: str = "", strikes=None, expirations=None,
                qty: int = 1, limit_price: float = None, order_type: str = "limit",
                tif: str = "day", **_):
    """Submit an order. The desk's gates decide whether it goes out."""
    if not strategy or not symbol or not strikes or not expirations:
        return "error: strategy, symbol, strikes and expirations are all required"
    try:
        if isinstance(strikes, str):
            strikes = [float(x) for x in strikes.replace(",", " ").split()]
        if isinstance(expirations, str):
            expirations = [x for x in expirations.replace(",", " ").split()]

        g = desk.gates()
        allowed = g["paper_ok"] if g["mode"] == "paper" else g["live"]
        if not allowed:
            return (f"BLOCKED — the {g['mode'].upper()} trading gate is shut.\n"
                    f"  paper: {g['paper']['why']}\n"
                    f"  live gate 1: {g['live_a']['why']}\n"
                    f"  live gate 2: {g['live_b']['why']}\n"
                    f"Gates can only be opened by a human, at the desk GUI Safety tab "
                    f"or with `hermes trade.ai gate open <gate>`. Tell the user what you "
                    f"wanted to place and ask them to arm it.")

        r = desk.place(strategy, symbol, [float(s) for s in strikes], list(expirations),
                       int(qty), order_type, limit_price, tif, "open", "hermes")
        return _fmt({"submitted": True, "order_id": r["id"], "status": r["status"],
                     "mode": g["mode"], "qty": r["qty"], "limit_price": r["limit_price"]})
    except Exception as e:
        return _err(e)


def trade_close(symbol: str = "", confirm: bool = False, **_):
    if not symbol:
        return "error: symbol is required"
    if not confirm:
        return f"Refusing without confirm=true. This would market-close {symbol}."
    try:
        return _fmt(desk.close_position(symbol, confirm=True))
    except Exception as e:
        return _err(e)


def trade_flatten(confirm: bool = False, **_):
    try:
        r = desk.flatten(confirm=bool(confirm))
        if not confirm:
            return _fmt({"dry_run": True, "would_close": r["would_close"],
                         "note": "Call again with confirm=true to actually close these."})
        return _fmt(r)
    except Exception as e:
        return _err(e)


# ----------------------------------------------------------------- gates ---

def trade_kill(reason: str = "requested by agent", **_):
    """Shut both live gates and cancel working orders. Always available."""
    try:
        return _fmt(desk.kill(reason=reason, source="hermes"))
    except Exception as e:
        return _err(e)


def trade_gate(action: str = "status", gate: str = "", **_):
    """Read gate state, or CLOSE a gate. Opening is not available to the agent."""
    try:
        if action == "status":
            return _fmt(desk.gates())
        if action == "audit":
            return _fmt(desk.gate_audit())
        if action == "close":
            if gate not in ("paper", "live_a", "live_b"):
                return "error: gate must be paper, live_a or live_b"
            return _fmt(desk.gate_close(gate))
        if action == "open":
            return ("Not permitted. Gates are armed by a human only — the desk GUI "
                    "Safety tab, or `hermes trade.ai gate open <gate>` in a terminal.")
        return f"error: unknown action '{action}'"
    except Exception as e:
        return _err(e)


# ------------------------------------------------------------ analytics ---

def trade_score(strategy: str = "", symbol: str = "", strikes=None,
                expirations=None, qty: int = 1, **_):
    """Full viability scorecard: POP, EV, ROC, theta yield, IV/HV, liquidity."""
    if not strategy or not symbol or not strikes or not expirations:
        return "error: strategy, symbol, strikes and expirations are all required"
    try:
        if isinstance(strikes, str):
            strikes = [float(x) for x in strikes.replace(",", " ").split()]
        if isinstance(expirations, str):
            expirations = [x for x in expirations.replace(",", " ").split()]
        m = desk.score(strategy, symbol, [float(s) for s in strikes],
                       list(expirations), int(qty))
        p = m.get("probability") or {}
        v = m.get("volatility") or {}
        return _fmt({
            "symbol": m["symbol"], "spot": m["spot"], "dte": m["dte"], "qty": m["qty"],
            "net_cash": m["net_cash"], "direction": m["direction"],
            "max_profit": "unlimited" if m.get("profit_unbounded") else m.get("max_profit"),
            "max_loss": "UNLIMITED" if m.get("loss_unbounded") else m.get("max_loss"),
            "capital_at_risk": m.get("capital_at_risk"),
            "probability_of_profit_pct": p.get("pop"),
            "p50_at_expiry_pct": p.get("p50"),
            "prob_max_profit_pct": p.get("prob_max_profit"),
            "prob_max_loss_pct": p.get("prob_max_loss"),
            "expected_value": p.get("expected_value"),
            "ev_pct_of_risk": m.get("ev_pct_of_risk"),
            "expected_move_1sd": p.get("expected_move_1sd"),
            "return_on_capital_pct": m.get("return_on_capital_pct"),
            "annualised_roc_pct": m.get("annualised_roc_pct"),
            "theta_yield_pct_per_day": m.get("theta_yield_pct_per_day"),
            "risk_pct_of_equity": m.get("risk_pct_of_equity"),
            "greeks": m.get("greeks"), "dollar_greeks": m.get("dollar_greeks"),
            "breakevens": m.get("breakeven_detail"),
            "iv_avg": v.get("iv"), "hv_20": v.get("hv_20"),
            "iv_hv_ratio": v.get("iv_hv_ratio"), "vol_verdict": v.get("verdict"),
            "liquidity": m.get("liquidity"),
            "verdict": m.get("verdict"),
            "model_note": ("Probabilities are lognormal-model estimates at expiry from live "
                           "IV, not forecasts. P50 is finishing at >=50% of max profit, not "
                           "touching it earlier."),
            "warnings": m.get("warnings"),
        })
    except Exception as e:
        return _err(e)


def trade_portfolio(period: str = "1M", **_):
    """Performance: P&L split, win rate, profit factor, drawdown, greeks."""
    try:
        p = desk.portfolio(period)
        c, o, cv = p["closed"], p["open"], p["curve"]
        return _fmt({
            "account": p["account"],
            "open": o,
            "closed": {k: c.get(k) for k in (
                "count", "wins", "losses", "win_rate_pct", "realised_pl",
                "profit_factor", "expectancy", "avg_win", "avg_loss",
                "payoff_ratio", "best_win", "worst_loss", "max_realised_drawdown",
                "avg_hold_days")},
            "combined": p["combined"],
            "curve": {k: cv.get(k) for k in (
                "total_pl", "total_return_pct", "max_drawdown", "max_drawdown_pct",
                "current_drawdown", "current_drawdown_pct", "sharpe", "sortino",
                "annualised_vol_pct", "best_day_pct", "worst_day_pct", "days")},
            "greeks": (p.get("greeks") or {}).get("dollar_greeks"),
            "concentration": p.get("concentration"),
        })
    except Exception as e:
        return _err(e)


def trade_trades(limit: int = 25, **_):
    """Closed round trips, reconstructed FIFO from the fill history."""
    try:
        rt = desk.trades(300)
        return _fmt({"stats": rt["stats"], "trades": rt["trades"][:int(limit)]})
    except Exception as e:
        return _err(e)


def trade_symbols(q: str = "", limit: int = 12, **_):
    """Search tradable option-enabled tickers by symbol or company name."""
    try:
        return _fmt(desk.symbols(q, limit))
    except Exception as e:
        return _err(e)


TOOLS = [
    ("trade_status", _schema("trade_status",
        "Alpaca account balances, market clock, and whether the trading gates currently "
        "permit an order. Call this first — it tells you if placing is even possible.",
        {}), trade_status, "📊"),
    ("trade_chain", _schema("trade_chain",
        "Option chain for a symbol with bid/ask/mid, delta and IV per strike. Omit "
        "expiration to list the available expirations first.",
        {"symbol": _str("Underlying ticker, e.g. SPY"),
         "expiration": _str("YYYY-MM-DD. Omit to list expirations."),
         "strikes": _int("Strikes either side of the money (default 10).")},
        ["symbol"]), trade_chain, "⛓"),
    ("trade_strategies", _schema("trade_strategies",
        "List the 30 preconfigured option strategies with how many strikes and "
        "expirations each needs.", {}), trade_strategies, "📐"),
    ("trade_preview", _schema("trade_preview",
        "Price and analyse a multi-leg structure WITHOUT placing it: net debit/credit, "
        "max profit, max loss, breakevens, net greeks and liquidity warnings. Legs are "
        "costed marketably (buy at ask, sell at bid). Always preview before placing.",
        {"strategy": _str("Strategy id from trade_strategies, e.g. iron_condor"),
         "symbol": _str("Underlying ticker"),
         "strikes": {"type": "array", "items": {"type": "number"},
                     "description": "Strikes, ascending. Count must match the strategy."},
         "expirations": {"type": "array", "items": {"type": "string"},
                         "description": "YYYY-MM-DD dates; most strategies take one."},
         "qty": _int("Number of spreads (default 1).")},
        ["strategy", "symbol", "strikes", "expirations"]), trade_preview, "🔍"),
    ("trade_place", _schema("trade_place",
        "Submit a real order to Alpaca. Subject to the desk's trading gates, which you "
        "cannot open — if they are shut this returns BLOCKED and you must ask the user "
        "to arm them. Preview first and tell the user the max loss before calling this.",
        {"strategy": _str("Strategy id"), "symbol": _str("Underlying ticker"),
         "strikes": {"type": "array", "items": {"type": "number"}, "description": "Strikes ascending."},
         "expirations": {"type": "array", "items": {"type": "string"}, "description": "YYYY-MM-DD."},
         "qty": _int("Number of spreads (default 1)."),
         "limit_price": _num("Net limit price as a positive number, for both debits and credits."),
         "order_type": _str("limit (default) or market."),
         "tif": _str("day (default) or gtc.")},
        ["strategy", "symbol", "strikes", "expirations"]), trade_place, "🛒"),
    ("trade_positions", _schema("trade_positions",
        "Open positions with quantity, cost, mark, unrealised P/L and days to expiry.",
        {}), trade_positions, "📦"),
    ("trade_orders", _schema("trade_orders",
        "Recent orders and their fill status.",
        {"status": _str("all, open or closed."), "limit": _int("How many (default 15).")}),
     trade_orders, "🧾"),
    ("trade_close", _schema("trade_close",
        "Market-close one position. Allowed even when the gates are shut.",
        {"symbol": _str("Exact position symbol."),
         "confirm": {"type": "boolean", "description": "Must be true to actually send."}},
        ["symbol"]), trade_close, "✂"),
    ("trade_flatten", _schema("trade_flatten",
        "Close every open position. Without confirm=true this is a dry run listing what "
        "would close — always dry-run first and show the user.",
        {"confirm": {"type": "boolean", "description": "true actually closes everything."}}),
     trade_flatten, "🧹"),
    ("trade_kill", _schema("trade_kill",
        "EMERGENCY STOP. Shuts both live gates and cancels working orders. Use this "
        "immediately if something looks wrong — it is always safe to call.",
        {"reason": _str("Why you are stopping trading.")}), trade_kill, "🛑"),
    ("trade_gate", _schema("trade_gate",
        "Inspect or CLOSE the trading gates. You may close but never open them.",
        {"action": _str("status (default), audit, or close."),
         "gate": _str("paper, live_a or live_b — required for close.")}), trade_gate, "🚦"),
    ("trade_score", _schema("trade_score",
        "Viability scorecard for a proposed structure: probability of profit, expected "
        "value, return on capital, theta yield, breakeven distance in sigmas, IV vs "
        "realised vol, and a liquidity grade. Use this to compare candidate trades "
        "before choosing one. Places nothing.",
        {"strategy": _str("Strategy id"), "symbol": _str("Underlying ticker"),
         "strikes": {"type": "array", "items": {"type": "number"}, "description": "Strikes ascending."},
         "expirations": {"type": "array", "items": {"type": "string"}, "description": "YYYY-MM-DD."},
         "qty": _int("Number of spreads (default 1).")},
        ["strategy", "symbol", "strikes", "expirations"]), trade_score, "🎯"),
    ("trade_portfolio", _schema("trade_portfolio",
        "Account performance: realised vs unrealised P&L, win rate, profit factor, "
        "expectancy, best win, worst loss, max drawdown, Sharpe, net greeks and "
        "concentration by underlying.",
        {"period": _str("1W, 1M, 3M or 1Y (default 1M).")}), trade_portfolio, "📈"),
    ("trade_trades", _schema("trade_trades",
        "Closed round trips with entry, exit, P&L and hold time, reconstructed FIFO "
        "from the fill history.",
        {"limit": _int("How many recent trades (default 25).")}), trade_trades, "📒"),
    ("trade_symbols", _schema("trade_symbols",
        "Search tradable, option-enabled tickers by symbol or company name.",
        {"q": _str("Query, e.g. 'nvid' or 'SPY'."), "limit": _int("Max results.")}),
     trade_symbols, "🔎"),
]


def _adapt(fn):
    """Bridge the registry's calling convention to our handlers.

    ``ToolRegistry.dispatch`` calls ``handler(args, **kwargs)`` -- the tool
    arguments arrive as ONE positional dict, not as keywords. Our handlers are
    written with named parameters because that keeps them readable and
    directly testable, so the unpacking happens here instead of in fifteen
    function signatures.

    Anything unexpected (None, a non-dict, extra host kwargs) is tolerated:
    a dispatcher-shape surprise should surface as a tool message, never as a
    TypeError that looks like the desk is broken.
    """
    import functools

    @functools.wraps(fn)
    def handler(args=None, **kwargs):
        params = dict(args) if isinstance(args, dict) else {}
        for k, v in kwargs.items():
            params.setdefault(k, v)
        try:
            return fn(**params)
        except TypeError as e:
            return f"error: bad arguments for {fn.__name__}: {e}"

    return handler


def register_tools(ctx) -> None:
    for name, schema, handler, emoji in TOOLS:
        ctx.register_tool(name=name, toolset="trade_ai", schema=schema,
                          handler=_adapt(handler), emoji=emoji)
