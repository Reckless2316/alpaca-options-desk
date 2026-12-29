# Alpaca Options Desk

A local web GUI for options trading on Alpaca: live chains with greeks, 30
preconfigured multi-leg strategies, payoff analytics, and position/order
management. Paper by default.

```bash
pip install -r requirements.txt
cp .env.example .env        # add your keys
python serve.py --open
```

Opens on <http://127.0.0.1:8787>.

If the port is already taken, the launcher tells you which case it is rather
than dying with a bind traceback:

```bash
python serve.py --status     # what is on this port?
python serve.py --restart    # stop our desk and start fresh
python serve.py --stop       # just stop it
python serve.py --port 8788  # run a second desk alongside
```

`--stop` refuses to kill anything that is not an Alpaca desk, so it can never
take down an unrelated service that happens to hold the port.

## Analytics

**Structure scorecard** (`/api/score`, `hermes trade.ai score`) — everything needed
to judge a trade before placing it:

| | |
|---|---|
| Probability | POP, P50 at expiry, P(max profit), P(max loss), expected value, EV as % of risk |
| Movement | 1σ expected move, breakeven distance in $ / % / σ, probability of touch |
| Capital | return on capital, annualised ROC, θ yield %/day, risk as % of equity |
| Greeks | Δ Γ Θ V per spread and in dollars (Δ$, Θ/day, vega per IV point) |
| Volatility | IV, HV20, HV60, IV/HV ratio with a rich/cheap read |
| Liquidity | A–F grade from spread width and displayed size, worst leg named |
| Per leg | price, bid/ask, IV, greeks, P(ITM), moneyness, extrinsic value |

Probabilities come from a lognormal model integrated against the actual payoff
function, so they are right for any leg combination. Verified against
Black-Scholes: `prob_above` matches `N(d2)` to 1e-16, and a condor's POP matches
`P(between breakevens)` exactly.

Two deliberate honesty choices: **P50 is the probability of *finishing* at ≥50%
of max profit, not of touching it earlier** — conflating those flatters credit
strategies. And annualised ROC is suppressed below 5 DTE, because annualising a
1-day trade produces a four-digit number that looks like edge and is really just
365/dte.

**Portfolio** (`/api/portfolio`, `hermes trade.ai portfolio`) — realised vs
unrealised P&L, win rate, profit factor, expectancy, payoff ratio, best win,
worst loss, average win/loss, max drawdown (equity *and* closed-trade curve),
Sharpe, Sortino, annualised vol, average hold time, net portfolio greeks, and
concentration by underlying.

Closed trades are reconstructed **FIFO from the fill history**, because the
broker reports fills, not round trips. Long and short lots are tracked
separately per symbol.

## Picking contracts

Two ways to build a ticket:

**Strategy mode** — choose one of the 30 presets and click strikes to fill its
slots. The leg types come from the strategy.

**Custom mode** — choose *Custom* and click any call or put directly. Each click
cycles that contract **BUY → SELL → clear**, and you can set a per-leg ratio. Up
to 4 legs, one underlying.

Custom mode exists because the chain's cells originally carried only a *strike*,
so clicking a put on a call strategy silently gave you the call. Cells now carry
the contract symbol, and in custom mode the thing you clicked is the thing you
get.

## Autocomplete

The symbol and strategy boxes complete as you type: `↑↓` to move, `Tab` to
complete (longest common prefix first, then the highlighted row — the shell
convention), `Enter` to accept, `Esc` to dismiss. Symbol search covers every
tradable option-enabled US equity and matches on company name too, so `nvid`
finds `NVDA`.

Shell completion for the CLI:

```bash
source <(hermes trade.ai completion bash)   # or: completion zsh
```

## Safety: the trading gates

Nothing places an order unless a gate is open. Gates live in
`~/.alpaca-desk/gates.json` and **fail closed** on every failure mode — missing
file, corrupt JSON, unreadable path, a clock that jumped, an expired arm.

| Gate | Purpose |
|---|---|
| `paper` | one switch; **open by default** — it is a simulated account |
| `live_a` + `live_b` | **both** must be on for live. Either off kills live instantly |

Four independent ways to stop live trading, all of which only ever turn it
**off** — which is exactly why it is safe to expose them:

1. **Local** — the red KILL button, or `hermes trade.ai gate kill`
2. **Webhook** — `GET /api/kill/<token>`; bookmarkable, works from any HTTP client
3. **ntfy** — the desk subscribes *outbound* to a private topic, so it works
   behind NAT, on mobile data, from an Android home-screen shortcut
4. **Deadman** — a live arm expires on its own (30 min default). This is the one
   that works when you cannot reach the machine at all.

Run `hermes trade.ai killswitch setup` for your token, topic and phone steps.

Two deliberate asymmetries:

- **Remote paths can only close gates, never open them.** Arming is local and
  interactive. The worst a leaked token can do is stop your trading.
- **Closing a position is always allowed, even with every gate shut.** A kill
  switch that traps you in a losing position is not a safety feature. Set
  `block_closes` if you want total lockout anyway.

## Plugins

Drop a directory with `plugin.yaml` and `__init__.py` into `plugins/` or
`~/.alpaca-desk/plugins/`:

```python
def register(ctx):
    ctx.register_risk_rule(my_rule)          # veto orders pre-submit
    ctx.register_strategy(my_strategy)       # extend the catalog
    ctx.register_scanner("name", my_scan)    # a chain screen
    ctx.register_hook("on_order_submitted", fn)
    ctx.register_panel({...})
```

Risk rules are the point: a rule returns a string to veto, and runs at the same
chokepoint as the gates, so it applies to the GUI, the CLI and the agent alike.
A rule that *raises* counts as a veto — a broken rule must not open the door.
The bundled `risk-limits` plugin caps size, debit, defined risk and spread
width, and hard-blocks undefined-risk structures on live.

### Crowd attention scanner

The bundled `crowd-attention` plugin shows which tickers are being mentioned far
more than on earlier weekdays, with a sentiment reading for the flagged ones. It
is read-only. The data is daily and can be a day or two behind, so each line
carries its date. It asks for 7 days; set `ASSETFEED_DAYS` for a longer window
if your key allows it. The desk does not run scanners from the GUI yet, so run it from a
terminal:

```bash
export ASSETFEED_API_KEY=your-key
python plugins/crowd-attention/__init__.py AAPL NVDA SPY
```

Data comes from the [AssetFeed API](https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=alpaca-options-desk).

## Hermes integration

Installed at `~/.hermes/plugins/trade-ai/`; `hermes plugins validate` passes all
13 checks including the security scan.

```bash
hermes trade.ai status
hermes trade.ai chain SPY --exp 2026-09-28
hermes trade.ai preview iron_condor SPY 755 758 767 770 -e 2026-09-28
hermes trade.ai gate open paper
hermes trade.ai killswitch setup
```

Plus 11 agent tools (`trade_status`, `trade_preview`, `trade_place`,
`trade_kill`, …) and a dashboard pane.

**The agent may place orders but cannot open a gate.** `trade_gate` closes only.
So a confused model or a prompt injection gets a blocked order and a message
asking you to arm it — never a surprise fill. `trade_kill` is deliberately
ungated, because stopping is always the safe direction.

Hermes runs Python 3.11 and the desk runs 3.14 with `alpaca-py`, so the plugin
never imports the desk — it speaks loopback HTTP. That process boundary is what
makes the gate enforcement trustworthy: the rules run where the plugin cannot
reach them.

## Testing

```bash
python selftest.py          # 48 read-only checks
python selftest.py --api    # + 10 HTTP checks (needs the server running)
python alpaca_options.py    # read-only account + chain dump
```

`selftest.py` places **no orders**. It verifies credentials, live market data,
the payoff math against closed-form answers (spread max profit = width - debit,
condor breakevens, put max profit bounded at S=0), previews all 30 strategies,
and asserts every safety guard actually refuses. The gate section runs against
an isolated temporary state dir, so your real arming state is never touched —
it proves one gate never opens live, arms expire, and corrupt or forged state
files fail closed.

---

## What was wrong with the original script

`alpaca_options.py` had two bugs that combined into a real loss.

**1. It traded the wrong instrument.** The contract request passed
`underlying_symbol=["SPY"]`, but the pydantic field is `underlying_symbols`
(plural). Pydantic silently discards unknown keyword arguments, so the filter
never applied — the request returned *every active American put in the market*
expiring in that window, and `contracts[0]` was simply whatever sorted first
alphabetically.

