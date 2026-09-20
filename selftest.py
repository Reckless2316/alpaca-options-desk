#!/usr/bin/env python3
"""Self test. Read-only, with one exception noted below.

Gate checks run against an isolated temporary state dir, so your real arming
state is never touched.

With --api and the market closed, ONE order is placed and cancelled within the
same check, to prove that a closed market queues rather than errors. That path
cannot be verified any other way, and it is cancelled in a finally block.

Exercises credentials, live market data, every strategy in the catalog, the
payoff math (against known closed-form answers), and the safety guards.

    python selftest.py            # core library only
    python selftest.py --api      # also hit a running server on :8787
"""
from __future__ import annotations

# Hand over to .venv's interpreter before importing anything third-party,
# so `python3 selftest.py` works from a shell that never activated the venv.
import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from atrade_bootstrap import ensure_venv as _ensure_venv
_ensure_venv(__file__, needs="alpaca")

import json
import math
import sys
import time
import traceback
from pathlib import Path

PASS, FAIL = [], []


def check(name):
    def deco(fn):
        try:
            detail = fn()
            PASS.append(name)
            print(f"  \033[32mPASS\033[0m  {name}" + (f"  \033[2m{detail}\033[0m" if detail else ""))
        except AssertionError as e:
            FAIL.append((name, str(e)))
            print(f"  \033[31mFAIL\033[0m  {name}\n        {e}")
        except Exception as e:
            FAIL.append((name, f"{type(e).__name__}: {e}"))
            print(f"  \033[31mERROR\033[0m {name}\n        {type(e).__name__}: {e}")
        return fn
    return deco


