"""Configuration and credential loading.

The original script called bare ``load_dotenv()``, which resolves the .env
path by walking stack frames relative to the *current working directory*.
Running the script from any other directory silently produced no keys and a
confusing 401.  We always resolve .env next to this package instead.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"


class ConfigError(RuntimeError):
    """Raised when credentials are missing or obviously malformed."""


@dataclass(frozen=True)
class Settings:
    api_key: str
    secret_key: str
    paper: bool

    @property
    def masked_key(self) -> str:
        return f"{self.api_key[:4]}{'*' * 6}{self.api_key[-2:]}"


def load_settings(*, paper: bool | None = None) -> Settings:
    """Load credentials from .env / the environment.

    Real environment variables win over .env so that ``ALPACA_PAPER=0 python ...``
    behaves the way a shell user expects.
    """
    load_dotenv(ENV_PATH, override=False)

    key = os.getenv("ALPACA_API_KEY", "").strip()
    secret = os.getenv("ALPACA_SECRET_KEY", "").strip()

    missing = [n for n, v in (("ALPACA_API_KEY", key), ("ALPACA_SECRET_KEY", secret)) if not v]
    if missing:
        raise ConfigError(
            f"Missing {' and '.join(missing)}. Expected them in {ENV_PATH} or the environment."
        )

    if paper is None:
        paper = os.getenv("ALPACA_PAPER", "1").strip().lower() not in {"0", "false", "no"}

    # Paper keys are issued with a PK prefix; live keys use AK. Catching the
    # mismatch here is much friendlier than a 403 from the order endpoint.
    if paper and key.startswith("AK"):
        raise ConfigError(
            "ALPACA_API_KEY looks like a LIVE key (AK...) but paper mode is on. "
            "Use paper keys, or set ALPACA_PAPER=0 deliberately."
        )
    if not paper and key.startswith("PK"):
        raise ConfigError(
            "ALPACA_API_KEY looks like a PAPER key (PK...) but live mode was requested."
        )

    return Settings(api_key=key, secret_key=secret, paper=paper)
