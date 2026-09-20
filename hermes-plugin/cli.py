"""``hermes trade.ai <subcommand>`` — the terminal face of the options desk."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

import desk_bridge as desk

G = "\033[32m"; R = "\033[31m"; Y = "\033[33m"; D = "\033[2m"; B = "\033[1m"; X = "\033[0m"


def _c(v, s=None):
    s = v if s is None else s
    try:
        return f"{G if float(v) >= 0 else R}{s}{X}"
    except (TypeError, ValueError):
        return str(s)


def _money(v):
    if v is None:
        return "—"
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def _die(msg, code=1):
    print(f"{R}error:{X} {msg}", file=sys.stderr)
    return code


SUBS = [
    ("status",     "account, market clock and gate state"),
    ("chain",      "option chain for a symbol"),
    ("expiries",   "list expirations for a symbol"),
    ("strategies", "list the strategy catalog"),
    ("preview",    "price a structure without placing it"),
    ("place",      "submit an order (subject to the gates)"),
    ("positions",  "open positions"),
    ("orders",     "recent orders"),
    ("close",      "close one position"),
    ("flatten",    "close everything (dry run unless --yes)"),
    ("gate",       "inspect, open, close or kill the trading gates"),
    ("killswitch", "remote kill setup: token, ntfy topic, phone instructions"),
    ("score",      "viability scorecard for a structure (POP, EV, ROC, IV/HV)"),
    ("portfolio",  "performance: P&L, win rate, drawdown, greeks"),
    ("trades",     "closed round trips"),
    ("symbols",    "search tickers"),
    ("completion", "print a shell completion script"),
    ("plugins",    "desk plugins"),
    ("serve",      "start the desk web GUI"),
    ("open",       "open the desk GUI in a browser"),
]


def register_cli(sp: argparse.ArgumentParser) -> None:
    subs = sp.add_subparsers(dest="tradeai_command")
    p = {n: subs.add_parser(n, help=h) for n, h in SUBS}

    p["chain"].add_argument("symbol")
    p["chain"].add_argument("--exp", "-e", default=None, help="YYYY-MM-DD")
    p["chain"].add_argument("--strikes", "-n", type=int, default=8)
    p["expiries"].add_argument("symbol")
    p["strategies"].add_argument("--group", default=None)

    for n in ("preview", "place"):
        p[n].add_argument("strategy", help="strategy id, e.g. iron_condor")
        p[n].add_argument("symbol")
        p[n].add_argument("strikes", nargs="+", type=float)
        p[n].add_argument("--exp", "-e", nargs="+", required=True, help="YYYY-MM-DD ...")
        p[n].add_argument("--qty", "-q", type=int, default=1)
    p["place"].add_argument("--limit", "-l", type=float, default=None, help="net limit price")
    p["place"].add_argument("--market", action="store_true", help="market order instead of limit")
    p["place"].add_argument("--tif", default="day", choices=("day", "gtc"))
    p["place"].add_argument("--yes", "-y", action="store_true", help="skip the confirmation prompt")

    p["score"].add_argument("strategy"); p["score"].add_argument("symbol")
    p["score"].add_argument("strikes", nargs="+", type=float)
    p["score"].add_argument("--exp", "-e", nargs="+", required=True)
    p["score"].add_argument("--qty", "-q", type=int, default=1)
    p["portfolio"].add_argument("--period", "-p", default="1M",
                                choices=("1W", "1M", "3M", "1Y"))
    p["trades"].add_argument("--limit", "-n", type=int, default=20)
    p["symbols"].add_argument("query", nargs="?", default="")
    p["symbols"].add_argument("--limit", "-n", type=int, default=12)
    p["completion"].add_argument("shell", nargs="?", default="bash",
                                 choices=("bash", "zsh"))

    p["orders"].add_argument("--status", default="all", choices=("all", "open", "closed"))
    p["orders"].add_argument("--limit", type=int, default=15)
    p["close"].add_argument("symbol")
    p["close"].add_argument("--yes", "-y", action="store_true")
    p["flatten"].add_argument("--yes", "-y", action="store_true", help="actually close everything")

    gsub = p["gate"].add_subparsers(dest="gate_action")
    gsub.add_parser("status", help="show gate state")
    gsub.add_parser("audit", help="gate audit log")
    gsub.add_parser("kill", help="shut both live gates now")
    for a in ("open", "close", "renew"):
        g = gsub.add_parser(a, help=f"{a} a gate")
        g.add_argument("gate", choices=("paper", "live_a", "live_b"))
        if a in ("open", "renew"):
            g.add_argument("--ttl", type=int, default=None, help="seconds before auto-disarm")

    ksub = p["killswitch"].add_subparsers(dest="ks_action")
    ksub.add_parser("setup", help="show your token, ntfy topic and phone instructions")
    ksub.add_parser("test", help="fire the kill path end to end")

    p["serve"].add_argument("--port", type=int, default=8787)
    p["serve"].add_argument("--background", "-b", action="store_true")

    sp.set_defaults(func=tradeai_command)


# ------------------------------------------------------------- commands ----

def _cmd_status(a):
    s = desk.account(); c = desk.clock(); g = desk.gates()
    mode = g["mode"].upper()
    tag = f"{R}{B}LIVE{X}" if mode == "LIVE" else f"{G}PAPER{X}"
    print(f"\n  {B}Alpaca Options Desk{X}  [{tag}]  account {s['account_number']}")
    print(f"  equity {B}{_money(s['equity'])}{X}   cash {_money(s['cash'])}   "
          f"options BP {_money(s['options_buying_power'])}   level {s['options_trading_level']}")
    print(f"  day P/L {_c(s['day_pl'], _money(s['day_pl']))}")
    print(f"\n  market: {G+'OPEN'+X if c['is_open'] else D+'closed'+X}"
          f"   next open {c['next_open'][:16].replace('T', ' ')}")
    print(f"\n  {B}gates{X}")
    for k, label in (("paper", "paper "), ("live_a", "live 1"), ("live_b", "live 2")):
        gg = g[k]
        dot = f"{G}●{X}" if gg["on"] else f"{D}○{X}"
        left = f"  {Y}{gg['seconds_left']}s left{X}" if gg["on"] and gg["seconds_left"] else ""
        print(f"    {dot} {label}  {gg['why']}{left}")
    can = g["paper_ok"] if g["mode"] == "paper" else g["live"]
    print(f"\n  orders right now: {G+'PERMITTED'+X if can else R+'BLOCKED'+X}\n")
    return 0


def _cmd_expiries(a):
    for e in desk.expirations(a.symbol):
        print(f"  {e['date']}  {e['dte']:>4}d  {e['weekday']}")
    return 0


def _cmd_chain(a):
    if not a.exp:
        exps = desk.expirations(a.symbol)
        if not exps:
            return _die(f"no expirations for {a.symbol}")
        a.exp = exps[0]["date"]
        print(f"{D}(no --exp given, using {a.exp}){X}")
    c = desk.chain(a.symbol, a.exp, a.strikes)
    u = c["underlying"]["price"]
    print(f"\n  {B}{c['symbol']}{X}  {u:.2f}   exp {c['expiration']} ({c['dte']}d)\n")
    print(f"  {'bid':>7}{'ask':>8}{'Δ':>8}{'IV':>7}  │{'STRIKE':^10}│{'bid':>8}{'ask':>8}{'Δ':>8}{'IV':>7}")
    print("  " + "─" * 74)
    for r in c["rows"]:
        cc, pp = r["call"] or {}, r["put"] or {}
        f = lambda d, k, w=8, p=2: (f"{d[k]:>{w}.{p}f}" if isinstance(d.get(k), (int, float)) else f"{'—':>{w}}")
        mark = f"{Y}►{X}" if r["is_atm"] else " "
        print(f" {mark}{f(cc,'bid',7)}{f(cc,'ask')}{f(cc,'delta',8,3)}{f(cc,'iv',7,1)}  │"
              f"{r['strike']:^10.2f}│{f(pp,'bid')}{f(pp,'ask')}{f(pp,'delta',8,3)}{f(pp,'iv',7,1)}")
    print()
    return 0


def _cmd_strategies(a):
    cat = desk.strategies()
    group = None
    for s in cat:
        if a.group and s["group"].lower() != a.group.lower():
            continue
        if s["group"] != group:
            group = s["group"]
            print(f"\n  {B}{group}{X}")
        risk = f"{R}undefined{X}" if s["risk"] == "undefined" else "defined  "
        print(f"    {s['id']:<22} {s['name']:<26} {s['outlook']:<10} {s['net']:<7} {risk} "
              f"{s['strikes_needed']}k/{s['expiries_needed']}e")
    print()
    return 0


def _show_preview(p):
    an = p["analytics"]
    print(f"\n  {B}{p['strategy']['name']}{X} × {p['qty']}   "
          f"{p['underlying']['symbol']} @ {p['underlying']['price']:.2f}\n")
    for l in p["legs"]:
        side = f"{G}BUY {X}" if l["side"] == "buy" else f"{R}SELL{X}"
        print(f"    {side} {l['ratio']}× {l['symbol']:<22} {l['price']:>7.2f}  "
              f"{D}({l['bid']}/{l['ask']}){X}")
    net = an["net_per_spread"]
    print(f"\n    net {_c(-net, f'{net:+.2f}')} per spread ({an['direction']})   "
          f"cash {_c(-an['net_cash'], _money(an['net_cash']))}")
    if an["valid"]:
        mp = "unlimited" if an["profit_unbounded"] else _money(an["max_profit"])
        ml = f"{R}{B}UNLIMITED{X}" if an["loss_unbounded"] else _money(an["max_loss"])
        print(f"    max profit {G}{mp}{X}   max loss {ml}")
        print(f"    breakeven  {' · '.join(f'{b:.2f}' for b in an['breakevens']) or '—'}"
              f"   risk/reward {an.get('risk_reward') or '—'}")
    else:
        print(f"    {Y}{an['reason']}{X}")
    g = an["greeks"]
    print(f"    greeks     Δ {g['delta']}  Γ {g['gamma']}  Θ {g['theta']}  V {g['vega']}")
    for w in p["warnings"]:
        print(f"    {Y}⚠ {w}{X}")
    print()


def _cmd_preview(a):
    _show_preview(desk.preview(a.strategy, a.symbol, a.strikes, a.exp, a.qty))
    return 0


def _cmd_place(a):
    p = desk.preview(a.strategy, a.symbol, a.strikes, a.exp, a.qty)
    _show_preview(p)
    g = desk.gates()
    can = g["paper_ok"] if g["mode"] == "paper" else g["live"]
    if not can:
        print(f"  {R}{B}BLOCKED{X} — the {g['mode'].upper()} gate is shut.")
        print(f"    paper {g['paper']['why']} · live1 {g['live_a']['why']} · live2 {g['live_b']['why']}")
        print(f"    open it with: {B}hermes trade.ai gate open "
              f"{'paper' if g['mode'] == 'paper' else 'live_a'}{X}\n")
        return 2
    an = p["analytics"]
    lp = a.limit if a.limit is not None else abs(an["net_per_spread"])
    kind = "market" if a.market else f"limit @ net {lp:.2f}"
    tag = f"{R}{B}LIVE MONEY{X}" if g["mode"] == "live" else "paper"
    if not a.yes:
        ml = "UNLIMITED" if an.get("loss_unbounded") else _money(an.get("max_loss"))
        print(f"  About to send on {tag}: {kind}, max loss {ml}")
        try:
            if input("  type 'yes' to send: ").strip().lower() != "yes":
                print("  cancelled — nothing sent.\n")
                return 1
        except (EOFError, KeyboardInterrupt):
            print("\n  cancelled.\n")
            return 1
    try:
        r = desk.place(a.strategy, a.symbol, a.strikes, a.exp, a.qty,
                       "market" if a.market else "limit", None if a.market else lp, a.tif)
    except desk.DeskError as e:
        return _die(str(e), 2)
    print(f"\n  {G}submitted{X} {r['id']}  status {r['status']}\n")
    return 0


def _cmd_positions(a):
    ps = desk.positions()
    if not ps:
        print("  no open positions\n")
        return 0
    print(f"\n  {'symbol':<24}{'qty':>6}{'avg':>9}{'last':>9}{'value':>13}{'P/L':>12}{'dte':>6}")
    print("  " + "─" * 79)
    tot = 0
    for p in ps:
        pl = p["unrealized_pl"] or 0
        tot += pl
        dte = p["dte"] if p["dte"] is not None else "—"
        plc = _c(pl, "{:+.2f}".format(pl))
        print("  {:<24}{:>6.0f}{:>9.2f}{:>9.2f}{:>13}{:>21}{:>6}".format(
            p["symbol"], p["qty"], p["avg_entry_price"], p["current_price"] or 0,
            _money(p["market_value"]), plc, dte))
    print("  " + "─" * 79)
    print("  {:<24}{:>37}{:>21}\n".format("total", "", _c(tot, "{:+.2f}".format(tot))))
    return 0


def _cmd_orders(a):
    for o in desk.orders(a.status, a.limit):
        st = o["status"]
        col = G if st == "filled" else (D if st in ("canceled", "expired", "rejected") else Y)
        print(f"  {(o['submitted_at'] or '')[:16].replace('T', ' ')}  {o['symbol']:<26} "
              f"{(o['side'] or '—'):<5}{(o['qty'] or 0):>4.0f}  {col}{st}{X}")
    return 0


def _cmd_close(a):
    if not a.yes:
        print(f"  This market-closes {B}{a.symbol}{X}.")
        try:
            if input("  type 'yes': ").strip().lower() != "yes":
                print("  cancelled.")
                return 1
        except (EOFError, KeyboardInterrupt):
            return 1
    print(json.dumps(desk.close_position(a.symbol, confirm=True), indent=2))
    return 0


def _cmd_flatten(a):
    r = desk.flatten(confirm=False)
    ps = r["would_close"]
    if not ps:
        print("  nothing to close\n")
        return 0
    tot = sum(p["unrealized_pl"] or 0 for p in ps)
    print(f"\n  would close {len(ps)} position(s):")
    for p in ps:
        pl = p["unrealized_pl"] or 0
        print("    {:<24}{:>6.0f}  {}".format(p["symbol"], p["qty"],
                                              _c(pl, "{:+.2f}".format(pl))))
    print("  realizing {}\n".format(_c(tot, "{:+.2f}".format(tot))))
    if not a.yes:
        print(f"  {D}dry run — re-run with --yes to actually close{X}\n")
        return 0
    try:
        if input(f"  {R}type 'flatten' to confirm: {X}").strip().lower() != "flatten":
            print("  cancelled.\n")
            return 1
    except (EOFError, KeyboardInterrupt):
        return 1
    print(json.dumps(desk.flatten(confirm=True), indent=2))
    return 0


def _cmd_gate(a):
    act = getattr(a, "gate_action", None) or "status"
    if act == "status":
        return _cmd_status(a)
    if act == "audit":
        for e in desk.gate_audit():
            import datetime
            t = datetime.datetime.fromtimestamp(e["at"]).strftime("%Y-%m-%d %H:%M:%S")
            col = R if e["action"] == "KILL" else ""
            print(f"  {t}  {col}{e['action']:<16}{X} {e['source']:<10} {e.get('detail','')}")
        return 0
    if act == "kill":
        r = desk.kill(reason="cli", source="cli")
        print(f"  {R}{B}LIVE KILLED{X} — {r.get('cancelled_orders') or 0} order(s) cancelled\n")
        return 0
    if act == "open":
        if a.gate.startswith("live"):
            print(f"  {R}{B}This is a LIVE MONEY gate.{X}")
            g = desk.gates()
            other = "live_b" if a.gate == "live_a" else "live_a"
            if g[other]["on"]:
                print(f"  {R}The other live gate is already on — this ENABLES LIVE TRADING.{X}")
            try:
                if input("  type 'arm' to continue: ").strip().lower() != "arm":
                    print("  cancelled.\n")
                    return 1
            except (EOFError, KeyboardInterrupt):
                return 1
        desk.gate_open(a.gate, a.ttl)
        print(f"  {G}{a.gate} opened{X}\n")
        return _cmd_status(a)
    if act == "close":
        desk.gate_close(a.gate)
        print(f"  {a.gate} closed\n")
        return 0
    if act == "renew":
        desk.gate_renew(a.gate)
        print(f"  {a.gate} renewed\n")
        return 0
    print("usage: hermes trade.ai gate {status,audit,open,close,renew,kill}")
    return 2


def _cmd_killswitch(a):
    act = getattr(a, "ks_action", None) or "setup"
    cfg = desk.ks_config()
    base = os.getenv("ALPACA_DESK_URL", "http://127.0.0.1:8787")
    if act == "test":
        r = desk.kill(reason="killswitch test", source="cli-test")
        print(f"  kill path fired — live gates now shut, "
              f"{r.get('cancelled_orders') or 0} order(s) cancelled\n")
        return 0

    ntfy = cfg["ntfy"]
    print(f"""
  {B}Remote kill switch{X}

  Four independent ways to stop live trading. All of them only ever turn
  trading OFF, which is why it is safe to expose them.

  {B}1. Webhook{X} — any HTTP client, bookmarkable
     {base}/api/kill/{D}<token>{X}
     token ends in ...{cfg['token_suffix']}   (full token: {B}~/.alpaca-desk/killswitch.json{X})

  {B}2. ntfy{X} — works from your phone, anywhere, no open ports
     topic:  {B}{ntfy['topic']}{X}
     status: {'enabled' if ntfy['enabled'] else R + 'DISABLED — see below' + X}

     On Android:
       a. Install {B}ntfy{X} (F-Droid or Play Store)
       b. Subscribe to the topic above
       c. To kill: publish {B}kill{X} to that topic from the app's send box
       Or put a home-screen shortcut on this URL:
         {ntfy['server']}/{ntfy['topic']}/publish?message=kill

     Enable it by setting ntfy.enabled = true in
       {B}~/.alpaca-desk/killswitch.json{X}
     then restart the desk. The desk connects OUTBOUND, so this works behind
     NAT, on mobile data, anywhere.

  {B}3. Deadman timer{X} — {'on' if cfg['deadman']['enabled'] else 'off'}, polling every {cfg['deadman']['poll_seconds']}s
     A live arm expires by itself (30 min default). If you lose contact with
     this machine entirely, live trading closes on its own.

  {B}4. Local{X}
     hermes trade.ai gate kill        the desk GUI's red KILL button
