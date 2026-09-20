"""Underlying quotes, expirations and option-chain assembly."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from alpaca.data.requests import OptionChainRequest, StockLatestTradeRequest, StockLatestQuoteRequest
from alpaca.trading.enums import AssetStatus
from alpaca.trading.requests import GetOptionContractsRequest

from . import client

NY = ZoneInfo("America/New_York")

# e.g. SPY260928C00753000 -> root SPY, 2026-09-28, call, strike 753.0
OCC_RE = re.compile(r"^(?P<root>[A-Z]+)(?P<yy>\d{2})(?P<mm>\d{2})(?P<dd>\d{2})(?P<cp>[CP])(?P<strike>\d{8})$")


@dataclass(frozen=True)
class OccParts:
    root: str
    expiration: date
    type: str      # "call" | "put"
    strike: float


def parse_occ(symbol: str) -> OccParts | None:
    m = OCC_RE.match(symbol.strip().upper())
    if not m:
        return None
    g = m.groupdict()
    return OccParts(
        root=g["root"],
        expiration=date(2000 + int(g["yy"]), int(g["mm"]), int(g["dd"])),
        type="call" if g["cp"] == "C" else "put",
        strike=int(g["strike"]) / 1000.0,
    )


def build_occ(root: str, expiration: date, type_: str, strike: float) -> str:
    cp = "C" if type_.lower().startswith("c") else "P"
    return f"{root.upper()}{expiration:%y%m%d}{cp}{round(strike * 1000):08d}"


# --------------------------------------------------------------------------
# tiny TTL cache -- chains are hit repeatedly by the UI while the user clicks
# --------------------------------------------------------------------------
_cache: dict[tuple, tuple[float, object]] = {}


def _cached(key: tuple, ttl: float, producer):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = producer()
    _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    _cache.clear()


# --------------------------------------------------------------------------


def spot(symbol: str) -> dict:
    """Latest price for the underlying, with a quote fallback when closed."""
    symbol = symbol.upper()

    def _fetch() -> dict:
        sc = client.stock_data()
        out: dict = {"symbol": symbol, "price": None, "bid": None, "ask": None, "as_of": None}
        try:
            t = sc.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=symbol))[symbol]
            out["price"] = float(t.price)
            out["as_of"] = t.timestamp.isoformat()
        except Exception:
            pass
        try:
            q = sc.get_stock_latest_quote(StockLatestQuoteRequest(symbol_or_symbols=symbol))[symbol]
            out["bid"], out["ask"] = float(q.bid_price), float(q.ask_price)
            if out["price"] is None and q.bid_price and q.ask_price:
                out["price"] = round((float(q.bid_price) + float(q.ask_price)) / 2, 4)
        except Exception:
            pass
        if out["price"] is None:
            raise ValueError(f"No market data for underlying '{symbol}'")
        return out

    return _cached(("spot", symbol), 5.0, _fetch)


def expirations(symbol: str, *, max_dte: int = 400) -> list[dict]:
    """Distinct expirations for a symbol.

    Rather than paging every contract, we ask for a narrow strike band around
    spot across the whole date range -- same expirations, a fraction of the rows.
    """
    symbol = symbol.upper()

    def _fetch() -> list[dict]:
        px = spot(symbol)["price"]
        today = datetime.now(tz=NY).date()
        req = GetOptionContractsRequest(
            underlying_symbols=[symbol],          # NOTE: plural. The singular form is silently ignored.
            status=AssetStatus.ACTIVE,
            expiration_date_gte=today,
            expiration_date_lte=today + timedelta(days=max_dte),
            strike_price_gte=str(round(px * 0.97, 2)),
            strike_price_lte=str(round(px * 1.03, 2)),
            limit=10000,
        )
        seen: set[date] = set()
        page_token = None
        for _ in range(10):                        # hard bound on pagination
            req.page_token = page_token
            resp = client.trading().get_option_contracts(req)
            for c in resp.option_contracts or []:
                seen.add(c.expiration_date)
            page_token = getattr(resp, "next_page_token", None)
            if not page_token:
                break
        return [
            {"date": d.isoformat(), "dte": (d - today).days, "weekday": d.strftime("%a")}
            for d in sorted(seen)
        ]

    return _cached(("exp", symbol, max_dte), 300.0, _fetch)


def _mid(bid, ask):
    if bid and ask and bid > 0 and ask > 0:
        return round((bid + ask) / 2, 4)
    return None


def _leg_row(snap) -> dict:
    q = getattr(snap, "latest_quote", None)
    t = getattr(snap, "latest_trade", None)
    g = getattr(snap, "greeks", None)
    bid = float(q.bid_price) if q and q.bid_price else None
    ask = float(q.ask_price) if q and q.ask_price else None
    mid = _mid(bid, ask)
    spread = round(ask - bid, 4) if (bid is not None and ask is not None) else None
    return {
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "spread": spread,
        "spread_pct": round(spread / mid * 100, 2) if (spread is not None and mid) else None,
        "bid_size": float(q.bid_size) if q and q.bid_size else None,
        "ask_size": float(q.ask_size) if q and q.ask_size else None,
        "last": float(t.price) if t and t.price else None,
        "last_size": float(t.size) if t and t.size else None,
        "last_at": t.timestamp.isoformat() if t and t.timestamp else None,
        "iv": round(float(snap.implied_volatility) * 100, 2) if getattr(snap, "implied_volatility", None) else None,
        "delta": round(float(g.delta), 4) if g and g.delta is not None else None,
        "gamma": round(float(g.gamma), 4) if g and g.gamma is not None else None,
        "theta": round(float(g.theta), 4) if g and g.theta is not None else None,
        "vega": round(float(g.vega), 4) if g and g.vega is not None else None,
        "rho": round(float(g.rho), 4) if g and g.rho is not None else None,
    }


def chain(symbol: str, expiration: str, *, strikes: int = 20) -> dict:
    """Call/put rows for one expiration, centred on spot.

    ``strikes`` is the number of strikes kept on EACH side of the money.
    """
    symbol = symbol.upper()
    exp = date.fromisoformat(expiration)

    def _fetch() -> dict:
        px = spot(symbol)
        underlying = px["price"]
        # Pull a generous band, then trim to the requested count around spot so
        # the window adapts to whatever strike increment the symbol uses.
        band = max(underlying * 0.25, 15.0)
        req = OptionChainRequest(
            underlying_symbol=symbol,             # NOTE: singular here -- the data API differs from the trading API.
            expiration_date=exp,
            strike_price_gte=round(underlying - band, 2),
            strike_price_lte=round(underlying + band, 2),
        )
        snaps = client.option_data().get_option_chain(req)

        rows: dict[float, dict] = {}
        for sym, snap in snaps.items():
            parts = parse_occ(sym)
            if not parts or parts.expiration != exp:
                continue
            row = rows.setdefault(parts.strike, {"strike": parts.strike, "call": None, "put": None})
            data = _leg_row(snap)
            data["symbol"] = sym
            row[parts.type] = data

        ordered = sorted(rows.values(), key=lambda r: r["strike"])
        if not ordered:
            return {"symbol": symbol, "expiration": expiration, "underlying": px,
                    "rows": [], "atm_strike": None}

        atm = min(ordered, key=lambda r: abs(r["strike"] - underlying))["strike"]
        atm_idx = next(i for i, r in enumerate(ordered) if r["strike"] == atm)
        lo, hi = max(0, atm_idx - strikes), min(len(ordered), atm_idx + strikes + 1)
        window = ordered[lo:hi]
        for r in window:
            r["itm_call"] = r["strike"] < underlying
            r["itm_put"] = r["strike"] > underlying
            r["is_atm"] = r["strike"] == atm

        today = datetime.now(tz=NY).date()
        return {
            "symbol": symbol,
            "expiration": expiration,
            "dte": (exp - today).days,
            "underlying": px,
            "atm_strike": atm,
            "rows": window,
        }

    return _cached(("chain", symbol, expiration, strikes), 10.0, _fetch)


def quotes_for(symbols: list[str]) -> dict[str, dict]:
    """Snapshot rows for an explicit list of OCC symbols (used to price legs).

    Alpaca has no multi-symbol snapshot for arbitrary contracts, so we reuse the
    per-expiration chains already cached by the UI.
    """
    out: dict[str, dict] = {}
    by_key: dict[tuple[str, str], list[str]] = {}
    for s in symbols:
        p = parse_occ(s)
        if p:
            by_key.setdefault((p.root, p.expiration.isoformat()), []).append(s)

    for (root, exp), wanted in by_key.items():
        try:
            data = chain(root, exp, strikes=200)
        except Exception:
            continue
        flat = {}
        for row in data["rows"]:
            for side in ("call", "put"):
                if row[side]:
                    flat[row[side]["symbol"]] = row[side]
        for s in wanted:
            if s in flat:
                out[s] = flat[s]
    return out


# --------------------------------------------------------------- symbols ---

def _all_assets() -> list[dict]:
    """Tradable US equities, cached. ~14k rows, one API call."""
    def _fetch():
        from alpaca.trading.enums import AssetClass, AssetStatus
        from alpaca.trading.requests import GetAssetsRequest
        assets = client.trading().get_all_assets(
            GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY))
        out = []
        for a in assets:
            if not a.tradable:
                continue
            attrs = [str(x) for x in (a.attributes or [])]
            out.append({
                "symbol": a.symbol,
                "name": (a.name or "")[:60],
                "exchange": str(a.exchange).split(".")[-1] if a.exchange else "",
                "has_options": any("option" in x.lower() for x in attrs),
                "shortable": bool(a.shortable),
                "fractionable": bool(a.fractionable),
            })
        return out
    return _cached(("assets",), 3600.0, _fetch)


# Kept first in an empty query: what an options desk actually gets asked for.
POPULAR = ("SPY", "QQQ", "IWM", "DIA", "AAPL", "MSFT", "NVDA", "TSLA", "AMZN",
           "META", "GOOGL", "AMD", "NFLX", "COIN", "SMCI", "PLTR", "SOFI",
           "GLD", "SLV", "TLT", "USO", "XLF", "XLE", "VIX", "SPX", "NDX")


def search_symbols(q: str = "", limit: int = 12, options_only: bool = True) -> list[dict]:
    """Rank symbols for an autocomplete box.

    Exact match first, then symbol prefix, then name prefix, then substrings.
    Option-enabled names sort ahead of the rest, because this is an options
    desk and a suggestion you cannot trade options on is noise.
    """
    q = (q or "").strip().upper()
    assets = _all_assets()

    if not q:
        by_sym = {a["symbol"]: a for a in assets}
        return [by_sym[s] for s in POPULAR if s in by_sym][:limit]

    scored: list[tuple[int, int, dict]] = []
    for a in assets:
        if options_only and not a["has_options"]:
            continue
        sym, name = a["symbol"], a["name"].upper()
        if sym == q:
            rank = 0
        elif sym.startswith(q):
            rank = 1
        elif name.startswith(q):
            rank = 2
        elif q in sym:
            rank = 3
        elif q in name:
            rank = 4
        else:
            continue
        # popular tickers break ties ahead of obscure ones
        pop = 0 if sym in POPULAR else 1
        scored.append((rank, pop, a))
        if len(scored) > 4000:
            break

    scored.sort(key=lambda t: (t[0], t[1], len(t[2]["symbol"]), t[2]["symbol"]))
    return [a for _, _, a in scored[:limit]]
