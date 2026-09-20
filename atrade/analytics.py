"""Trade-viability and portfolio-performance analytics.

Two halves:

* **Structure metrics** — everything you would want before placing a trade:
  probability of profit, expected value, return on capital, theta yield,
  breakeven distance in standard deviations, IV vs realised vol, liquidity.
  These are computed numerically from the payoff function, so they are correct
  for any leg combination rather than only the shapes we hard-coded.

* **Portfolio metrics** — equity curve, drawdown, realised/unrealised split,
  win rate, profit factor, expectancy, best win, worst loss, and net greeks.
  Closed trades are reconstructed FIFO from the fill history, because the
  broker reports fills, not round trips.

Honesty rules followed throughout:
  - Probabilities come from a lognormal model under a risk-neutral drift. That
    is a *model*, not a forecast; every such field is suffixed or documented as
    a model output.
  - "P50" here is the probability of finishing at >= 50% of max profit **at
    expiry**, not the probability of *touching* it earlier. Those differ, and
    conflating them flatters credit strategies.
  - Anything we cannot compute returns ``None`` rather than a plausible zero.
"""
from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import chain as chain_mod
from . import client

NY = ZoneInfo("America/New_York")
MULT = 100
RISK_FREE = 0.04            # short-rate used for the risk-neutral drift
TRADING_DAYS = 252


# ======================================================================== #
# probability model                                                        #
# ======================================================================== #

def _lognormal_pdf(x: float, s0: float, sigma: float, t: float, r: float = RISK_FREE) -> float:
    if x <= 0 or sigma <= 0 or t <= 0:
        return 0.0
    s = sigma * math.sqrt(t)
    m = math.log(s0) + (r - 0.5 * sigma * sigma) * t
    z = (math.log(x) - m) / s
    return math.exp(-0.5 * z * z) / (x * s * math.sqrt(2 * math.pi))


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def prob_above(barrier: float, s0: float, sigma: float, t: float, r: float = RISK_FREE) -> float:
    """P(S_T > barrier) under the lognormal model."""
    if barrier <= 0:
        return 1.0
    if sigma <= 0 or t <= 0:
        return 1.0 if s0 > barrier else 0.0
    s = sigma * math.sqrt(t)
    m = math.log(s0) + (r - 0.5 * sigma * sigma) * t
    return 1.0 - _norm_cdf((math.log(barrier) - m) / s)


def prob_touch(barrier: float, s0: float, sigma: float, t: float) -> float | None:
    """Probability the underlying *touches* a barrier before expiry.

    Reflection-principle approximation for driftless GBM: roughly twice the
    terminal probability of finishing beyond it, capped at 1. Used for
    breakevens, where "did it ever trade through" matters more than where it
    closed.
    """
    if sigma <= 0 or t <= 0 or s0 <= 0 or barrier <= 0:
        return None
    p_end = prob_above(barrier, s0, sigma, t, r=0.0) if barrier > s0 \
        else 1.0 - prob_above(barrier, s0, sigma, t, r=0.0)
    return min(1.0, 2.0 * p_end)


def _payoff_fn(legs: list[dict], net: float, qty: int):
    def payoff(s: float) -> float:
        total = 0.0
        for l in legs:
            sign = 1 if l["side"] == "buy" else -1
            intr = max(0.0, s - l["strike"]) if l["type"] == "call" else max(0.0, l["strike"] - s)
            total += sign * l["ratio"] * intr
        return (total - net) * MULT * qty
    return payoff


