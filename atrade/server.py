"""FastAPI app backing the local web GUI."""
from __future__ import annotations

import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import chain as chain_mod
from . import analytics, client, gates, killswitch, orders, plugins, strategies
from .config import ConfigError

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="Alpaca Options Desk", version="1.0.0")


@app.exception_handler(Exception)
async def _unhandled(request, exc):
    if isinstance(exc, HTTPException):
        raise exc
    traceback.print_exc()
    return JSONResponse(status_code=400, content={"error": f"{type(exc).__name__}: {exc}"})


def _guard(fn, *a, **kw):
    """Run a core call, turning library errors into clean 400s for the UI."""
    try:
        return fn(*a, **kw)
    except ConfigError as e:
        raise HTTPException(503, str(e)) from None
    except (orders.OrderError, ValueError) as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:                       # Alpaca APIError et al.
        raise HTTPException(400, f"{type(e).__name__}: {e}") from None


# ------------------------------------------------------------------ meta --

@app.get("/api/session")
def session():
    s = _guard(client.settings)
    return {"paper": s.paper, "key": s.masked_key,
            "mode": "PAPER" if s.paper else "LIVE", "version": app.version}


@app.get("/api/account")
def get_account():
    return _guard(orders.account)


@app.get("/api/clock")
def get_clock():
    return _guard(orders.clock)


@app.get("/api/positions")
def get_positions():
    return _guard(orders.positions)


@app.get("/api/orders")
def get_orders(status: str = "all", limit: int = 50):
    return _guard(orders.orders, status, limit)


# ----------------------------------------------------------------- chain --

@app.get("/api/spot")
def get_spot(symbol: str):
    return _guard(chain_mod.spot, symbol)


@app.get("/api/expirations")
def get_expirations(symbol: str, max_dte: int = 400):
    return _guard(chain_mod.expirations, symbol, max_dte=max_dte)


@app.get("/api/chain")
def get_chain(symbol: str, expiration: str, strikes: int = 20):
    return _guard(chain_mod.chain, symbol, expiration, strikes=strikes)


@app.get("/api/symbols")
def get_symbols(q: str = "", limit: int = 12, options_only: bool = True):
    return _guard(chain_mod.search_symbols, q, limit, options_only)


@app.get("/api/strategies")
def get_strategies():
    return strategies.catalog()


# ---------------------------------------------------------------- ticket --

class PreviewBody(BaseModel):
    strategy: str
    symbol: str
    strikes: list[float]
    expirations: list[str]
    qty: int = Field(default=1, ge=1, le=1000)


class OrderBody(PreviewBody):
    order_type: str = "limit"
    limit_price: float | None = None
    tif: str = "day"
    intent: str = "open"
    confirm: bool = False
    source: str = "gui"


@app.post("/api/preview")
def post_preview(body: PreviewBody):
    return _guard(orders.preview, body.strategy, body.symbol.upper(),
                  body.strikes, body.expirations, body.qty)


@app.post("/api/order")
def post_order(body: OrderBody):
    if not body.confirm:
        raise HTTPException(400, "Order not confirmed. The UI must send confirm=true.")
    legs = _guard(orders.build_legs, body.strategy, body.symbol.upper(),
                  body.strikes, body.expirations)
    _guard(orders.price_legs, legs)
    req = _guard(orders.build_order, legs, body.qty, order_type=body.order_type,
                 limit_price=body.limit_price, tif=body.tif, intent=body.intent)
    strat = strategies.get(body.strategy)
    risk_ctx = {
        "symbol": body.symbol.upper(), "qty": body.qty,
        "legs": [l.to_dict() for l in legs],
        "analytics": orders.analyze(legs, body.qty,
                                    chain_mod.spot(body.symbol.upper())["price"]),
        "strategy": strat.to_dict(),
    }
    result = _guard(orders.submit, req, confirm=True, intent=body.intent,
                    source=body.source, risk_context=risk_ctx)
    chain_mod.clear_cache()
    return result


@app.delete("/api/order/{order_id}")
def delete_order(order_id: str):
    return _guard(orders.cancel, order_id)


@app.post("/api/orders/cancel-all")
def post_cancel_all():
    return _guard(orders.cancel_all)


class CloseBody(BaseModel):
    confirm: bool = False


@app.post("/api/positions/{symbol}/close")
def post_close(symbol: str, body: CloseBody):
    if not body.confirm:
        raise HTTPException(400, "Close not confirmed.")
    res = _guard(orders.close_position, symbol, confirm=True)
    chain_mod.clear_cache()
    return res


