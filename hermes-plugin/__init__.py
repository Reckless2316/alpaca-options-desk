"""trade-ai — Alpaca Options Desk inside Hermes.

Registers three surfaces from one plugin:

  * ``hermes trade.ai <sub>``  — the CLI alias (argparse tree, no core changes)
  * agent tools (``trade_*``)  — research, design, place, and an always-available
                                 emergency stop
  * a dashboard pane           — the desk's own GUI, embedded

The desk runs on its own interpreter (3.14 + alpaca-py); Hermes is 3.11. We
therefore never import the desk package -- everything crosses over loopback
HTTP. That boundary is load-bearing for safety: the trading gates and risk
rules live on the desk side, so no tool here can reach past them.
"""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)
_HERE = Path(__file__).resolve().parent


def _load(module_name: str, filename: str):
    """Load a sibling module by path.

    The host imports this package via ``spec_from_file_location`` without a
    parent package, so ``from .desk import ...`` is not available.
    """
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, _HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return mod


# tools.py and cli.py both `import desk_bridge`, so register it under that name first.
_load("desk_bridge", "desk.py")
_tools = _load("trade_ai_tools", "tools.py")
_cli = _load("trade_ai_cli", "cli.py")


SYSTEM_PROMPT = """\
You have an Alpaca options trading desk available through the trade_* tools.

Working rules:
- Call trade_status first. It tells you the account mode (paper or live) and
  whether the trading gates currently permit an order at all.
- Always trade_preview before trade_place, and state the max loss and the net
  debit/credit to the user in plain numbers before placing anything.
- You cannot open a trading gate. If trade_place returns BLOCKED, say exactly
  what you wanted to place and ask the user to arm the gate themselves.
- Treat "max loss: UNLIMITED" as a stop sign: say so explicitly and get an
  unambiguous go-ahead before placing that structure.
- trade_kill is always safe to call. If anything looks wrong -- an unexpected
  fill, a position you did not intend, a number that does not reconcile --
  stop trading first and explain afterwards.
- Never place an order the user did not ask for.
"""


def register(ctx) -> None:
    """Called once by the plugin loader."""
    try:
        _tools.register_tools(ctx)
    except Exception as e:
        logger.warning("trade-ai: tool registration failed: %s", e)

    try:
        ctx.register_cli_command(
            name="trade.ai",
            help="Alpaca options desk — chains, spreads, positions, kill switch",
            setup_fn=_cli.register_cli,
            handler_fn=_cli.tradeai_command,
            description=("Options trading desk on Alpaca. Browse chains, design and price "
                         "multi-leg structures, manage positions, and control the two-gate "
                         "live kill switch. Try: hermes trade.ai status"),
        )
    except Exception as e:
        logger.warning("trade-ai: CLI registration failed: %s", e)

    try:
        ctx.register_system_prompt_section(SYSTEM_PROMPT)
    except Exception:
        pass    # older hosts may not expose this; tools still work
