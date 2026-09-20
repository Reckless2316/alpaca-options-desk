"""Account reads, payoff analytics, and order construction/submission.

Safety model: nothing here places an order unless ``confirm=True`` is passed
explicitly.  ``build_order`` and ``preview`` are pure and never touch the
trading endpoint.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from math import gcd
from functools import reduce
from zoneinfo import ZoneInfo

from alpaca.trading.enums import (
    OrderClass, OrderSide, OrderType, PositionIntent, QueryOrderStatus, TimeInForce,
)
from alpaca.trading.requests import (
    GetOrdersRequest, LimitOrderRequest, MarketOrderRequest, OptionLegRequest,
)

from . import chain as chain_mod
from . import client, gates, plugins, strategies

NY = ZoneInfo("America/New_York")
MULTIPLIER = 100
MAX_AUDIT = 1000


def _audit_path():
    from .gates import STATE_DIR
    return STATE_DIR / "orders.jsonl"


def audit_order(event: str, **fields) -> None:
    """Append-only record of everything that reaches the broker.

    Uvicorn runs quiet, so without this there is no way to attribute an order
    after the fact -- which is exactly the question you ask when one appears
    that you did not expect. Written before the call returns, so a submission
    that errors halfway is still recorded.
    """
    try:
        path = _audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"at": datetime.now(tz=NY).isoformat(), "event": event, **fields}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass                    # auditing must never break the trading path


def order_audit(limit: int = 100) -> list[dict]:
    try:
        path = _audit_path()
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
        out = []
        for ln in reversed(lines):
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out
    except Exception:
        return []


class OrderError(RuntimeError):
    pass


# ---------------------------------------------------------------- reads ----

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def account() -> dict:
    a = client.trading().get_account()
    s = client.settings()
    return {
        "id": str(a.id),
        "account_number": a.account_number,
        "status": str(a.status).split(".")[-1],
        "paper": s.paper,
        "currency": a.currency,
        "cash": _f(a.cash),
        "equity": _f(a.equity),
        "last_equity": _f(a.last_equity),
        "buying_power": _f(a.buying_power),
        "options_buying_power": _f(getattr(a, "options_buying_power", None)),
        "options_trading_level": getattr(a, "options_trading_level", None),
        "portfolio_value": _f(a.portfolio_value),
        "daytrade_count": a.daytrade_count,
        "pattern_day_trader": a.pattern_day_trader,
        "trading_blocked": a.trading_blocked,
        "multiplier": _f(a.multiplier),
        "day_pl": (_f(a.equity) - _f(a.last_equity)) if (_f(a.equity) and _f(a.last_equity)) else None,
    }


def clock() -> dict:
    c = client.trading().get_clock()
    return {
        "is_open": c.is_open,
        "timestamp": c.timestamp.isoformat(),
        "next_open": c.next_open.isoformat(),
        "next_close": c.next_close.isoformat(),
    }


def positions() -> list[dict]:
    out = []
    for p in client.trading().get_all_positions():
        occ = chain_mod.parse_occ(p.symbol)
        out.append({
            "symbol": p.symbol,
            "asset_class": str(p.asset_class).split(".")[-1],
            "qty": _f(p.qty),
            "side": str(p.side).split(".")[-1],
            "avg_entry_price": _f(p.avg_entry_price),
            "current_price": _f(p.current_price),
            "market_value": _f(p.market_value),
            "cost_basis": _f(p.cost_basis),
            "unrealized_pl": _f(p.unrealized_pl),
            "unrealized_plpc": _f(p.unrealized_plpc),
            "is_option": occ is not None,
            "underlying": occ.root if occ else p.symbol,
            "expiration": occ.expiration.isoformat() if occ else None,
            "strike": occ.strike if occ else None,
            "option_type": occ.type if occ else None,
            "dte": (occ.expiration - datetime.now(tz=NY).date()).days if occ else None,
        })
    return sorted(out, key=lambda r: (r["underlying"], r["expiration"] or "", r["strike"] or 0))


def orders(status: str = "all", limit: int = 50) -> list[dict]:
    req = GetOrdersRequest(status=QueryOrderStatus(status), limit=limit, nested=True)
    out = []
    for o in client.trading().get_orders(req):
        legs = [
            {
                "symbol": l.symbol,
                "side": str(l.side).split(".")[-1] if l.side else None,
                "qty": _f(l.qty),
                "ratio_qty": _f(getattr(l, "ratio_qty", None)),
                "status": str(l.status).split(".")[-1] if l.status else None,
                "filled_avg_price": _f(l.filled_avg_price),
            }
            for l in (o.legs or [])
        ]
        # Multi-leg parents carry no symbol of their own; label them from the legs.
        label = o.symbol
        if not label and legs:
            roots = {chain_mod.parse_occ(l["symbol"]).root for l in legs
                     if l["symbol"] and chain_mod.parse_occ(l["symbol"])}
            label = f"{'/'.join(sorted(roots)) or 'MLEG'} ({len(legs)} legs)"
        out.append({
            "id": str(o.id),
            "symbol": label or "—",
            "order_class": str(o.order_class).split(".")[-1] if o.order_class else "simple",
            "side": str(o.side).split(".")[-1] if o.side else None,
            "type": str(o.type).split(".")[-1] if o.type else None,
            "qty": _f(o.qty),
            "filled_qty": _f(o.filled_qty),
            "limit_price": _f(o.limit_price),
            "filled_avg_price": _f(o.filled_avg_price),
            "status": str(o.status).split(".")[-1],
            "submitted_at": o.submitted_at.isoformat() if o.submitted_at else None,
            "cancelable": str(o.status).split(".")[-1].lower() in
                          {"new", "accepted", "pending_new", "partially_filled", "held"},
            "legs": legs,
        })
    return out


# ------------------------------------------------------------ analytics ----

@dataclass
class BuiltLeg:
    symbol: str
    type: str
    side: str
    ratio: int
    strike: float
    expiration: str
    price: float | None = None      # marketable price used for costing
    mid: float | None = None
    bid: float | None = None
    ask: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    iv: float | None = None

    @property
    def sign(self) -> int:
        return 1 if self.side == "buy" else -1

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["sign"] = self.sign
        return d


def build_legs(strategy_id: str, root: str, strikes: list[float], expirations: list[str]) -> list[BuiltLeg]:
    """Turn a strategy id + chosen strikes/expirations into concrete contracts."""
    strat = strategies.get(strategy_id)
    strikes = sorted(float(s) for s in strikes)
    expirations = sorted(expirations)

    if len(strikes) != strat.strikes_needed:
        raise OrderError(
            f"{strat.name} needs {strat.strikes_needed} distinct strike(s), got {len(strikes)}."
        )
    if len(expirations) != strat.expiries_needed:
        raise OrderError(
            f"{strat.name} needs {strat.expiries_needed} expiration(s), got {len(expirations)}."
        )
    if len(set(strikes)) != len(strikes):
        raise OrderError("Strikes must be distinct.")
    if len(set(expirations)) != len(expirations):
        raise OrderError("Expirations must be distinct.")

    ratios = [l.ratio for l in strat.legs]
    if len(ratios) > 1 and reduce(gcd, ratios) != 1:
        raise OrderError("Leg ratios must reduce to lowest terms (GCD of 1).")

    built = []
    for leg in strat.legs:
        exp = date.fromisoformat(expirations[leg.expiry_rank])
        k = strikes[leg.strike_rank]
        built.append(BuiltLeg(
            symbol=chain_mod.build_occ(root, exp, leg.type, k),
            type=leg.type, side=leg.side, ratio=leg.ratio,
            strike=k, expiration=exp.isoformat(),
        ))

    if len({l.symbol for l in built}) != len(built):
        raise OrderError(
            "Two legs resolved to the same contract. Check the strikes and expirations."
        )
    return built


def build_legs_explicit(specs: list[dict]) -> list[BuiltLeg]:
    """Build legs from contracts the user picked directly.

    The preconfigured strategies derive each leg's type from the strategy, which
    is why clicking a put could previously hand you the corresponding call.
    Here the contract IS the input: its OCC symbol carries the type, strike and
    expiration, and the side comes from the click.
    """
    if not specs:
        raise OrderError("No legs selected.")
    if len(specs) > 4:
        raise OrderError("Alpaca supports at most 4 legs per order.")

    built: list[BuiltLeg] = []
    for spec in specs:
        sym = str(spec.get("symbol", "")).strip().upper()
        occ = chain_mod.parse_occ(sym)
        if occ is None:
            raise OrderError(f"'{sym}' is not a valid option symbol.")
        side = str(spec.get("side", "buy")).lower()
        if side not in ("buy", "sell"):
            raise OrderError(f"Leg side must be buy or sell, got '{side}'.")
        try:
            ratio = int(spec.get("ratio", 1) or 1)
        except (TypeError, ValueError):
            raise OrderError(f"Leg ratio for {sym} must be a whole number.") from None
        if ratio < 1:
            raise OrderError(f"Leg ratio for {sym} must be at least 1.")
        built.append(BuiltLeg(symbol=sym, type=occ.type, side=side, ratio=ratio,
                              strike=occ.strike, expiration=occ.expiration.isoformat()))

    if len({l.symbol for l in built}) != len(built):
        raise OrderError("The same contract appears twice. Combine them into one leg.")
    roots = {chain_mod.parse_occ(l.symbol).root for l in built}
    if len(roots) > 1:
        raise OrderError(f"All legs must share an underlying (got {', '.join(sorted(roots))}).")
    if len(built) > 1:
        ratios = [l.ratio for l in built]
        if reduce(gcd, ratios) != 1:
            raise OrderError("Leg ratios must reduce to lowest terms (GCD of 1).")

    return sorted(built, key=lambda l: (l.expiration, l.type, l.strike))


def describe_custom(legs: list[BuiltLeg]) -> dict:
    """A strategy-shaped summary for a hand-built combination.

    The rest of the pipeline expects a strategy dict; rather than pretending a
    custom set matches a named strategy, this reports what is actually true of
    it -- how many legs, and whether the risk is capped.
    """
    n = len(legs)
    naked_call = any(l.side == "sell" and l.type == "call" for l in legs) and not any(
        l.side == "buy" and l.type == "call" and
        l.strike >= max(x.strike for x in legs if x.side == "sell" and x.type == "call")
        for l in legs)
    return {
        "id": "custom", "name": f"Custom ({n} leg{'s' if n != 1 else ''})",
        "group": "Custom", "outlook": "—",
        "net": "—", "risk": "undefined" if naked_call else "defined",
        "description": "Hand-picked contracts.",
        "strikes_needed": n, "expiries_needed": len({l.expiration for l in legs}),
        "legs": [{"type": l.type, "side": l.side, "ratio": l.ratio,
                  "strike_rank": 0, "expiry_rank": 0} for l in legs],
    }


def price_legs(legs: list[BuiltLeg], *, marketable: bool = True) -> list[BuiltLeg]:
    """Attach live quotes. ``marketable`` costs buys at the ask and sells at the bid."""
    quotes = chain_mod.quotes_for([l.symbol for l in legs])
    for l in legs:
        q = quotes.get(l.symbol)
        if not q:
            continue
        l.bid, l.ask, l.mid = q["bid"], q["ask"], q["mid"]
        l.delta, l.gamma, l.theta, l.vega, l.iv = q["delta"], q["gamma"], q["theta"], q["vega"], q["iv"]
        if marketable:
            l.price = q["ask"] if l.side == "buy" else q["bid"]
        if l.price is None:
            l.price = q["mid"]
    return legs


def _intrinsic(leg: BuiltLeg, s: float) -> float:
    return max(0.0, s - leg.strike) if leg.type == "call" else max(0.0, leg.strike - s)


def analyze(legs: list[BuiltLeg], qty: int, spot_price: float) -> dict:
    """Payoff-at-expiration analytics, computed numerically.

    Works for every strategy shape without per-strategy formulas.  Only valid
    when all legs share one expiration -- a calendar's far leg still holds time
    value at the near leg's expiry, so we flag those instead of lying.
    """
    single_expiry = len({l.expiration for l in legs}) == 1
    priced = all(l.price is not None for l in legs)
    if not priced:
        return {"valid": False, "reason": "Live quotes unavailable for one or more legs."}

    net = sum(l.sign * l.ratio * l.price for l in legs)     # >0 = net debit
    net_cash = net * MULTIPLIER * qty

    greeks = {}
    for g in ("delta", "gamma", "theta", "vega"):
        vals = [getattr(l, g) for l in legs]
        greeks[g] = (round(sum(l.sign * l.ratio * getattr(l, g) for l in legs) * qty, 4)
                     if all(v is not None for v in vals) else None)

    result = {
        "valid": single_expiry,
        "reason": None if single_expiry
                  else "Multiple expirations: payoff at expiry is undefined while the "
                       "later leg still carries time value. Net cost and greeks are exact.",
        "net_per_spread": round(net, 4),
        "net_cash": round(net_cash, 2),
        "direction": "debit" if net > 0 else "credit",
        "greeks": greeks,
        "strikes": sorted({l.strike for l in legs}),
    }

    if not single_expiry:
        return result

    def payoff(s: float) -> float:
        return (sum(l.sign * l.ratio * _intrinsic(l, s) for l in legs) - net) * MULTIPLIER * qty

    hi = max(spot_price * 2.5, max(l.strike for l in legs) * 1.6, spot_price + 50)
    steps = 4000
    grid = [hi * i / steps for i in range(steps + 1)]
    # Ensure every kink is sampled exactly.
    grid = sorted(set(grid) | {l.strike for l in legs})
    pts = [(s, payoff(s)) for s in grid]

    max_profit = max(p for _, p in pts)
    max_loss = min(p for _, p in pts)

    # Only the upside can run to infinity; S is floored at 0.
    tail = payoff(hi * 2) - payoff(hi)
    profit_unbounded = tail > 1e-6
    loss_unbounded = tail < -1e-6

    breakevens = []
    for (s0, p0), (s1, p1) in zip(pts, pts[1:]):
        if p0 == 0:
            breakevens.append(s0)
        elif (p0 < 0 < p1) or (p1 < 0 < p0):
            breakevens.append(s0 + (s1 - s0) * (-p0) / (p1 - p0))
    breakevens = sorted({round(b, 2) for b in breakevens})

    risk = None if loss_unbounded else abs(min(0.0, max_loss))
    reward = None if profit_unbounded else max(0.0, max_profit)

    result.update({
        "max_profit": None if profit_unbounded else round(max_profit, 2),
        "max_loss": None if loss_unbounded else round(max_loss, 2),
        "profit_unbounded": profit_unbounded,
        "loss_unbounded": loss_unbounded,
        "breakevens": breakevens,
        "risk_reward": round(reward / risk, 2) if (risk and reward) else None,
        "capital_at_risk": round(risk, 2) if risk is not None else None,
        "payoff_curve": [
            {"s": round(s, 2), "pl": round(payoff(s), 2)}
            for s in _curve_grid(legs, spot_price, hi)
        ],
    })
    return result


def _curve_grid(legs, spot_price, hi) -> list[float]:
    """A compact price grid for plotting: dense near the strikes, sparse outside.

    The window scales with the strategy's own strike span rather than with spot,
    so a 3-point-wide condor on a $760 underlying fills the plot instead of
    collapsing into a spike.
    """
    ks = sorted({l.strike for l in legs})
    span = ks[-1] - ks[0]
    centre = (min(ks[0], spot_price) + max(ks[-1], spot_price)) / 2
    half = max(span * 1.4, spot_price * 0.04, 1.0)
    lo, top = max(0.0, centre - half), centre + half
    pts = {lo, top, spot_price, *ks}
    for i in range(161):
        pts.add(lo + (top - lo) * i / 160)
    for k in ks:                       # sample just either side of each kink
        pts.update({k - 0.01, k + 0.01})
    return sorted(p for p in pts if p >= 0)


def preview(strategy_id: str, root: str, strikes: list[float],
            expirations: list[str], qty: int = 1,
            explicit_legs: list[dict] | None = None) -> dict:
    if explicit_legs:
        legs = price_legs(build_legs_explicit(explicit_legs))
        strat_dict = describe_custom(legs)
        root = chain_mod.parse_occ(legs[0].symbol).root
        strat = None
    else:
        strat = strategies.get(strategy_id)
        strat_dict = strat.to_dict()
        legs = price_legs(build_legs(strategy_id, root, strikes, expirations))
    px = chain_mod.spot(root)
    an = analyze(legs, qty, px["price"])

    warnings = []
    if strat_dict["risk"] == "undefined":
        warnings.append(
            f"{strat_dict['name']} carries undefined risk. Losses are not capped "
            f"by the position itself."
        )
    if len(legs) > 1 and any(l.side == "sell" for l in legs) and strat_dict["risk"] == "undefined":
        warnings.append(
            "Alpaca rejects multi-leg orders containing uncovered short legs. "
            "This may need to be submitted as separate single-leg orders."
        )
    for l in legs:
        if l.bid in (None, 0) or l.ask in (None, 0):
            warnings.append(f"{l.symbol} has no two-sided market — fills may be poor.")
        elif l.mid and (l.ask - l.bid) / l.mid > 0.25:
            warnings.append(f"{l.symbol} spread is {(l.ask - l.bid) / l.mid * 100:.0f}% of mid — illiquid.")
    if not clock()["is_open"]:
        warnings.append("Market is closed — an order sent now is queued as a "
                        "marketable limit and executes at the next open. "
                        "(Alpaca refuses options market orders outside hours.)")

    return {
        "strategy": strat_dict,
        "underlying": px,
        "qty": qty,
        "legs": [l.to_dict() for l in legs],
        "analytics": an,
        "warnings": warnings,
    }


# --------------------------------------------------------------- submit ----

_INTENT = {
    ("buy", "open"): PositionIntent.BUY_TO_OPEN,
    ("sell", "open"): PositionIntent.SELL_TO_OPEN,
    ("buy", "close"): PositionIntent.BUY_TO_CLOSE,
    ("sell", "close"): PositionIntent.SELL_TO_CLOSE,
}


def build_order(legs: list[BuiltLeg], qty: int, *, order_type: str = "limit",
                limit_price: float | None = None, tif: str = "day", intent: str = "open"):
    """Construct the request object. Pure -- submits nothing."""
    if qty < 1:
        raise OrderError("Quantity must be at least 1.")
    tif_enum = TimeInForce(tif)

    if order_type == "limit" and limit_price is None:
        raise OrderError("A limit order needs a limit price.")
    # Alpaca takes the net price as a positive magnitude for both debits and credits.
    lp = round(abs(limit_price), 2) if limit_price is not None else None

    if len(legs) == 1:
        leg = legs[0]
        common = dict(symbol=leg.symbol, qty=qty * leg.ratio,
                      side=OrderSide(leg.side), time_in_force=tif_enum,
                      position_intent=_INTENT[(leg.side, intent)])
        if order_type == "market":
            return MarketOrderRequest(type=OrderType.MARKET, **common)
        return LimitOrderRequest(type=OrderType.LIMIT, limit_price=lp, **common)

    if len(legs) > 4:
        raise OrderError("Alpaca supports at most 4 legs per multi-leg order.")

    order_legs = [
        OptionLegRequest(symbol=l.symbol, ratio_qty=l.ratio, side=OrderSide(l.side),
                         position_intent=_INTENT[(l.side, intent)])
        for l in legs
    ]
    common = dict(qty=qty, order_class=OrderClass.MLEG, legs=order_legs, time_in_force=tif_enum)
    if order_type == "market":
        return MarketOrderRequest(type=OrderType.MARKET, **common)
    return LimitOrderRequest(type=OrderType.LIMIT, limit_price=lp, **common)


def current_mode() -> str:
    return "paper" if client.settings().paper else "live"


class RiskVeto(OrderError):
    """A plugin risk rule refused the order."""


def submit(request, *, confirm: bool = False, intent: str = "open",
           source: str = "gui", risk_context: dict | None = None) -> dict:
    """Send the order.

    Two independent things must hold: the caller passed ``confirm``, and the
    trading gate for this account mode is open. The gate is checked here, at
    the single chokepoint every order path funnels through, rather than at each
    caller -- a caller that forgets is then blocked by default, not permitted
    by default.
    """
    if not confirm:
        raise OrderError("Refusing to submit: confirm flag was not set.")

    mode = current_mode()
    decision = gates.check(mode, intent=intent)
    if not decision.allowed:
        audit_order("blocked_by_gate", source=source, mode=mode, intent=intent,
                    reason=decision.reason,
                    symbol=getattr(request, "symbol", None))
        raise gates.GateError(f"[{mode.upper()}] {decision.reason}")

    # Plugin risk rules run only on opening trades: a rule must never be able to
    # trap you in a position you are trying to exit.
    reg = plugins.registry()
    if intent == "open" and risk_context:
        vetoes = reg.check_risk(mode=mode, source=source, **risk_context)
        if vetoes:
            audit_order("blocked_by_risk", source=source, mode=mode,
                        symbol=risk_context.get("symbol"),
                        qty=risk_context.get("qty"),
                        vetoes=[f"{v.rule}: {v.message}" for v in vetoes])
            reg.fire("on_order_rejected", mode=mode, source=source,
                     vetoes=[v.__dict__ for v in vetoes], **risk_context)
            raise RiskVeto("Blocked by risk rules: " +
                           " | ".join(f"{v.rule}: {v.message}" for v in vetoes))

    audit_order("submit", source=source, mode=mode, intent=intent,
                symbol=getattr(request, "symbol", None),
                qty=float(getattr(request, "qty", 0) or 0),
                order_class=str(getattr(request, "order_class", "simple")),
                limit_price=_f(getattr(request, "limit_price", None)),
                legs=[getattr(l, "symbol", None) for l in (getattr(request, "legs", None) or [])])
    o = client.trading().submit_order(request)
    audit_order("submitted", source=source, order_id=str(o.id),
                status=str(o.status).split(".")[-1])
    reg.fire("on_order_submitted", mode=mode, source=source, order_id=str(o.id))
    return {
        "id": str(o.id),
        "status": str(o.status).split(".")[-1],
        "symbol": o.symbol,
        "qty": _f(o.qty),
        "order_class": str(o.order_class).split(".")[-1] if o.order_class else "simple",
        "limit_price": _f(o.limit_price),
        "submitted_at": o.submitted_at.isoformat() if o.submitted_at else None,
        "legs": [{"symbol": l.symbol, "side": str(l.side).split(".")[-1],
                  "qty": _f(l.qty)} for l in (o.legs or [])],
    }


def cancel(order_id: str) -> dict:
    audit_order("cancel", order_id=order_id)
    client.trading().cancel_order_by_id(order_id)
    return {"cancelled": order_id}


def cancel_all() -> dict:
    res = client.trading().cancel_orders()
    return {"cancelled": [str(getattr(r, "id", r)) for r in (res or [])]}


def close_position(symbol: str, *, confirm: bool = False, source: str = "gui") -> dict:
    """Close one position.

    Alpaca's close_position sends a MARKET order, which it then refuses for
    options outside RTH. So when the market is shut and the position is an
    option, we place a marketable limit to exit instead -- otherwise "close
    this" simply fails every evening and all weekend.
    """
    if not confirm:
        raise OrderError("Refusing to close: confirm flag was not set.")
    gates.check(current_mode(), intent="close").raise_if_blocked()
    audit_order("close_position", source=source, symbol=symbol, mode=current_mode())

    occ = chain_mod.parse_occ(symbol)
    if occ is not None and not clock()["is_open"]:
        pos = next((p for p in positions() if p["symbol"] == symbol), None)
        if pos is None:
            raise OrderError(f"No open position in {symbol}.")
        qty = abs(pos["qty"])
        closing_side = "sell" if pos["qty"] > 0 else "buy"
        q = chain_mod.quotes_for([symbol]).get(symbol) or {}
        px = q.get("bid") if closing_side == "sell" else q.get("ask")
        px = px or q.get("mid")
        if not px:
            raise OrderError(
                f"{symbol} has no quote right now, so it cannot be priced for a "
                f"queued exit. Close it once the market opens.")
        # shade toward the book so it fills into the open
        px = round(px * (0.95 if closing_side == "sell" else 1.05), 2) or 0.01
        leg = BuiltLeg(symbol=symbol, type=occ.type, side=closing_side, ratio=1,
                       strike=occ.strike, expiration=occ.expiration.isoformat(),
                       price=px)
        req = build_order([leg], int(qty), order_type="limit",
                          limit_price=px, tif="day", intent="close")
        res = submit(req, confirm=True, intent="close", source=source)
        res["queued_for_next_open"] = True
        res["intent"] = "close"
        return res

    o = client.trading().close_position(symbol)
    return {"id": str(o.id), "symbol": o.symbol, "status": str(o.status).split(".")[-1]}


def flatten(*, confirm: bool = False, cancel_orders: bool = True) -> dict:
    """Close every open position. Built for the 'Flatten All' button; never
    runs on its own -- the caller must pass confirm=True."""
    if not confirm:
        return {"dry_run": True, "would_close": positions(),
                "note": "Pass confirm=true to actually submit closing orders."}
    gates.check(current_mode(), intent="close").raise_if_blocked()
    audit_order("flatten", source="api", mode=current_mode(),
                positions=[p["symbol"] for p in positions()])
    res = client.trading().close_all_positions(cancel_orders=cancel_orders)
    return {"dry_run": False, "closed": [
        {"symbol": getattr(r, "symbol", None), "status": getattr(r, "status", None)} for r in (res or [])
    ]}