def main(use_api: bool) -> int:
    from atrade import chain, client, orders, strategies
    from atrade.config import load_settings

    print("\n\033[1m1. Credentials & account\033[0m")

    @check("credentials load from .env next to the package")
    def _():
        s = load_settings()
        assert s.api_key and s.secret_key, "keys empty"
        return f"{s.masked_key}  paper={s.paper}"

    @check("account reachable")
    def _():
        a = orders.account()
        assert a["status"] == "ACTIVE", f"status is {a['status']}"
        assert not a["trading_blocked"], "trading is blocked"
        return f"equity ${a['equity']:,.0f}  options level {a['options_trading_level']}"

    @check("clock reachable")
    def _():
        c = orders.clock()
        return "market OPEN" if c["is_open"] else "market closed"

    print("\n\033[1m2. Market data\033[0m")
    SYM = "SPY"

    @check("underlying spot price")
    def _():
        p = chain.spot(SYM)
        assert p["price"] and p["price"] > 0, "no price"
        return f"{SYM} {p['price']:.2f}"

    @check("expirations returned and sorted")
    def _():
        e = chain.expirations(SYM)
        assert len(e) > 3, f"only {len(e)} expirations"
        assert [x["date"] for x in e] == sorted(x["date"] for x in e), "not sorted"
        return f"{len(e)} expirations, nearest {e[0]['date']} ({e[0]['dte']}d)"

    exps = chain.expirations(SYM)
    exp = next(e for e in exps if e["dte"] >= 2)["date"]

    @check("chain has calls, puts, greeks and an ATM marker")
    def _():
        c = chain.chain(SYM, exp, strikes=6)
        assert c["rows"], "no rows"
        atm = [r for r in c["rows"] if r["is_atm"]]
        assert len(atm) == 1, f"{len(atm)} ATM rows"
        r = atm[0]
        assert r["call"] and r["put"], "ATM row missing a side"
        assert r["call"]["delta"] is not None, "no greeks"
        return (f"{len(c['rows'])} strikes, ATM {c['atm_strike']}, "
                f"call Δ {r['call']['delta']:.3f}")

    @check("ATM call delta is near 0.5")
    def _():
        c = chain.chain(SYM, exp, strikes=6)
        d = [r for r in c["rows"] if r["is_atm"]][0]["call"]["delta"]
        assert 0.30 < d < 0.70, f"ATM call delta {d} is implausible"
        return f"Δ {d:.3f}"

    @check("OCC symbols round-trip")
    def _():
        s = "SPY260928P00550000"
        p = chain.parse_occ(s)
        assert chain.build_occ(p.root, p.expiration, p.type, p.strike) == s, "round-trip broke"
        return s

    print("\n\033[1m3. Payoff math vs closed-form answers\033[0m")
    c = chain.chain(SYM, exp, strikes=8)
    ks = [r["strike"] for r in c["rows"]]
    atm_i = ks.index(c["atm_strike"])
    spot = c["underlying"]["price"]

    @check("bull call spread: max profit == width - debit")
    def _():
        lo, hi = ks[atm_i - 2], ks[atm_i + 2]
        p = orders.preview("bull_call_spread", SYM, [lo, hi], [exp])
        a = p["analytics"]
        want = round(((hi - lo) - a["net_per_spread"]) * 100, 2)
        assert abs(a["max_profit"] - want) < 0.5, f"got {a['max_profit']}, expected {want}"
        return f"width {hi-lo}, debit {a['net_per_spread']:.2f} -> max ${a['max_profit']:.0f}"

    @check("bull call spread: breakeven == lower strike + debit")
    def _():
        lo, hi = ks[atm_i - 2], ks[atm_i + 2]
        p = orders.preview("bull_call_spread", SYM, [lo, hi], [exp])
        a = p["analytics"]
        want = lo + a["net_per_spread"]
        assert len(a["breakevens"]) == 1, f"{len(a['breakevens'])} breakevens"
        assert abs(a["breakevens"][0] - want) < 0.05, f"got {a['breakevens'][0]}, expected {want:.2f}"
        return f"BE {a['breakevens'][0]:.2f}"

    @check("iron condor: max loss == wing width - credit, two breakevens")
    def _():
        s = [ks[atm_i - 4], ks[atm_i - 2], ks[atm_i + 2], ks[atm_i + 4]]
        p = orders.preview("iron_condor", SYM, s, [exp])
        a = p["analytics"]
        credit = -a["net_per_spread"]
        want = round(((s[1] - s[0]) - credit) * 100, 2)
        assert a["direction"] == "credit", "condor should be a credit"
        assert abs(abs(a["max_loss"]) - want) < 0.5, f"got {a['max_loss']}, expected -{want}"
        assert len(a["breakevens"]) == 2, f"{len(a['breakevens'])} breakevens"
        return f"credit {credit:.2f}, max loss ${a['max_loss']:.0f}"

    @check("long call profit is unbounded; long put is bounded at S=0")
    def _():
        k = ks[atm_i]
        cp = orders.preview("long_call", SYM, [k], [exp])["analytics"]
        pp = orders.preview("long_put", SYM, [k], [exp])["analytics"]
        assert cp["profit_unbounded"], "long call should be unbounded"
        assert not pp["profit_unbounded"], "long put should be bounded"
        want = (k - pp["net_per_spread"]) * 100
        assert abs(pp["max_profit"] - want) < 1, f"put max {pp['max_profit']}, expected {want:.0f}"
        return f"put max ${pp['max_profit']:,.0f} at S=0"

    @check("naked short call reports UNLIMITED loss")
    def _():
        p = orders.preview("short_call", SYM, [ks[atm_i + 3]], [exp])
        assert p["analytics"]["loss_unbounded"], "should be unbounded"
        assert any("undefined risk" in w for w in p["warnings"]), "no risk warning"
        return "flagged"

    @check("calendar declines payoff-at-expiry but still prices")
    def _():
        far = next(e["date"] for e in exps if e["date"] > exp and e["dte"] > 20)
        a = orders.preview("call_calendar", SYM, [ks[atm_i]], [exp, far])["analytics"]
        assert not a["valid"], "should refuse"
        assert "payoff_curve" not in a, "should not draw a curve"
        assert a["net_per_spread"] is not None, "should still price"
        assert a["greeks"]["delta"] is not None, "should still give greeks"
        return f"net {a['net_per_spread']:.2f}, refused curve"

    print("\n\033[1m4. Full strategy catalog (30)\033[0m")
    pick = {1: [0], 2: [-3, 3], 3: [-4, 0, 4], 4: [-6, -3, 3, 6]}
    far = next(e["date"] for e in exps if e["date"] > exp and e["dte"] > 20)
    bad = []
    for st in strategies.STRATEGIES:
        try:
            s = [ks[atm_i + o] for o in pick[st.strikes_needed]]
            e = [exp] if st.expiries_needed == 1 else [exp, far]
            a = orders.preview(st.id, SYM, s, e)["analytics"]
            assert a["net_per_spread"] is not None
        except Exception as ex:
            bad.append(f"{st.id}: {ex}")

    @check("every strategy previews without error")
    def _():
        assert not bad, "\n        ".join(bad)
        return f"{len(strategies.STRATEGIES)}/{len(strategies.STRATEGIES)} priced"

    print("\n\033[1m5. Safety guards\033[0m")

    @check("submit() refuses without confirm")
    def _():
        legs = orders.build_legs("long_call", SYM, [ks[atm_i]], [exp])
        req = orders.build_order(legs, 1, order_type="limit", limit_price=1.0)
        try:
            orders.submit(req, confirm=False)
        except orders.OrderError:
            return "refused"
        raise AssertionError("submit went through without confirm!")

    @check("close_position() refuses without confirm")
    def _():
        try:
            orders.close_position("SPY", confirm=False)
        except orders.OrderError:
            return "refused"
        raise AssertionError("close went through without confirm!")

    @check("flatten() without confirm is a dry run")
    def _():
        r = orders.flatten(confirm=False)
        assert r["dry_run"] is True, "not a dry run"
        return f"would close {len(r['would_close'])}"

    @check("wrong strike count rejected")
    def _():
        try:
            orders.build_legs("iron_condor", SYM, [ks[0], ks[1]], [exp])
        except orders.OrderError:
            return "rejected"
        raise AssertionError("accepted 2 strikes for a 4-strike strategy")

    @check("duplicate strikes rejected")
    def _():
        try:
            orders.build_legs("bull_call_spread", SYM, [ks[0], ks[0]], [exp])
        except orders.OrderError:
            return "rejected"
        raise AssertionError("accepted duplicate strikes")

    @check("duplicate expirations rejected")
    def _():
        try:
            orders.build_legs("call_calendar", SYM, [ks[0]], [exp, exp])
        except orders.OrderError:
            return "rejected"
        raise AssertionError("accepted duplicate expirations")

    @check("limit order without a price rejected")
    def _():
        legs = orders.build_legs("long_call", SYM, [ks[atm_i]], [exp])
        try:
            orders.build_order(legs, 1, order_type="limit", limit_price=None)
        except orders.OrderError:
            return "rejected"
        raise AssertionError("accepted a limit order with no price")

    @check("multi-leg order builds as MLEG with correct legs")
    def _():
        s = [ks[atm_i - 4], ks[atm_i - 2], ks[atm_i + 2], ks[atm_i + 4]]
        legs = orders.build_legs("iron_condor", SYM, s, [exp])
        req = orders.build_order(legs, 2, order_type="limit", limit_price=1.5)
        assert str(req.order_class).endswith("MLEG"), f"class is {req.order_class}"
        assert len(req.legs) == 4, f"{len(req.legs)} legs"
        assert req.qty == 2, f"qty {req.qty}"
        from math import gcd
        from functools import reduce
        assert reduce(gcd, [int(l.ratio_qty) for l in req.legs]) == 1, "ratios not in lowest terms"
        return "4 legs, qty 2, GCD 1"

    print("\n\033[1m6. Kill-switch gates (isolated state dir)\033[0m")
    import tempfile
    from atrade import gates as _g

    _real_dir, _real_path = _g.STATE_DIR, _g.STATE_PATH
    _tmp = Path(tempfile.mkdtemp(prefix="gatetest-"))
    _g.STATE_DIR, _g.STATE_PATH = _tmp, _tmp / "gates.json"
    try:
        @check("no state file -> everything closed")
        def _():
            assert not _g.check("live").allowed and not _g.check("paper").allowed
            return "fail-closed"

        @check("bootstrap creates a CLOSED file")
        def _():
            _g.bootstrap()
            assert not _g.check("live").allowed
            return "closed"

        @check("ONE live gate does not open live")
        def _():
            _g.open_gate("live_a")
            assert not _g.check("live").allowed, "one gate opened live!"
            return "still blocked"

        @check("BOTH live gates open live")
        def _():
            _g.open_gate("live_b")
            assert _g.check("live").allowed
            return "open"

        @check("turning either gate off kills live")
        def _():
            _g.close_gate("live_b")
            assert not _g.check("live").allowed
            _g.open_gate("live_b"); _g.close_gate("live_a")
            assert not _g.check("live").allowed
            return "both directions"

        @check("kill() shuts everything at once")
        def _():
            _g.open_gate("live_a"); _g.open_gate("live_b")
            assert _g.check("live").allowed
            _g.kill(reason="selftest", source="test")
            assert not _g.check("live").allowed
            return "killed"

        @check("deadman: an arm expires on its own")
        def _():
            _g.open_gate("live_a", ttl=1); _g.open_gate("live_b", ttl=1)
            assert _g.check("live").allowed
            time.sleep(1.2)
            assert not _g.check("live").allowed, "expired arm still live!"
            return "auto-disarmed"

        @check("corrupt state file fails closed")
        def _():
            _g.STATE_PATH.write_text("{ not json")
            assert not _g.check("live").allowed and not _g.check("paper").allowed
            return "closed"

        @check("forged future timestamp rejected")
        def _():
            # the previous check left a corrupt file on purpose; bootstrap()
            # correctly refuses to overwrite one, so clear it first
            _g.STATE_PATH.unlink(missing_ok=True)
            _g.bootstrap()
            st = json.loads(_g.STATE_PATH.read_text())
            fut = time.time() + 99999
            st["live_a"] = {"on": True, "since": fut, "expires_at": None}
            st["live_b"] = {"on": True, "since": fut, "expires_at": None}
            _g.STATE_PATH.write_text(json.dumps(st))
            assert not _g.check("live").allowed, "accepted a forged timestamp!"
            return "rejected"

        @check("closing a position survives a full kill")
        def _():
            _g.kill(reason="selftest", source="test")
            assert _g.check("live", intent="close").allowed, \
                "the kill switch trapped the user in their position"
            return "exit always permitted"

        @check("remote kill token is constant-time compared")
        def _():
            from atrade import killswitch as _k
            import inspect
            src = inspect.getsource(_k.verify_token)
            assert "compare_digest" in src, "token compared with =="
            return "hmac.compare_digest"
    finally:
        _g.STATE_DIR, _g.STATE_PATH = _real_dir, _real_path
        import shutil; shutil.rmtree(_tmp, ignore_errors=True)

    print("\n\033[1m7. Plugin system\033[0m")
    from atrade import plugins as _p

    @check("plugins discovered and loaded")
    def _():
        r = _p.REGISTRY.load(reload=True)
        assert r.plugins, "no plugins found"
        broken = [n for n, i in r.plugins.items() if i.error]
        assert not broken, f"plugins with errors: {broken}"
        return f"{len(r.plugins)} loaded, {len(r.risk_rules)} risk rules"

    @check("a risk rule vetoes an oversized order")
    def _():
        r = _p.registry()
        v = r.check_risk(mode="paper", source="test", symbol="SPY", qty=999,
                         legs=[{"ratio": 1, "symbol": "X", "bid": 1, "ask": 1.1, "mid": 1.05}],
                         analytics={"net_cash": 5, "capital_at_risk": 5},
                         strategy={"name": "T", "risk": "defined"})
        assert v, "999 contracts was not vetoed"
        return v[0].rule

    @check("undefined risk is blocked on live but not paper")
    def _():
        r = _p.registry()
        args = dict(symbol="SPY", qty=1,
                    legs=[{"ratio": 1, "symbol": "X", "bid": 1, "ask": 1.1, "mid": 1.05}],
                    analytics={"net_cash": 5, "capital_at_risk": 5, "loss_unbounded": True},
                    strategy={"name": "Short Call", "risk": "undefined"}, source="test")
        live = r.check_risk(mode="live", **args)
        paper = r.check_risk(mode="paper", **args)
        assert any("undefined" in v.message.lower() for v in live), "not blocked on live"
        assert not any("undefined" in v.message.lower() for v in paper), "blocked on paper too"
        return "live blocked, paper allowed"

    @check("a risk rule that raises counts as a veto")
    def _():
        reg = _p.Registry()
        def boom(**kw):
            raise RuntimeError("kaboom")
        reg.risk_rules.append(("test:boom", boom))
        v = reg.check_risk(mode="paper")
        assert v and "kaboom" in v[0].message, "a raising rule did not veto"
        return "fails closed"

    print("\n\033[1m8. Analytics\033[0m")
    from atrade import analytics as _a

    @check("prob_above matches Black-Scholes N(d2)")
    def _():
        S, K, sg, T, r = 100.0, 110.0, 0.25, 0.5, _a.RISK_FREE
        d2 = (math.log(S / K) + (r - 0.5 * sg * sg) * T) / (sg * math.sqrt(T))
        bs = 0.5 * (1 + math.erf(d2 / math.sqrt(2)))
        mine = _a.prob_above(K, S, sg, T, r)
        assert abs(bs - mine) < 1e-9, f"{bs} vs {mine}"
        return f"diff {abs(bs-mine):.1e}"

    @check("long call POP == P(S > breakeven)")
    def _():
        legs = [{"side": "buy", "ratio": 1, "type": "call", "strike": 100.0}]
        p = _a.structure_probabilities(legs, 4.0, 1, 100.0, 0.25, 182, None, -400.0)
        exact = _a.prob_above(104.0, 100.0, 0.25, 182 / 365) * 100
        assert abs(p["pop"] - exact) < 0.6, f"{p['pop']} vs {exact}"
        return f"POP {p['pop']}% vs exact {exact:.1f}%"

    @check("iron condor POP == P(between breakevens)")
    def _():
        legs = [{"side": "buy", "ratio": 1, "type": "put", "strike": 90.0},
                {"side": "sell", "ratio": 1, "type": "put", "strike": 95.0},
                {"side": "sell", "ratio": 1, "type": "call", "strike": 105.0},
                {"side": "buy", "ratio": 1, "type": "call", "strike": 110.0}]
        p = _a.structure_probabilities(legs, -1.5, 1, 100.0, 0.25, 30, 150.0, -350.0)
        exact = (_a.prob_above(93.5, 100, 0.25, 30 / 365) -
                 _a.prob_above(106.5, 100, 0.25, 30 / 365)) * 100
        assert abs(p["pop"] - exact) < 1.0, f"{p['pop']} vs {exact}"
        assert p["prob_max_profit"] <= p["pop"] + 0.5, "P(max win) exceeded POP"
        return f"POP {p['pop']}% vs exact {exact:.1f}%"

    @check("expected move == S * sigma * sqrt(T)")
    def _():
        p = _a.structure_probabilities(
            [{"side": "buy", "ratio": 1, "type": "call", "strike": 100.0}],
            2.0, 1, 100.0, 0.25, 30, None, -200.0)
        want = 100 * 0.25 * math.sqrt(30 / 365)
        assert abs(p["expected_move_1sd"] - want) < 0.01
        return f"±{p['expected_move_1sd']}"

    @check("prob_touch >= prob of finishing beyond")
    def _():
        pt = _a.prob_touch(110, 100, 0.25, 0.25)
        pf = _a.prob_above(110, 100, 0.25, 0.25, r=0.0)
        assert pt >= pf, f"touch {pt} < finish {pf}"
        return f"{pt*100:.1f}% vs {pf*100:.1f}%"

    @check("FIFO round trips reconstruct and reconcile")
    def _():
        rt = _a.round_trips()
        st = rt["stats"]
        if not st.get("count"):
            return "no closed trades on this account yet"
        total = round(sum(t["pl"] for t in rt["trades"]), 2)
        assert abs(total - st["realised_pl"]) < 0.02, \
            f"sum of trades {total} != realised {st['realised_pl']}"
        assert st["wins"] + st["losses"] + st["breakeven"] == st["count"], "counts do not add up"
        return f"{st['count']} trades, realised {st['realised_pl']}"

    @check("win rate and profit factor are internally consistent")
    def _():
        st = _a.round_trips()["stats"]
        if not st.get("count"):
            return "skipped — no closed trades"
        assert abs(st["win_rate_pct"] - st["wins"] / st["count"] * 100) < 0.11
        if st.get("profit_factor") is not None:
            want = st["gross_profit"] / abs(st["gross_loss"])
            assert abs(st["profit_factor"] - want) < 0.02
        return f"{st['win_rate_pct']}% / PF {st.get('profit_factor')}"

    @check("equity curve drawdown is never positive")
    def _():
        cv = _a.equity_curve("1M")
        if cv.get("error"):
            return f"skipped — {cv['error']}"
        assert all(p["drawdown"] <= 1e-9 for p in cv["points"]), "positive drawdown"
        assert cv["max_drawdown"] <= 0
        return f"max DD {cv['max_drawdown']} ({cv['max_drawdown_pct']}%)"

    @check("symbol search ranks exact matches first")
    def _():
        from atrade import chain as _c
        r = _c.search_symbols("SPY", 5)
        assert r and r[0]["symbol"] == "SPY", f"got {r[0]['symbol'] if r else None}"
        named = _c.search_symbols("nvid", 5)
        assert any(x["symbol"] == "NVDA" for x in named), "name search missed NVDA"
        return "exact + name match"

    @check("annualised ROC is suppressed on very short expiries")
    def _():
        import inspect
        src = inspect.getsource(_a.score_structure)
        assert "dte >= 5" in src, "short-DTE guard missing"
        return "guarded"

    print("\n\033[1m9. Launcher / port handling\033[0m")
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("desk_serve", Path(__file__).with_name("serve.py"))
    _serve = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_serve)

    @check("distinguishes our desk from a stranger on the port")
    def _():
        import socket as _s
        with _s.socket() as sock:
            sock.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            assert _serve.port_busy("127.0.0.1", port), "busy port not detected"
            assert _serve.desk_identity("127.0.0.1", port) is None, \
                "a non-desk socket was identified as a desk"
        return "busy != ours"

    @check("free port reports as free")
    def _():
        import socket as _s
        with _s.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        assert not _serve.port_busy("127.0.0.1", port)
        return "closed port detected"

    @check("stop_desk refuses to kill a process it does not own")
    def _():
        import socket as _s
        with _s.socket() as sock:
            sock.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            ok, msg = _serve.stop_desk("127.0.0.1", port, timeout=1.0)
            assert not ok, "it agreed to kill a foreign process!"
            assert "not an Alpaca desk" in msg, msg
            # and the socket must still be usable
            sock.getsockname()
        return "refused"

    if use_api:
        print("\n\033[1m10. HTTP API (server must be running)\033[0m")
        import urllib.error
        import urllib.request
        B = "http://127.0.0.1:8787"

        def post(p, b):
            r = urllib.request.Request(B + p, data=json.dumps(b).encode(),
                                       headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=30) as f:
                    return f.status, json.load(f)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)

        @check("GET /api/session")
        def _():
            with urllib.request.urlopen(B + "/api/session", timeout=10) as f:
                d = json.load(f)
            return f"{d['mode']} {d['key']}"

        @check("GET / serves the GUI")
        def _():
            with urllib.request.urlopen(B + "/", timeout=10) as f:
                html = f.read().decode()
            assert "Alpaca Options Desk" in html, "wrong page"
            assert "/static/app.js" in html, "app.js not referenced"
            return f"{len(html)} bytes"

        @check("POST /api/order without confirm returns 400")
        def _():
            code, d = post("/api/order", {"strategy": "long_call", "symbol": SYM,
                                          "strikes": [ks[atm_i]], "expirations": [exp],
                                          "qty": 1, "limit_price": 1.0})
            assert code == 400, f"got HTTP {code} -- AN ORDER MAY HAVE BEEN PLACED"
            return d.get("detail", "")[:40]

        @check("remote kill endpoint rejects a bad token")
        def _():
            try:
                urllib.request.urlopen(B + "/api/kill/wrong-token", timeout=10)
            except urllib.error.HTTPError as e:
                assert e.code == 403, f"got {e.code}, expected 403"
                return "403"
            raise AssertionError("a bad token was accepted!")

        @check("POST /api/gates/open is not reachable without a gate name")
        def _():
            code, d = post("/api/gates/open", {"gate": "nonsense"})
            assert code == 400, f"got {code}"
            return d.get("detail", "")[:40]

        @check("GET /api/symbols returns suggestions")
        def _():
            with urllib.request.urlopen(B + "/api/symbols?q=SP&limit=5", timeout=20) as f:
                d = json.load(f)
            assert d and d[0]["symbol"].startswith("SP"), d[:1]
            return f"{len(d)} results"

        @check("POST /api/score returns a full scorecard")
        def _():
            code, d = post("/api/score", {"strategy": "bull_call_spread", "symbol": SYM,
                                          "strikes": [ks[atm_i - 2], ks[atm_i + 2]],
                                          "expirations": [exp], "qty": 1})
            assert code == 200, d
            for key in ("probability", "liquidity", "volatility", "verdict", "dollar_greeks"):
                assert key in d, f"missing {key}"
            return f"POP {d['probability'].get('pop')}%"

        @check("GET /api/portfolio returns all sections")
        def _():
            with urllib.request.urlopen(B + "/api/portfolio?period=1M", timeout=60) as f:
                d = json.load(f)
            for key in ("account", "open", "closed", "combined", "curve", "greeks"):
                assert key in d, f"missing {key}"
            return f"{d['open']['positions']} open, {d['closed'].get('count', 0)} closed"

        @check("paper gate is open by default")
        def _():
            with urllib.request.urlopen(B + "/api/gates", timeout=15) as f:
                d = json.load(f)
            assert d["paper_ok"], "paper gate is not open"
            assert not d["live"], "live must NOT default open"
            return "paper open, live shut"

        @check("closed market queues instead of erroring")
        def _():
            with urllib.request.urlopen(B + "/api/clock", timeout=15) as f:
                if json.load(f)["is_open"]:
                    return "skipped — market is open"
            code, d = post("/api/order", {
                "strategy": "long_call", "symbol": SYM, "strikes": [ks[atm_i]],
                "expirations": [exp], "qty": 1, "order_type": "limit",
                "limit_price": 0.05, "confirm": True, "source": "selftest"})
            if code != 200:
                raise AssertionError(f"order refused while closed: {d}")
            oid = d.get("id")
            try:
                assert d.get("queued_for_next_open") is True, "not flagged as queued"
                assert d.get("intent") == "open", d.get("intent")
                # Alpaca rejects options MARKET orders outside RTH, so the queued
                # order must be a marketable LIMIT, never a market order.
                assert d.get("limit_price"), "queued order has no limit price"
            finally:
                if oid:
                    urllib.request.urlopen(urllib.request.Request(
                        B + "/api/order/" + oid, method="DELETE"), timeout=20).read()
            return f"queued @ {d['limit_price']}, then cancelled"

        @check("hand-picked PUT legs stay puts")
        def _():
            # The bug this guards: chain cells carried only a strike, so clicking
            # a put handed you the corresponding call.
            c = chain.chain(SYM, exp, strikes=6)
            rows = [r for r in c["rows"] if r["put"] and r["call"]]
            assert len(rows) >= 2, "need two rows with both sides"
            lo, hi = rows[0], rows[1]
            code, d = post("/api/preview", {"legs": [
                {"symbol": hi["put"]["symbol"], "side": "sell", "ratio": 1},
                {"symbol": lo["put"]["symbol"], "side": "buy", "ratio": 1}], "qty": 1})
            assert code == 200, d
            types = {l["type"] for l in d["legs"]}
            assert types == {"put"}, f"expected only puts, got {types}"
            sides = {(l["side"], l["strike"]) for l in d["legs"]}
            assert ("sell", hi["strike"]) in sides, sides
            assert ("buy", lo["strike"]) in sides, sides
            return f"2 puts, sides preserved ({d['analytics']['direction']})"

        @check("explicit legs reject a mixed underlying")
        def _():
            code, d = post("/api/preview", {"legs": [
                {"symbol": "SPY260928P00760000", "side": "buy", "ratio": 1},
                {"symbol": "QQQ260928P00500000", "side": "sell", "ratio": 1}], "qty": 1})
            assert code == 400, f"accepted a mixed-underlying combo: {d}"
            return "rejected"

        @check("explicit legs reject a duplicate contract")
        def _():
            code, d = post("/api/preview", {"legs": [
                {"symbol": "SPY260928P00760000", "side": "buy", "ratio": 1},
                {"symbol": "SPY260928P00760000", "side": "sell", "ratio": 1}], "qty": 1})
            assert code == 400, f"accepted a duplicate contract: {d}"
            return "rejected"

        @check("order audit records attribution")
        def _():
            with urllib.request.urlopen(B + "/api/orders/audit?limit=20", timeout=15) as f:
                rows = json.load(f)
            assert rows, "audit log is empty"
            assert any(r.get("source") for r in rows), "no source recorded"
            return f"{len(rows)} entries"

        @check("POST /api/flatten without confirm is a dry run")
        def _():
            code, d = post("/api/flatten", {"confirm": False})
            assert code == 200 and d["dry_run"] is True, f"got {code} {d}"
            return f"would close {len(d['would_close'])}"

    print(f"\n\033[1m{len(PASS)} passed, {len(FAIL)} failed\033[0m")
    if FAIL:
        print("\nFailures:")
        for n, e in FAIL:
            print(f"  - {n}: {e}")
    if use_api:
        print("Read-only, except one $0-risk order placed and immediately "
              "cancelled to prove closed-market queueing works.\n")
    else:
        print("No orders were placed.\n")
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main("--api" in sys.argv))
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
