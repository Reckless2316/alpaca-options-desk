"""Cached Alpaca client factories."""
from __future__ import annotations

from functools import lru_cache

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.trading.client import TradingClient

from .config import Settings, load_settings


@lru_cache(maxsize=1)
def settings() -> Settings:
    return load_settings()


@lru_cache(maxsize=1)
def trading() -> TradingClient:
    s = settings()
    return TradingClient(s.api_key, s.secret_key, paper=s.paper)


@lru_cache(maxsize=1)
def option_data() -> OptionHistoricalDataClient:
    s = settings()
    return OptionHistoricalDataClient(s.api_key, s.secret_key)


@lru_cache(maxsize=1)
def stock_data() -> StockHistoricalDataClient:
    s = settings()
    return StockHistoricalDataClient(s.api_key, s.secret_key)
