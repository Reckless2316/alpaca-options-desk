"""Catalog of preconfigured option strategies.

Every strategy is described declaratively: each leg names a contract *type*
(call/put), a *side*, a quantity *ratio*, and two ordinal selectors --
``strike_rank`` indexes into the sorted list of strikes the user picked, and
``expiry_rank`` indexes into the sorted list of expirations.  The UI therefore
only ever has to ask for "N strikes and M expirations"; the leg wiring is data,
not code.

strike_rank 0 is always the LOWEST strike, so leg definitions read bottom-up.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Side = Literal["buy", "sell"]
CType = Literal["call", "put"]


@dataclass(frozen=True)
class LegSpec:
    type: CType
    side: Side
    ratio: int = 1
    strike_rank: int = 0
    expiry_rank: int = 0


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    group: str
    outlook: str            # bullish / bearish / neutral / volatility
    net: str                # debit / credit / either
    legs: tuple[LegSpec, ...]
    description: str
    risk: str = "defined"   # defined / undefined
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def strikes_needed(self) -> int:
        return max(l.strike_rank for l in self.legs) + 1

    @property
    def expiries_needed(self) -> int:
        return max(l.expiry_rank for l in self.legs) + 1

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "group": self.group,
            "outlook": self.outlook,
            "net": self.net,
            "risk": self.risk,
            "description": self.description,
            "strikes_needed": self.strikes_needed,
            "expiries_needed": self.expiries_needed,
            "legs": [
                {
                    "type": l.type, "side": l.side, "ratio": l.ratio,
                    "strike_rank": l.strike_rank, "expiry_rank": l.expiry_rank,
                }
                for l in self.legs
            ],
        }


def L(type_: CType, side: Side, ratio: int = 1, strike: int = 0, expiry: int = 0) -> LegSpec:
    return LegSpec(type=type_, side=side, ratio=ratio, strike_rank=strike, expiry_rank=expiry)


STRATEGIES: tuple[Strategy, ...] = (
    # ---------------- single leg ----------------
    Strategy("long_call", "Long Call", "Single", "bullish", "debit",
             (L("call", "buy"),),
             "Buy a call. Unlimited upside, risk capped at the premium paid."),
    Strategy("long_put", "Long Put", "Single", "bearish", "debit",
             (L("put", "buy"),),
             "Buy a put. Profits as the underlying falls; risk capped at premium."),
    Strategy("short_call", "Short Call (naked)", "Single", "bearish", "credit",
             (L("call", "sell"),),
             "Sell an uncovered call. Collects premium with UNLIMITED upside risk.",
             risk="undefined"),
    Strategy("short_put", "Short Put (cash secured)", "Single", "bullish", "credit",
             (L("put", "sell"),),
             "Sell a put to collect premium, obligating you to buy at the strike.",
             risk="undefined"),

    # ---------------- vertical spreads ----------------
    Strategy("bull_call_spread", "Bull Call Spread", "Vertical", "bullish", "debit",
             (L("call", "buy", strike=0), L("call", "sell", strike=1)),
             "Buy the lower call, sell the higher. Defined risk and reward."),
    Strategy("bear_call_spread", "Bear Call Spread", "Vertical", "bearish", "credit",
             (L("call", "sell", strike=0), L("call", "buy", strike=1)),
             "Sell the lower call, buy the higher. Credit received up front."),
    Strategy("bull_put_spread", "Bull Put Spread", "Vertical", "bullish", "credit",
             (L("put", "buy", strike=0), L("put", "sell", strike=1)),
             "Sell the higher put, buy the lower as protection. Credit strategy."),
    Strategy("bear_put_spread", "Bear Put Spread", "Vertical", "bearish", "debit",
             (L("put", "sell", strike=0), L("put", "buy", strike=1)),
             "Buy the higher put, sell the lower. Defined-risk bearish debit."),

    # ---------------- volatility ----------------
    Strategy("long_straddle", "Long Straddle", "Volatility", "volatility", "debit",
             (L("call", "buy", strike=0), L("put", "buy", strike=0)),
             "Buy a call and put at the same strike. Wins on a large move either way."),
    Strategy("short_straddle", "Short Straddle", "Volatility", "neutral", "credit",
             (L("call", "sell", strike=0), L("put", "sell", strike=0)),
             "Sell call and put at one strike. Max credit, UNLIMITED risk.",
             risk="undefined"),
    Strategy("long_strangle", "Long Strangle", "Volatility", "volatility", "debit",
             (L("put", "buy", strike=0), L("call", "buy", strike=1)),
             "Buy an OTM put and an OTM call. Cheaper than a straddle, needs a bigger move."),
    Strategy("short_strangle", "Short Strangle", "Volatility", "neutral", "credit",
             (L("put", "sell", strike=0), L("call", "sell", strike=1)),
             "Sell an OTM put and call. Wide profit zone, UNLIMITED risk.",
             risk="undefined"),

    # ---------------- butterflies & condors ----------------
    Strategy("long_call_butterfly", "Long Call Butterfly", "Butterfly", "neutral", "debit",
             (L("call", "buy", strike=0), L("call", "sell", ratio=2, strike=1), L("call", "buy", strike=2)),
             "1/-2/1 calls. Cheap bet that price pins the middle strike."),
    Strategy("long_put_butterfly", "Long Put Butterfly", "Butterfly", "neutral", "debit",
             (L("put", "buy", strike=0), L("put", "sell", ratio=2, strike=1), L("put", "buy", strike=2)),
             "1/-2/1 puts. Same payoff shape as the call butterfly."),
    Strategy("short_call_butterfly", "Short Call Butterfly", "Butterfly", "volatility", "credit",
             (L("call", "sell", strike=0), L("call", "buy", ratio=2, strike=1), L("call", "sell", strike=2)),
             "-1/2/-1 calls. Profits when price leaves the middle strike."),
    Strategy("iron_butterfly", "Iron Butterfly", "Condor", "neutral", "credit",
             (L("put", "buy", strike=0), L("put", "sell", strike=1),
              L("call", "sell", strike=1), L("call", "buy", strike=2)),
             "Short straddle at the middle strike with long wings. Defined risk."),
    Strategy("iron_condor", "Iron Condor", "Condor", "neutral", "credit",
             (L("put", "buy", strike=0), L("put", "sell", strike=1),
              L("call", "sell", strike=2), L("call", "buy", strike=3)),
             "Sell an OTM put spread and an OTM call spread. The classic premium seller."),
    Strategy("reverse_iron_condor", "Reverse Iron Condor", "Condor", "volatility", "debit",
             (L("put", "sell", strike=0), L("put", "buy", strike=1),
              L("call", "buy", strike=2), L("call", "sell", strike=3)),
             "Long the wings, short the body. Defined-risk bet on a big move."),
    Strategy("call_condor", "Long Call Condor", "Condor", "neutral", "debit",
             (L("call", "buy", strike=0), L("call", "sell", strike=1),
              L("call", "sell", strike=2), L("call", "buy", strike=3)),
             "All-call condor. Flat profit zone between the middle strikes."),
    Strategy("put_condor", "Long Put Condor", "Condor", "neutral", "debit",
             (L("put", "buy", strike=0), L("put", "sell", strike=1),
              L("put", "sell", strike=2), L("put", "buy", strike=3)),
             "All-put condor with the same payoff as the call condor."),

    # ---------------- time spreads ----------------
    Strategy("call_calendar", "Call Calendar Spread", "Calendar", "neutral", "debit",
             (L("call", "sell", strike=0, expiry=0), L("call", "buy", strike=0, expiry=1)),
             "Sell the near-dated call, buy the far-dated one at the same strike."),
    Strategy("put_calendar", "Put Calendar Spread", "Calendar", "neutral", "debit",
             (L("put", "sell", strike=0, expiry=0), L("put", "buy", strike=0, expiry=1)),
             "Sell near-dated put, buy far-dated put at the same strike."),
    Strategy("call_diagonal", "Call Diagonal Spread", "Calendar", "bullish", "debit",
             (L("call", "sell", strike=1, expiry=0), L("call", "buy", strike=0, expiry=1)),
             "Buy a lower-strike far call, sell a higher-strike near call."),
    Strategy("put_diagonal", "Put Diagonal Spread", "Calendar", "bearish", "debit",
             (L("put", "sell", strike=0, expiry=0), L("put", "buy", strike=1, expiry=1)),
             "Buy a higher-strike far put, sell a lower-strike near put."),

    # ---------------- synthetics & ratios ----------------
    Strategy("synthetic_long", "Synthetic Long Stock", "Synthetic", "bullish", "either",
             (L("call", "buy", strike=0), L("put", "sell", strike=0)),
             "Long call + short put at one strike replicates long stock.",
             risk="undefined"),
    Strategy("synthetic_short", "Synthetic Short Stock", "Synthetic", "bearish", "either",
             (L("call", "sell", strike=0), L("put", "buy", strike=0)),
             "Short call + long put replicates short stock.",
             risk="undefined"),
    Strategy("risk_reversal", "Risk Reversal", "Synthetic", "bullish", "either",
             (L("put", "sell", strike=0), L("call", "buy", strike=1)),
             "Finance an OTM call by selling an OTM put.",
             risk="undefined"),
    Strategy("jade_lizard", "Jade Lizard", "Ratio", "neutral", "credit",
             (L("put", "sell", strike=0), L("call", "sell", strike=1), L("call", "buy", strike=2)),
             "Short put + short call spread. No upside risk if credit > call width.",
             risk="undefined"),
    Strategy("call_ratio_spread", "Call Ratio Spread (1x2)", "Ratio", "neutral", "either",
             (L("call", "buy", strike=0), L("call", "sell", ratio=2, strike=1)),
             "Buy one call, sell two higher. UNLIMITED risk above the short strike.",
             risk="undefined"),
    Strategy("put_ratio_spread", "Put Ratio Spread (1x2)", "Ratio", "neutral", "either",
             (L("put", "sell", ratio=2, strike=0), L("put", "buy", strike=1)),
             "Buy one put, sell two lower. Large risk if price collapses.",
             risk="undefined"),
)

BY_ID = {s.id: s for s in STRATEGIES}


def get(strategy_id: str) -> Strategy:
    try:
        return BY_ID[strategy_id]
    except KeyError:
        raise ValueError(f"Unknown strategy '{strategy_id}'") from None


def catalog() -> list[dict]:
    return [s.to_dict() for s in STRATEGIES]
