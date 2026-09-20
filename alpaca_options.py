#!/usr/bin/env python3
"""Read-only smoke test: credentials, account, and a near-the-money SPY chain.

This replaces the original straight-line script, which had two serious bugs:

  1. It passed ``underlying_symbol=["SPY"]`` to GetOptionContractsRequest. The
     real field is ``underlying_symbols`` (plural), and pydantic silently drops
     unknown kwargs -- so the request actually asked for every active American
     put in the market and ``contracts[0]`` was whatever sorted first
     alphabetically. It printed "Getting SPY Put Options" and bought Alcoa.

  2. It submitted a market order on every run, unconditionally, with no
     confirmation and no dry run. Importing the module placed a trade.

Nothing here places an order. To trade, run the GUI:  python serve.py --open
"""
from __future__ import annotations

# Hand over to .venv's interpreter before importing anything third-party,
# so `python3 alpaca_options.py` works from a shell that never activated the venv.
import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
from atrade_bootstrap import ensure_venv as _ensure_venv
_ensure_venv(__file__, needs="alpaca")

import sys

from atrade import chain, orders
from atrade.config import ConfigError


def main() -> int:
    try:
        a = orders.account()
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"could not reach Alpaca: {e}", file=sys.stderr)
        return 1

    print("=== Account ===")
    print(f"  id             {a['id']}")
    print(f"  mode           {'PAPER' if a['paper'] else 'LIVE'}   status {a['status']}")
    print(f"  equity         ${a['equity']:,.2f}")
    print(f"  cash           ${a['cash']:,.2f}")
    print(f"  options BP     ${a['options_buying_power']:,.2f}   level {a['options_trading_level']}")

    c = orders.clock()
    print(f"\n=== Market ===\n  {'OPEN' if c['is_open'] else 'CLOSED'}"
          f"   next open {c['next_open']}")

    symbol = sys.argv[1].upper() if len(sys.argv) > 1 else "SPY"
    exps = chain.expirations(symbol)
    if not exps:
        print(f"\nNo option expirations found for {symbol}.")
        return 1

    target = next((e for e in exps if e["dte"] >= 7), exps[-1])
    data = chain.chain(symbol, target["date"], strikes=4)
    spot = data["underlying"]["price"]

    print(f"\n=== {symbol} {target['date']} ({target['dte']}d)  spot {spot:.2f} ===")
    print(f"  {'strike':>8} {'call bid':>9} {'call ask':>9} {'Δ':>7} "
          f"{'put bid':>9} {'put ask':>9} {'Δ':>7}")
    for r in data["rows"]:
        cc, pp = r["call"] or {}, r["put"] or {}
        flag = " <- ATM" if r["is_atm"] else ""
        def g(d, k):
            v = d.get(k)
            return f"{v:>9.2f}" if isinstance(v, (int, float)) else f"{'—':>9}"
        def gd(d):
            v = d.get("delta")
            return f"{v:>7.3f}" if isinstance(v, (int, float)) else f"{'—':>7}"
        print(f"  {r['strike']:>8.2f} {g(cc,'bid')} {g(cc,'ask')} {gd(cc)} "
              f"{g(pp,'bid')} {g(pp,'ask')} {gd(pp)}{flag}")

    pos = orders.positions()
    print(f"\n=== Positions ({len(pos)}) ===")
    for p in pos or []:
        print(f"  {p['symbol']:<22} qty {p['qty']:>6.0f}  "
              f"value ${p['market_value']:>10,.2f}  P/L ${p['unrealized_pl']:>+9,.2f}")
    if not pos:
        print("  none")

    print("\nRead-only: no orders were placed. Run `python serve.py --open` to trade.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