""")
    return 0


def _cmd_plugins(a):
    d = desk.plugins()
    for p in d["plugins"]:
        flag = "" if p["enabled"] else f" {D}(disabled){X}"
        err = f"  {R}{p['error']}{X}" if p["error"] else ""
        print(f"  {B}{p['name']}{X} v{p['version']}{flag}{err}")
        print(f"    {D}{p['description']}{X}")
        for kind, items in (p.get("provides") or {}).items():
            print(f"    {kind}: {', '.join(items)}")
    print(f"\n  risk rules active: {len(d['risk_rules'])}\n")
    return 0


def _cmd_serve(a):
    if desk.is_up():
        print(f"  desk already running at {desk.DESK_URL}")
        return 0
    if a.background:
        ok = desk.ensure_up()
        print(f"  {'started' if ok else 'failed to start'} at {desk.DESK_URL}")
        return 0 if ok else 1
    os.execv(str(desk.DESK_PY), [str(desk.DESK_PY), str(desk.DESK_ROOT / "serve.py"),
                                 "--port", str(a.port)])


def _cmd_open(a):
    desk.ensure_up()
    import webbrowser
    webbrowser.open(desk.DESK_URL)
    print(f"  opened {desk.DESK_URL}")
    return 0



def _cmd_score(a):
    m = desk.score(a.strategy, a.symbol, a.strikes, a.exp, a.qty)
    p = m.get("probability") or {}
    v = m.get("volatility") or {}
    l = m.get("liquidity") or {}
    print(f"\n  {B}{m['symbol']}{X} @ {m['spot']:.2f}   {a.strategy}   {m['dte']}d   ×{m['qty']}\n")
    ml = f"{R}UNLIMITED{X}" if m.get("loss_unbounded") else _money(m.get("max_loss"))
    mp = "unlimited" if m.get("profit_unbounded") else _money(m.get("max_profit"))
    print(f"    net {_c(-(m['net_cash'] or 0), _money(m['net_cash']))} ({m['direction']})"
          f"   max profit {G}{mp}{X}   max loss {ml}")
    if p.get("model"):
        print(f"\n  {B}probability{X} {D}(lognormal model at expiry){X}")
        print(f"    POP            {_c(p['pop']-50, str(p['pop'])+'%')}")
        if p.get("p50") is not None:
            print(f"    P50 at expiry  {p['p50']}%   {D}(finish >=50% of max profit){X}")
        print(f"    P(max profit)  {p.get('prob_max_profit')}%"
              f"     P(max loss) {p.get('prob_max_loss')}%")
        ev = p.get("expected_value")
        print(f"    expected value {_c(ev, _money(ev))}"
              + (f"   ({m['ev_pct_of_risk']}% of risk)" if m.get("ev_pct_of_risk") is not None else ""))
        print(f"    1sd move       ±{p.get('expected_move_1sd')} ({p.get('expected_move_pct')}%)")
    if m.get("return_on_capital_pct") is not None:
        ann = f"   {m['annualised_roc_pct']}% annualised" if m.get("annualised_roc_pct") else \
              (f"   {D}{m.get('annualised_roc_note','')}{X}" if m.get("annualised_roc_note") else "")
        print(f"\n  {B}capital{X}")
        print(f"    return on capital {G}{m['return_on_capital_pct']}%{X}{ann}")
        if m.get("theta_yield_pct_per_day") is not None:
            print(f"    theta yield       {m['theta_yield_pct_per_day']}%/day"
                  f"   ({_money((m.get('dollar_greeks') or {}).get('theta_per_day'))}/day)")
        if m.get("risk_pct_of_equity") is not None:
            print(f"    risk              {m['risk_pct_of_equity']}% of equity")
    for b in m.get("breakeven_detail") or []:
        print(f"    breakeven {b['price']:.2f}  {b['distance_pct']:+.2f}%  "
              f"{b['sigma']}σ   touch {b['prob_touch_pct']}%")
    if v.get("iv") is not None:
        print(f"\n  {B}volatility{X}   IV {v['iv']}%   HV20 {v.get('hv_20')}%   "
              f"HV60 {v.get('hv_60')}%   ratio {v.get('iv_hv_ratio')}")
        if v.get("verdict"):
            print(f"    {Y}{v['verdict']}{X}")
    print(f"\n  {B}liquidity{X}  grade {l.get('grade')}  ({l.get('score')}/100)"
          f"   worst spread {l.get('worst_spread_pct')}% on {l.get('worst_leg')}")
    vd = m.get("verdict") or {}
    if vd:
        print(f"\n  {G}✓ {', '.join(vd.get('positives') or []) or '—'}{X}")
        print(f"  {R}✗ {', '.join(vd.get('concerns') or []) or '—'}{X}")
    for w in m.get("warnings") or []:
        print(f"  {Y}⚠ {w}{X}")
    print()
    return 0


def _cmd_portfolio(a):
    p = desk.portfolio(a.period)
    acct, o, c, cv, cb = p["account"], p["open"], p["closed"], p["curve"], p["combined"]
    print(f"\n  {B}Performance{X}  ({a.period})\n")
    print(f"    equity          {B}{_money(acct['equity'])}{X}"
          f"   day {_c(acct['day_pl'], _money(acct['day_pl']))}")
    print(f"    total P/L       {_c(cb['total_pl'], _money(cb['total_pl']))}"
          f"   realised {_c(cb['realised_pl'], _money(cb['realised_pl']))}"
          f"   open {_c(cb['unrealised_pl'], _money(cb['unrealised_pl']))}")
    if c.get("count"):
        print(f"\n  {B}closed trades{X}  ({c['count']})")
        print(f"    win rate        {c['win_rate_pct']}%   ({c['wins']}W / {c['losses']}L)")
        print(f"    profit factor   {c.get('profit_factor')}     payoff ratio {c.get('payoff_ratio')}")
        print(f"    expectancy      {_c(c['expectancy'], _money(c['expectancy']))} per trade")
        print(f"    avg win/loss    {G}{_money(c['avg_win'])}{X} / {R}{_money(c['avg_loss'])}{X}")
        bw, wl = c.get("best_win") or {}, c.get("worst_loss") or {}
        print(f"    best win        {G}{_money(bw.get('pl'))}{X}  {bw.get('symbol','')}")
        print(f"    worst loss      {R}{_money(wl.get('pl'))}{X}  {wl.get('symbol','')}")
        print(f"    avg hold        {c.get('avg_hold_days')}d")
    print(f"\n  {B}risk{X}")
    print(f"    max drawdown    {R}{_money(cv.get('max_drawdown'))}{X} "
          f"({cv.get('max_drawdown_pct')}%)   current {_money(cv.get('current_drawdown'))}")
    print(f"    realised DD     {R}{_money(c.get('max_realised_drawdown'))}{X}")
    print(f"    sharpe          {cv.get('sharpe')}    sortino {cv.get('sortino')}"
          f"    ann vol {cv.get('annualised_vol_pct')}%")
    # desk.portfolio() returns the full greeks object; the dollar figures are nested.
    g = (p.get("greeks") or {}).get("dollar_greeks") or {}
    if g:
        print(f"\n  {B}portfolio greeks{X}")
        print(f"    Δ {g.get('delta_shares')} shares   Θ {_money(g.get('theta_per_day'))}/day"
              f"   vega {_money(g.get('vega_per_1vol'))}/vol")
    if p.get("concentration"):
        print(f"\n  {B}exposure{X}")
        for cc in p["concentration"][:6]:
            print(f"    {cc['underlying']:<8} {cc['legs']} leg(s)  {_money(cc['market_value']):>13}"
                  f"   {_c(cc['unrealized_pl'], _money(cc['unrealized_pl']))}"
                  f"   {cc['concentration_pct']}%")
    print()
    return 0


def _cmd_trades(a):
    rt = desk.trades(300)
    ts = rt["trades"][:a.limit]
    if not ts:
        print("  no closed round trips yet\n")
        return 0
    print(f"\n  {'closed':<17}{'symbol':<24}{'dir':<7}{'qty':>5}{'entry':>10}"
          f"{'exit':>10}{'P/L':>12}{'%':>9}{'held':>8}")
    print("  " + "─" * 102)
    for t in ts:
        pl = t["pl"]
        print("  {:<17}{:<24}{:<7}{:>5.0f}{:>10.2f}{:>10.2f}{:>21}{:>9}{:>8}".format(
            (t["closed_at"] or "")[:16].replace("T", " "), t["symbol"], t["direction"],
            t["qty"], t["entry"], t["exit"], _c(pl, "{:+.2f}".format(pl)),
            "—" if t["pl_pct"] is None else "{:+.1f}%".format(t["pl_pct"]),
            "—" if t["held_days"] is None else "{}d".format(t["held_days"])))
    st = rt["stats"]
    print("  " + "─" * 102)
    print(f"  {st['count']} trades   win rate {st['win_rate_pct']}%   "
          f"realised {_c(st['realised_pl'], _money(st['realised_pl']))}   "
          f"PF {st.get('profit_factor')}\n")
    return 0


def _cmd_symbols(a):
    for s in desk.symbols(a.query, a.limit):
        opt = f"{G}opt{X}" if s["has_options"] else "   "
        print(f"  {B}{s['symbol']:<8}{X} {opt}  {s['name'][:50]:<50} {D}{s['exchange']}{X}")
    return 0


_BASH_COMPLETION = r"""# hermes trade.ai completion -- add to ~/.bashrc:
#   source <(hermes trade.ai completion bash)
_trade_ai_complete() {
  local cur prev words cword sub
  cur="${COMP_WORDS[COMP_CWORD]}"
  prev="${COMP_WORDS[COMP_CWORD-1]}"
  local subs="__SUBS__"
  local strategies="__STRATS__"
  # find the trade.ai subcommand (the word after 'trade.ai')
  local i
  for ((i=1; i<COMP_CWORD; i++)); do
    if [[ "${COMP_WORDS[i]}" == "trade.ai" ]]; then sub="${COMP_WORDS[i+1]}"; break; fi
  done
  if [[ -z "$sub" || "$COMP_CWORD" -le 2 ]]; then
    COMPREPLY=($(compgen -W "$subs" -- "$cur")); return
  fi
  case "$sub" in
    preview|place|score)
      if [[ "$prev" == "$sub" ]]; then
        COMPREPLY=($(compgen -W "$strategies" -- "$cur")); return
      fi
      COMPREPLY=($(compgen -W "--exp -e --qty -q --limit -l --market --tif --yes" -- "$cur")); return ;;
    gate)
      COMPREPLY=($(compgen -W "status audit open close renew kill paper live_a live_b --ttl" -- "$cur")); return ;;
    killswitch)
      COMPREPLY=($(compgen -W "setup test" -- "$cur")); return ;;
    portfolio)
      COMPREPLY=($(compgen -W "--period -p 1W 1M 3M 1Y" -- "$cur")); return ;;
    orders)
      COMPREPLY=($(compgen -W "--status all open closed --limit" -- "$cur")); return ;;
    chain)
      COMPREPLY=($(compgen -W "--exp -e --strikes -n" -- "$cur")); return ;;
    flatten|close)
      COMPREPLY=($(compgen -W "--yes -y" -- "$cur")); return ;;
    completion)
      COMPREPLY=($(compgen -W "bash zsh" -- "$cur")); return ;;
    serve)
      COMPREPLY=($(compgen -W "--port --background -b" -- "$cur")); return ;;
  esac
}
complete -F _trade_ai_complete hermes
"""

_ZSH_COMPLETION = r"""# hermes trade.ai completion -- add to ~/.zshrc:
#   source <(hermes trade.ai completion zsh)
_trade_ai() {
  local -a subs strategies
  subs=(__SUBS__)
  strategies=(__STRATS__)
  if (( CURRENT <= 3 )); then
    compadd -- $subs; return
  fi
  case "${words[3]}" in
    preview|place|score)
      if (( CURRENT == 4 )); then compadd -- $strategies
      else compadd -- --exp -e --qty -q --limit -l --market --tif --yes; fi ;;
    gate)       compadd -- status audit open close renew kill paper live_a live_b ;;
    killswitch) compadd -- setup test ;;
    portfolio)  compadd -- --period 1W 1M 3M 1Y ;;
    orders)     compadd -- --status all open closed --limit ;;
    chain)      compadd -- --exp -e --strikes -n ;;
    flatten|close) compadd -- --yes -y ;;
    completion) compadd -- bash zsh ;;
    serve)      compadd -- --port --background ;;
  esac
}
compdef _trade_ai hermes
"""


def _cmd_completion(a):
    """Emit a shell completion script, with the live strategy list baked in."""
    try:
        strats = " ".join(s["id"] for s in desk.strategies())
    except Exception:
        strats = ""
    subs = " ".join(n for n, _ in SUBS)
    tpl = _ZSH_COMPLETION if a.shell == "zsh" else _BASH_COMPLETION
    print(tpl.replace("__SUBS__", subs).replace("__STRATS__", strats))
    return 0


_DISPATCH = {
    "status": _cmd_status, "chain": _cmd_chain, "expiries": _cmd_expiries,
    "strategies": _cmd_strategies, "preview": _cmd_preview, "place": _cmd_place,
    "positions": _cmd_positions, "orders": _cmd_orders, "close": _cmd_close,
    "flatten": _cmd_flatten, "gate": _cmd_gate, "killswitch": _cmd_killswitch,
    "plugins": _cmd_plugins, "serve": _cmd_serve, "open": _cmd_open,
    "score": _cmd_score, "portfolio": _cmd_portfolio, "trades": _cmd_trades,
    "symbols": _cmd_symbols, "completion": _cmd_completion,
}


def tradeai_command(args: argparse.Namespace) -> int:
    sub = getattr(args, "tradeai_command", None)
    if not sub:
        print("usage: hermes trade.ai {" + ",".join(n for n, _ in SUBS) + "}")
        print("\n  " + "\n  ".join(f"{n:<12} {h}" for n, h in SUBS))
        return 2
    fn = _DISPATCH.get(sub)
    if fn is None:
        return _die(f"unknown subcommand '{sub}'", 2)
    # Everything except `serve` needs a live desk; start it rather than erroring.
    if sub not in ("serve", "completion") and not desk.is_up():
        print(f"{D}starting desk…{X}", file=sys.stderr)
        if not desk.ensure_up():
            return _die(f"could not start the desk at {desk.DESK_URL}", 3)
    try:
        return fn(args) or 0
    except desk.DeskDown as e:
        return _die(str(e), 3)
    except desk.DeskError as e:
        return _die(str(e), 1)
