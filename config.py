"""Configuration and constants for the $0 Local AI Paper-Trading Simulator."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = BASE_DIR / "state"
STATE_FILE = STATE_DIR / "portfolio_state.json"
LOCK_FILE = STATE_DIR / "run.lock"
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "bot.log"
LOCAL_JOURNAL_DIR = LOGS_DIR / "journal"

OBSIDIAN_JOURNAL_DIR = Path(
    os.getenv("JOURNAL_OUTPUT_DIR", str(BASE_DIR / "output" / "journal"))
)

WATCHLIST: list[str] = [
    "SPY",
    "QQQ",
    "XLF",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "JPM",
    "COST",
]
ASSET_TYPES: dict[str, str] = {
    "SPY": "ETF",
    "QQQ": "ETF",
    "XLF": "ETF",
    "AAPL": "Stock",
    "MSFT": "Stock",
    "NVDA": "Stock",
    "AMZN": "Stock",
    "GOOGL": "Stock",
    "JPM": "Stock",
    "COST": "Stock",
}
BENCHMARK_SYMBOL = "SPY"

# Risk & portfolio guardrails
VIRTUAL_BUDGET_USD = 30.00
MAX_POSITION_USD = 10.00
MAX_OPEN_POSITIONS = 3
MIN_CONFIDENCE = 0.75
STOP_LOSS_PCT = -0.03
TAKE_PROFIT_PCT = 0.05
MAX_TRADES_PER_DAY = 2
MIN_ORDER_USD = 1.00
SLIPPAGE_PCT = 0.0005  # 0.05% realistic simulated execution slippage
RUN_COOLDOWN_SECONDS = 900  # 15-minute minimum cooldown between live runs
STALE_LOCK_SECONDS = 900  # 15-minute stale lock cleanup threshold

# Free-tier AI model
GEMINI_MODEL = "gemini-3.5-flash-lite"


@dataclass(frozen=True)
class Credentials:
    gemini_api_key: str


def load_credentials() -> Credentials:
    """Load and validate GEMINI_API_KEY from .env."""
    load_dotenv(BASE_DIR / ".env")
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError(
            f"Missing GEMINI_API_KEY in {BASE_DIR / '.env'}"
        )
    return Credentials(gemini_api_key=gemini_key)