def structure_probabilities(legs: list[dict], net: float, qty: int, spot: float,
                            sigma: float, dte: float,
                            max_profit: float | None, max_loss: float | None) -> dict:
    """Integrate the payoff against the terminal distribution."""
    t = max(dte, 0.5) / 365.0
    if sigma <= 0 or spot <= 0:
        return {"model": None, "note": "no usable implied volatility for this structure"}

    payoff = _payoff_fn(legs, net, qty)

    # Integrate over +-6 sigma in log space; that covers the tails to ~1e-9.
    s = sigma * math.sqrt(t)
    lo = max(0.01, spot * math.exp(-6 * s))
    hi = spot * math.exp(6 * s)
    n = 3000
    step = (hi - lo) / n

    pop = ev = p_maxp = p_maxl = p50 = mass = 0.0
    tp50 = (max_profit * 0.5) if max_profit is not None else None
    for i in range(n + 1):
        x = lo + i * step
        w = _lognormal_pdf(x, spot, sigma, t) * step
        if w <= 0:
            continue
        mass += w
        pl = payoff(x)
        ev += pl * w
        if pl > 0:
            pop += w
        if tp50 is not None and pl >= tp50:
            p50 += w
        if max_profit is not None and pl >= max_profit - 1e-6:
            p_maxp += w
        if max_loss is not None and pl <= max_loss + 1e-6:
            p_maxl += w

    if mass <= 0:
        return {"model": None, "note": "probability integration failed"}
    k = 1.0 / mass                      # renormalise away truncation error

    return {
        "model": "lognormal",
        "sigma_used": round(sigma * 100, 2),
        "pop": round(pop * k * 100, 1),
        "p50": round(p50 * k * 100, 1) if tp50 is not None else None,
        "prob_max_profit": round(p_maxp * k * 100, 1) if max_profit is not None else None,
        "prob_max_loss": round(p_maxl * k * 100, 1) if max_loss is not None else None,
        "expected_value": round(ev * k, 2),
        "expected_move_1sd": round(spot * sigma * math.sqrt(t), 2),
        "expected_move_pct": round(sigma * math.sqrt(t) * 100, 2),
    }


# ======================================================================== #
# realised volatility                                                      #
# ======================================================================== #

def realised_vol(symbol: str, windows: tuple[int, ...] = (20, 60)) -> dict:
    """Close-to-close annualised volatility over each window."""
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    out: dict = {}
    try:
        need = max(windows) + 15
        req = StockBarsRequest(
            symbol_or_symbols=symbol.upper(), timeframe=TimeFrame.Day,
            start=datetime.now(tz=timezone.utc) - timedelta(days=int(need * 1.7)),
        )
        bars = client.stock_data().get_stock_bars(req).data.get(symbol.upper(), [])
        closes = [float(b.close) for b in bars]
        if len(closes) < 3:
            return {"error": "not enough history"}
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))
                if closes[i - 1] > 0]
        for w in windows:
            sample = rets[-w:]
            if len(sample) < 5:
                out[f"hv_{w}"] = None
                continue
            mu = sum(sample) / len(sample)
            var = sum((x - mu) ** 2 for x in sample) / (len(sample) - 1)
            out[f"hv_{w}"] = round(math.sqrt(var * TRADING_DAYS) * 100, 2)
        out["last_close"] = closes[-1]
        out["bars"] = len(closes)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# ======================================================================== #
# structure scorecard                                                      #
# ======================================================================== #

def _liquidity(legs: list[dict]) -> dict:
    """0-100, blending relative spread with displayed size. Worst leg governs."""
    worst, scores, widest = None, [], None
    for l in legs:
        bid, ask, mid = l.get("bid"), l.get("ask"), l.get("mid")
        if not bid or not ask or not mid:
            return {"score": 0, "grade": "F", "note": f"{l['symbol']} has no two-sided market",
                    "worst_spread_pct": None}
        spct = (ask - bid) / mid * 100
        size = min(l.get("bid_size") or 0, l.get("ask_size") or 0)
        sc = max(0.0, 100.0 - spct * 3.0)
        sc = sc * (0.6 + 0.4 * min(1.0, size / 25.0))
        scores.append(sc)
        if widest is None or spct > widest:
            widest, worst = spct, l["symbol"]
    score = min(scores) if scores else 0
    grade = "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 \
        else "D" if score >= 30 else "F"
    return {"score": round(score), "grade": grade, "worst_leg": worst,
            "worst_spread_pct": round(widest, 1) if widest is not None else None}