@app.post("/api/flatten")
def post_flatten(body: CloseBody):
    """Close every position. Without confirm=true this returns a dry run."""
    res = _guard(orders.flatten, confirm=body.confirm)
    if body.confirm:
        chain_mod.clear_cache()
    return res


# ------------------------------------------------------------------ gates --

class GateBody(BaseModel):
    gate: str
    ttl: int | None = None


class KillBody(BaseModel):
    reason: str = "manual"
    source: str = "gui"
    cancel_orders: bool | None = None


@app.get("/api/gates")
def get_gates():
    st = gates.status()
    st["mode"] = orders.current_mode()
    st["can_open_paper"] = gates.check("paper").allowed
    st["can_open_live"] = gates.check("live").allowed
    st["killswitch"] = killswitch.health()
    return st


@app.post("/api/gates/open")
def post_gate_open(body: GateBody):
    """Arming is deliberately local-only: no remote path reaches this."""
    st = _guard(gates.open_gate, body.gate, source="gui", ttl=body.ttl)
    plugins.registry().fire("on_gate_change", gate=body.gate, on=True)
    return st


@app.post("/api/gates/close")
def post_gate_close(body: GateBody):
    st = _guard(gates.close_gate, body.gate, source="gui", reason="closed from GUI")
    plugins.registry().fire("on_gate_change", gate=body.gate, on=False)
    return st


@app.post("/api/gates/renew")
def post_gate_renew(body: GateBody):
    return _guard(gates.renew, body.gate, source="gui", ttl=body.ttl)


@app.get("/api/gates/audit")
def get_gate_audit(limit: int = 50):
    return gates.audit(limit)


@app.post("/api/kill")
def post_kill(body: KillBody):
    """Local kill (the GUI's big red button). The tokenised remote form is
    ``/api/kill/{token}`` below."""
    return killswitch.trigger(reason=body.reason, source=body.source,
                              cancel_orders=body.cancel_orders)


@app.api_route("/api/kill/{token}", methods=["GET", "POST"])
def remote_kill(token: str):
    """Tokenised remote kill.

    GET is allowed on purpose: it makes the switch a URL you can bookmark, put
    on an Android home screen, or fire from any HTTP client. A stray prefetch
    can only stop trading, never start it, so the usual objection to
    state-changing GETs does not apply here.
    """
    if not killswitch.verify_token(token):
        raise HTTPException(403, "bad token")
    return killswitch.trigger(reason="remote webhook", source="webhook")


@app.get("/api/killswitch/config")
def get_ks_config():
    cfg = killswitch.load_config()
    return {"token_suffix": cfg["token"][-6:], "ntfy": cfg["ntfy"],
            "deadman": cfg["deadman"],
            "kill_also_cancels_orders": cfg.get("kill_also_cancels_orders", True),
            "health": killswitch.health()}


# -------------------------------------------------------------- analytics --

@app.get("/api/portfolio")
def get_portfolio(period: str = "1M"):
    return _guard(analytics.portfolio, period)


@app.get("/api/portfolio/curve")
def get_curve(period: str = "1M", timeframe: str = "1D"):
    return _guard(analytics.equity_curve, period, timeframe)


@app.get("/api/portfolio/trades")
def get_trades(limit: int = 300):
    return _guard(analytics.round_trips, limit)


@app.get("/api/portfolio/greeks")
def get_pgreeks():
    return _guard(analytics.position_greeks)


@app.get("/api/volatility")
def get_vol(symbol: str):
    return _guard(analytics.realised_vol, symbol)


@app.post("/api/score")
def post_score(body: PreviewBody):
    """Full viability scorecard for a proposed structure. Places nothing."""
    pv = _guard(orders.preview, body.strategy, body.symbol.upper(),
                body.strikes, body.expirations, body.qty)
    eq = None
    try:
        eq = orders.account().get("equity")
    except Exception:
        pass
    return _guard(analytics.score_structure, pv, equity=eq)


# ---------------------------------------------------------------- plugins --

@app.get("/api/plugins")
def get_plugins():
    r = plugins.registry()
    return {"plugins": r.info(), "panels": r.panels,
            "scanners": [{"name": k, **{x: y for x, y in v.items() if x != "fn"}}
                         for k, v in r.scanners.items()],
            "risk_rules": [n for n, _ in r.risk_rules]}


@app.post("/api/plugins/reload")
def post_plugins_reload():
    r = plugins.REGISTRY.load(reload=True)
    return {"reloaded": True, "plugins": r.info()}


# ----------------------------------------------------------------- static --

@app.on_event("startup")
def _startup():
    gates.bootstrap()
    killswitch.start()
    plugins.registry()


@app.get("/")
def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
