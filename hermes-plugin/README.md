# trade-ai

The [Alpaca Options Desk](../../../alpaca-trading) inside Hermes: a CLI alias,
agent tools, and a dashboard pane, from one plugin.

## Install

```bash
hermes plugins enable trade-ai
```

The plugin lives in `~/.hermes/plugins/trade-ai/` and touches no Hermes core file.

## CLI

```bash
hermes trade.ai status                    # account, clock, gate state
hermes trade.ai chain SPY --exp 2026-09-28
hermes trade.ai strategies --group Condor
hermes trade.ai preview iron_condor SPY 755 758 767 770 -e 2026-09-28
hermes trade.ai place   iron_condor SPY 755 758 767 770 -e 2026-09-28 -l 1.20
hermes trade.ai positions
hermes trade.ai flatten --yes
hermes trade.ai gate status | open paper | close live_a | kill
hermes trade.ai killswitch setup          # token, ntfy topic, phone steps
hermes trade.ai serve --background
```

Any subcommand starts the desk automatically if it is not already running.

## Agent tools

`trade_status`, `trade_chain`, `trade_strategies`, `trade_preview`,
`trade_place`, `trade_positions`, `trade_orders`, `trade_close`,
`trade_flatten`, `trade_kill`, `trade_gate`.

## Authority model

The agent may design freely and may place orders — but **placing is gated on
the desk side, not here.** Paper needs one gate; live needs two independent
gates that expire on a timer.

The agent **cannot open a gate**. `trade_gate` closes only; arming is a human
act at the GUI or a terminal. So the worst case for a confused model or a
prompt injection is a blocked order and a message asking you to arm it.

`trade_kill` is deliberately ungated: an agent that spots trouble should be
able to stop trading instantly, and stopping is always the safe direction.

## Architecture

Hermes runs Python 3.11; the desk runs 3.14 with `alpaca-py`. This plugin never
imports the desk — it speaks loopback HTTP (`desk.py`). That process boundary is
what makes the gate enforcement trustworthy: the rules run in a process this
plugin cannot reach into.

Override with `ALPACA_DESK_ROOT` and `ALPACA_DESK_URL`.