def score_structure(preview: dict, *, equity: float | None = None) -> dict:
    """Every viability metric we can derive for one proposed structure."""
    legs = preview["legs"]
    an = preview["analytics"]
    spot = preview["underlying"]["price"]
    qty = preview["qty"]
    symbol = preview["underlying"]["symbol"]

    exps = sorted({l["expiration"] for l in legs})
    today = datetime.now(tz=NY).date()
    dte = (datetime.fromisoformat(exps[0]).date() - today).days
    dte_far = (datetime.fromisoformat(exps[-1]).date() - today).days

    ivs = [l["iv"] for l in legs if l.get("iv")]
    iv = (sum(ivs) / len(ivs) / 100.0) if ivs else 0.0

    out: dict = {
        "symbol": symbol, "spot": spot, "qty": qty,
        "dte": dte, "dte_far": dte_far,
        "net_per_spread": an.get("net_per_spread"),
        "net_cash": an.get("net_cash"),
        "direction": an.get("direction"),
        "max_profit": an.get("max_profit"),
        "max_loss": an.get("max_loss"),
        "profit_unbounded": an.get("profit_unbounded"),
        "loss_unbounded": an.get("loss_unbounded"),
        "breakevens": an.get("breakevens"),
        "capital_at_risk": an.get("capital_at_risk"),
        "risk_reward": an.get("risk_reward"),
        "iv_avg": round(iv * 100, 2) if iv else None,
    }

    g = an.get("greeks") or {}
    out["greeks"] = g
    out["dollar_greeks"] = {
        "delta_dollars": round(g["delta"] * MULT * spot / 100, 2) if g.get("delta") is not None else None,
        "theta_per_day": round(g["theta"] * MULT, 2) if g.get("theta") is not None else None,
        "vega_per_1vol": round(g["vega"] * MULT, 2) if g.get("vega") is not None else None,
        "gamma_per_1pt": round(g["gamma"] * MULT, 4) if g.get("gamma") is not None else None,
    }

    # --- capital efficiency -------------------------------------------------
    risk = an.get("capital_at_risk")
    mp = an.get("max_profit")
    if risk and risk > 0:
        if mp is not None:
            out["return_on_capital_pct"] = round(mp / risk * 100, 2)
            # Annualising a 1-3 day trade produces four-digit percentages that
            # look like an edge and are really just 365/dte. Only report it
            # where the number means something.
            if dte and dte >= 5:
                out["annualised_roc_pct"] = round(mp / risk * (365.0 / dte) * 100, 1)
            elif dte and dte > 0:
                out["annualised_roc_note"] = f"not annualised — only {dte}d to expiry" 
        th = out["dollar_greeks"]["theta_per_day"]
        if th is not None:
            out["theta_yield_pct_per_day"] = round(th / risk * 100, 3)
        if equity:
            out["risk_pct_of_equity"] = round(risk / equity * 100, 2)
    out["capital_efficiency_note"] = (
        "undefined risk — capital at risk is not bounded by the structure"
        if an.get("loss_unbounded") else None)

    # --- probabilities ------------------------------------------------------
    if an.get("valid") and iv > 0:
        out["probability"] = structure_probabilities(
            legs, an["net_per_spread"], qty, spot, iv, dte,
            an.get("max_profit"), an.get("max_loss"))
        bes = an.get("breakevens") or []
        out["breakeven_detail"] = [{
            "price": b,
            "distance": round(b - spot, 2),
            "distance_pct": round((b - spot) / spot * 100, 2),
            "sigma": round((math.log(b / spot)) / (iv * math.sqrt(max(dte, 0.5) / 365.0)), 2)
                     if b > 0 and iv > 0 else None,
            "prob_touch_pct": round((prob_touch(b, spot, iv, max(dte, 0.5) / 365.0) or 0) * 100, 1),
        } for b in bes]
        ev = out["probability"].get("expected_value")
        if ev is not None and risk:
            out["ev_pct_of_risk"] = round(ev / risk * 100, 2)
    else:
        out["probability"] = {"model": None,
                              "note": an.get("reason") or "probabilities need one expiration and live IV"}
        out["breakeven_detail"] = []

    # --- per-leg detail -----------------------------------------------------
    out["legs"] = [{
        "symbol": l["symbol"], "side": l["side"], "ratio": l["ratio"],
        "type": l["type"], "strike": l["strike"], "expiration": l["expiration"],
        "price": l["price"], "bid": l["bid"], "ask": l["ask"], "mid": l["mid"],
        "iv": l["iv"], "delta": l["delta"], "gamma": l["gamma"],
        "theta": l["theta"], "vega": l["vega"],
        # |delta| is the standard desk approximation for P(finish ITM).
        "prob_itm_pct": round(abs(l["delta"]) * 100, 1) if l.get("delta") is not None else None,
        "moneyness": ("ITM" if (l["type"] == "call" and spot > l["strike"]) or
                               (l["type"] == "put" and spot < l["strike"]) else "OTM"),
        "extrinsic": round((l["mid"] or 0) - max(0.0, (spot - l["strike"]) if l["type"] == "call"
                                                 else (l["strike"] - spot)), 2)
                     if l.get("mid") is not None else None,
    } for l in legs]

    # --- vol context --------------------------------------------------------
    rv = realised_vol(symbol)
    out["volatility"] = {**rv, "iv": out["iv_avg"]}
    hv20 = rv.get("hv_20")
    if hv20 and out["iv_avg"]:
        ratio = out["iv_avg"] / hv20
        out["volatility"]["iv_hv_ratio"] = round(ratio, 2)
        out["volatility"]["verdict"] = (
            "options rich vs realised — favours selling premium" if ratio > 1.2 else
            "options cheap vs realised — favours buying premium" if ratio < 0.85 else
            "implied and realised roughly in line")

    out["liquidity"] = _liquidity(legs)
    out["warnings"] = preview.get("warnings", [])
    out["verdict"] = _verdict(out)
    return out