```python
GetOptionContractsRequest(underlying_symbol=["SPY"], ...)   # -> AA261002P00035000
GetOptionContractsRequest(underlying_symbols=["SPY"], ...)  # -> SPY260928P00550000
```

The script printed `=== Getting SPY Put Options ===` and bought an **Alcoa**
put. That position (`AA260925P00035000`, filled at $0.13) is still in the
account at $0.00.

**2. It placed an order on every run**, unconditionally, at module scope — no
dry run, no confirmation, no idempotency. Importing the file was enough to
submit a trade.

Even with the symbol fixed, `contracts[0]` is never a sensible pick: it is the
lowest strike returned, which for SPY at ~$762 is a 550-strike put. The GUI
replaces this with an explicit, priced, previewable selection.

Also fixed: bare `load_dotenv()` resolved `.env` against the *current working
directory* via stack-frame inspection, so running the script from anywhere else
silently produced no credentials and a confusing 401.

## Layout

```
atrade/
  config.py      credentials, explicit .env path, paper/live key-prefix check
  client.py      cached TradingClient / OptionHistoricalDataClient / StockHistoricalDataClient
  chain.py       OCC symbol parse+build, expirations, chain assembly, TTL cache
  strategies.py  the 30-strategy catalog (declarative leg specs)
  orders.py      account/positions/orders, payoff analytics, order construction
  server.py      FastAPI routes
web/             index.html + app.js + style.css (no build step, no dependencies)
serve.py         launcher
alpaca_options.py  read-only smoke test (the original file, fixed)
```

## Strategies

Each strategy is data, not code. A leg declares a type, side, ratio, and two
ordinals: `strike_rank` (index into the sorted strikes you picked) and
`expiry_rank` (index into the sorted expirations). The UI only ever has to ask
for *N strikes and M expirations*.

```python
Strategy("iron_condor", "Iron Condor", "Condor", "neutral", "credit",
         (L("put",  "buy",  strike=0), L("put",  "sell", strike=1),
          L("call", "sell", strike=2), L("call", "buy",  strike=3)), ...)
```

30 strategies across Single, Vertical, Volatility, Butterfly, Condor, Calendar,
Synthetic and Ratio groups. Adding one is a tuple, not a code path.

## Analytics

Payoff at expiration is computed numerically over a price grid rather than with
per-strategy formulas, so it is correct for any leg combination:

- net debit/credit, costed **marketably** (buys at the ask, sells at the bid)
- max profit / max loss, with unbounded sides reported as unlimited rather than
  as a large number
- breakevens by interpolation across zero crossings
- net delta / gamma / theta / vega
- a payoff curve with a live crosshair

Multi-expiration strategies (calendars, diagonals) report net cost and greeks
but **decline** to draw a payoff-at-expiry, because the far leg still carries
time value when the near leg expires. Guessing there would be a lie.

## Safety

- **Paper by default.** Live mode needs `ALPACA_PAPER=0` set deliberately, and
  the key prefix is checked against the mode (`PK` paper / `AK` live) so a
  mismatch fails loudly instead of 403-ing at the order endpoint.
- **Nothing submits without an explicit confirm.** `orders.submit()`,
  `close_position()` and `flatten()` all refuse unless `confirm=True` is passed;
  the API rejects any order body without `confirm: true`; the UI additionally
  requires typing a confirmation phrase.
- **`/api/flatten` without `confirm` is a dry run** that returns what it *would*
  close.
- Binds to loopback only. `--host` warns, because this UI has no authentication
  — anything that can reach the port can trade the account.
- Undefined-risk strategies are flagged in the picker, in the preview, and again
  in the confirm dialog. Alpaca also rejects multi-leg orders containing
  uncovered short legs; the preview warns before you find out from a rejection.

## Notes

- Option snapshots carry bid/ask/size, last trade, IV and all five greeks. Open
  interest and volume are not in Alpaca's snapshot feed, so the chain does not
  show them.
- Leg ratios must reduce to a GCD of 1 (Alpaca requirement); validated before
  submit.
- Max 4 legs per multi-leg order.
- Multi-leg net limit price is sent as a positive magnitude for both debits and
  credits, matching Alpaca's API.