def _verdict(m: dict) -> dict:
    """A short, explainable read. Deliberately not a single magic score."""
    good, bad = [], []
    p = m.get("probability") or {}
    pop = p.get("pop")
    if pop is not None:
        (good if pop >= 60 else bad).append(f"POP {pop:.0f}%")
    ev = p.get("expected_value")
    if ev is not None:
        (good if ev > 0 else bad).append(f"EV {ev:+.0f}")
    roc = m.get("return_on_capital_pct")
    if roc is not None:
        (good if roc >= 15 else bad).append(f"ROC {roc:.0f}%")
    liq = m.get("liquidity", {})
    (good if liq.get("score", 0) >= 60 else bad).append(f"liquidity {liq.get('grade')}")
    if m.get("loss_unbounded"):
        bad.append("undefined risk")
    rpe = m.get("risk_pct_of_equity")
    if rpe is not None:
        (good if rpe <= 5 else bad).append(f"{rpe:.1f}% of equity")
    return {"positives": good, "concerns": bad,
            "summary": f"{len(good)} in favour, {len(bad)} against"}


# ======================================================================== #
# portfolio                                                                #
# ======================================================================== #

def equity_curve(period: str = "1M", timeframe: str = "1D") -> dict:
    from alpaca.trading.requests import GetPortfolioHistoryRequest
    h = client.trading().get_portfolio_history(
        GetPortfolioHistoryRequest(period=period, timeframe=timeframe))
    ts = list(h.timestamp or [])
    eq = [float(x) for x in (h.equity or [])]
    pts = [{"t": t, "equity": e} for t, e in zip(ts, eq) if e and e > 0]
    if not pts:
        return {"points": [], "error": "no equity history"}

    base = float(h.base_value or pts[0]["equity"])
    peak = pts[0]["equity"]
    max_dd = max_dd_pct = 0.0
    dd_at = None
    for p in pts:
        peak = max(peak, p["equity"])
        dd = p["equity"] - peak
        p["drawdown"] = round(dd, 2)
        p["drawdown_pct"] = round(dd / peak * 100, 3) if peak else 0.0
        if dd < max_dd:
            max_dd, max_dd_pct, dd_at = dd, p["drawdown_pct"], p["t"]

    rets = [(pts[i]["equity"] / pts[i - 1]["equity"] - 1.0)
            for i in range(1, len(pts)) if pts[i - 1]["equity"]]
    stats = {
        "start_equity": pts[0]["equity"], "end_equity": pts[-1]["equity"],
        "base_value": base,
        "total_pl": round(pts[-1]["equity"] - base, 2),
        "total_return_pct": round((pts[-1]["equity"] / base - 1) * 100, 3) if base else None,
        "peak_equity": round(max(p["equity"] for p in pts), 2),
        "max_drawdown": round(max_dd, 2), "max_drawdown_pct": round(max_dd_pct, 3),
        "max_drawdown_at": dd_at,
        "current_drawdown": pts[-1]["drawdown"], "current_drawdown_pct": pts[-1]["drawdown_pct"],
        "days": len(pts),
    }
    if len(rets) >= 2:
        mu = sum(rets) / len(rets)
        var = sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)
        sd = math.sqrt(var)
        stats["daily_vol_pct"] = round(sd * 100, 3)
        stats["annualised_vol_pct"] = round(sd * math.sqrt(TRADING_DAYS) * 100, 2)
        stats["sharpe"] = round(mu / sd * math.sqrt(TRADING_DAYS), 2) if sd > 0 else None
        downside = [r for r in rets if r < 0]
        if downside:
            dsd = math.sqrt(sum(r * r for r in downside) / len(downside))
            stats["sortino"] = round(mu / dsd * math.sqrt(TRADING_DAYS), 2) if dsd > 0 else None
        stats["best_day_pct"] = round(max(rets) * 100, 3)
        stats["worst_day_pct"] = round(min(rets) * 100, 3)
        up = sum(1 for r in rets if r > 0)
        stats["positive_days"] = up
        stats["negative_days"] = sum(1 for r in rets if r < 0)
        stats["day_win_rate_pct"] = round(up / len(rets) * 100, 1)
    return {"points": pts, **stats}


def _fills(limit: int = 500) -> list[dict]:
    out, page_token = [], None
    for _ in range(6):
        params = {"page_size": 100}
        if page_token:
            params["page_token"] = page_token
        batch = client.trading().get("/account/activities/FILL", params)
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 100 or len(out) >= limit:
            break
        page_token = batch[-1].get("id")
    return out


def round_trips(limit: int = 500) -> dict:
    """Reconstruct closed trades FIFO from the fill history.

    The broker reports fills, not round trips, so realised P&L, win rate and
    best/worst are only obtainable by matching exits back to entries. Longs and
    shorts are tracked as separate lot queues per symbol.
    """
    fills = sorted(_fills(limit), key=lambda f: f["transaction_time"])
    longs: dict[str, deque] = {}
    shorts: dict[str, deque] = {}
    trades: list[dict] = []

    for f in fills:
        sym = f.get("symbol")
        if not sym:
            continue
        side = (f.get("side") or "").lower()
        try:
            qty = abs(float(f.get("qty") or 0))
            px = float(f.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        occ = chain_mod.parse_occ(sym)
        mult = MULT if occ else 1
        when = f.get("transaction_time")

        opening_long = side == "buy" and not shorts.get(sym)
        if side == "buy" and shorts.get(sym):
            q = shorts[sym]
            remaining = qty
            while remaining > 0 and q:
                lot = q[0]
                take = min(remaining, lot["qty"])
                trades.append(_mk_trade(sym, occ, "short", lot, px, take, mult, when))
                lot["qty"] -= take
                remaining -= take
                if lot["qty"] <= 1e-9:
                    q.popleft()
            if remaining > 0:
                longs.setdefault(sym, deque()).append({"qty": remaining, "price": px, "at": when})
        elif opening_long:
            longs.setdefault(sym, deque()).append({"qty": qty, "price": px, "at": when})
        elif side in ("sell", "sell_short"):
            q = longs.get(sym)
            remaining = qty
            while remaining > 0 and q:
                lot = q[0]
                take = min(remaining, lot["qty"])
                trades.append(_mk_trade(sym, occ, "long", lot, px, take, mult, when))
                lot["qty"] -= take
                remaining -= take
                if lot["qty"] <= 1e-9:
                    q.popleft()
            if remaining > 0:
                shorts.setdefault(sym, deque()).append({"qty": remaining, "price": px, "at": when})

    return {"trades": list(reversed(trades)), "stats": trade_stats(trades),
            "open_lots": {"long": {k: sum(l["qty"] for l in v) for k, v in longs.items() if v},
                          "short": {k: sum(l["qty"] for l in v) for k, v in shorts.items() if v}}}


def _mk_trade(sym, occ, direction, lot, exit_px, qty, mult, when) -> dict:
    entry = lot["price"]
    pl = (exit_px - entry) * qty * mult * (1 if direction == "long" else -1)
    cost = entry * qty * mult
    held = None
    try:
        t0 = datetime.fromisoformat(lot["at"].replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(when.replace("Z", "+00:00"))
        held = round((t1 - t0).total_seconds() / 86400.0, 2)
    except Exception:
        pass
    return {
        "symbol": sym, "direction": direction, "qty": qty,
        "entry": entry, "exit": exit_px, "opened_at": lot["at"], "closed_at": when,
        "held_days": held, "multiplier": mult,
        "pl": round(pl, 2),
        "pl_pct": round(pl / cost * 100, 2) if cost else None,
        "is_option": occ is not None,
        "underlying": occ.root if occ else sym,
    }


def trade_stats(trades: list[dict]) -> dict:
    if not trades:
        return {"count": 0, "note": "no closed round trips yet"}
    pls = [t["pl"] for t in trades]
    wins = [p for p in pls if p > 0]
    losses = [p for p in pls if p < 0]
    gross_w, gross_l = sum(wins), abs(sum(losses))
    best = max(trades, key=lambda t: t["pl"])
    worst = min(trades, key=lambda t: t["pl"])
    held = [t["held_days"] for t in trades if t["held_days"] is not None]

    # Largest peak-to-trough on the cumulative realised curve.
    cum = peak = 0.0
    max_dd = 0.0
    for p in pls:
        cum += p
        peak = max(peak, cum)
        max_dd = min(max_dd, cum - peak)

    win_rate = len(wins) / len(pls)
    avg_w = gross_w / len(wins) if wins else 0.0
    avg_l = gross_l / len(losses) if losses else 0.0
    return {
        "count": len(trades), "wins": len(wins), "losses": len(losses),
        "breakeven": len(pls) - len(wins) - len(losses),
        "win_rate_pct": round(win_rate * 100, 1),
        "realised_pl": round(sum(pls), 2),
        "gross_profit": round(gross_w, 2), "gross_loss": round(-gross_l, 2),
        "profit_factor": round(gross_w / gross_l, 2) if gross_l else None,
        "avg_win": round(avg_w, 2), "avg_loss": round(-avg_l, 2),
        "avg_trade": round(sum(pls) / len(pls), 2),
        "expectancy": round(win_rate * avg_w - (1 - win_rate) * avg_l, 2),
        "payoff_ratio": round(avg_w / avg_l, 2) if avg_l else None,
        "best_win": {"pl": best["pl"], "symbol": best["symbol"], "pl_pct": best["pl_pct"],
                     "closed_at": best["closed_at"]},
        "worst_loss": {"pl": worst["pl"], "symbol": worst["symbol"], "pl_pct": worst["pl_pct"],
                       "closed_at": worst["closed_at"]},
        "largest_win": round(max(pls), 2), "largest_loss": round(min(pls), 2),
        "max_realised_drawdown": round(max_dd, 2),
        "avg_hold_days": round(sum(held) / len(held), 2) if held else None,
        "options_trades": sum(1 for t in trades if t["is_option"]),
        "equity_trades": sum(1 for t in trades if not t["is_option"]),
    }


def position_greeks() -> dict:
    """Net greeks and exposure across open option positions."""
    from . import orders
    pos = orders.positions()
    opts = [p for p in pos if p["is_option"]]
    quotes = chain_mod.quotes_for([p["symbol"] for p in opts]) if opts else {}

    net = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    rows, missing = [], []
    for p in opts:
        q = quotes.get(p["symbol"])
        if not q or q.get("delta") is None:
            missing.append(p["symbol"])
            continue
        qty = p["qty"]
        row = {"symbol": p["symbol"], "qty": qty, "underlying": p["underlying"],
               "dte": p["dte"], "iv": q.get("iv")}
        for g in net:
            v = q.get(g)
            if v is not None:
                contrib = v * qty
                net[g] += contrib
                row[g] = round(contrib, 4)
        rows.append(row)

    equities = [p for p in pos if not p["is_option"]]
    eq_delta = sum(p["qty"] for p in equities)

    return {
        "net_greeks": {k: round(v, 4) for k, v in net.items()},
        "dollar_greeks": {
            "delta_shares": round(net["delta"] * MULT + eq_delta, 2),
            "theta_per_day": round(net["theta"] * MULT, 2),
            "vega_per_1vol": round(net["vega"] * MULT, 2),
            "gamma_per_1pt": round(net["gamma"] * MULT, 4),
        },
        "equity_delta_shares": eq_delta,
        "positions": rows,
        "no_quote": missing,
    }


def portfolio(period: str = "1M") -> dict:
    """Everything a profile needs to judge how the account is actually doing."""
    from . import orders
    acct = orders.account()
    pos = orders.positions()

    open_pl = sum(p["unrealized_pl"] or 0 for p in pos)
    long_val = sum(p["market_value"] or 0 for p in pos if (p["qty"] or 0) > 0)
    short_val = sum(p["market_value"] or 0 for p in pos if (p["qty"] or 0) < 0)

    by_under: dict[str, dict] = {}
    for p in pos:
        b = by_under.setdefault(p["underlying"], {"underlying": p["underlying"], "legs": 0,
                                                  "market_value": 0.0, "unrealized_pl": 0.0})
        b["legs"] += 1
        b["market_value"] += p["market_value"] or 0
        b["unrealized_pl"] += p["unrealized_pl"] or 0
    gross = sum(abs(b["market_value"]) for b in by_under.values()) or 1.0
    for b in by_under.values():
        b["market_value"] = round(b["market_value"], 2)
        b["unrealized_pl"] = round(b["unrealized_pl"], 2)
        b["concentration_pct"] = round(abs(b["market_value"]) / gross * 100, 1)

    try:
        curve = equity_curve(period)
    except Exception as e:
        curve = {"points": [], "error": f"{type(e).__name__}: {e}"}
    try:
        rt = round_trips()
    except Exception as e:
        rt = {"trades": [], "stats": {"count": 0, "error": f"{type(e).__name__}: {e}"}}
    try:
        greeks = position_greeks()
    except Exception as e:
        greeks = {"error": f"{type(e).__name__}: {e}"}

    equity = acct.get("equity") or 0.0
    stats = rt.get("stats", {})
    expiring = [p for p in pos if p.get("dte") is not None and p["dte"] <= 7]

    return {
        "account": {
            "equity": equity, "cash": acct.get("cash"),
            "buying_power": acct.get("buying_power"),
            "options_buying_power": acct.get("options_buying_power"),
            "day_pl": acct.get("day_pl"),
            "day_pl_pct": round(acct["day_pl"] / (equity - acct["day_pl"]) * 100, 3)
                          if acct.get("day_pl") and equity else None,
        },
        "open": {
            "positions": len(pos),
            "option_legs": sum(1 for p in pos if p["is_option"]),
            "equity_positions": sum(1 for p in pos if not p["is_option"]),
            "unrealized_pl": round(open_pl, 2),
            "long_market_value": round(long_val, 2),
            "short_market_value": round(short_val, 2),
            "gross_exposure": round(long_val - short_val, 2),
            "net_exposure": round(long_val + short_val, 2),
            "gross_pct_of_equity": round((long_val - short_val) / equity * 100, 2) if equity else None,
            "expiring_within_7d": len(expiring),
            "winners": sum(1 for p in pos if (p["unrealized_pl"] or 0) > 0),
            "losers": sum(1 for p in pos if (p["unrealized_pl"] or 0) < 0),
        },
        "closed": stats,
        "combined": {
            "realised_pl": stats.get("realised_pl"),
            "unrealised_pl": round(open_pl, 2),
            "total_pl": round((stats.get("realised_pl") or 0) + open_pl, 2),
        },
        "curve": curve,
        "greeks": greeks,
        "concentration": sorted(by_under.values(),
                                key=lambda b: -abs(b["market_value"])),
        "recent_trades": rt.get("trades", [])[:25],
    }
