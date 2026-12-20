"""Gemini 3.5 Flash Lite market analyst with Pydantic structured JSON output."""

from __future__ import annotations

import time
from typing import Literal

from google import genai
from google.genai import types
from google.genai.errors import APIError
from pydantic import BaseModel, Field

from config import ASSET_TYPES, GEMINI_MODEL, MAX_OPEN_POSITIONS, MAX_POSITION_USD, MIN_CONFIDENCE
from market_data import TickerSnapshot


class TradeDecision(BaseModel):
    symbol: str = Field(description="Ticker symbol from the watchlist")
    action: Literal["BUY", "SELL", "HOLD"] = Field(
        description="Recommended trading action"
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0",
    )
    rationale: str = Field(
        description="Concise 1-2 sentence rationale citing technicals and news"
    )
    key_risk: str = Field(
        description="Primary downside or uncertainty risk for this ticker"
    )


class WatchlistAnalysis(BaseModel):
    market_regime: str = Field(
        description="One-sentence summary of overall market tone across SPY/QQQ/tech"
    )
    decisions: list[TradeDecision]


def _build_prompt(
    snapshots: dict[str, TickerSnapshot],
    open_positions: dict[str, dict],
    virtual_cash: float,
) -> str:
    """Format market snapshots and current virtual portfolio context for Gemini."""
    lines = [
        "You are a disciplined quantitative swing-trading analyst managing a strict $30.00 virtual paper portfolio.",
        f"Rules: max ${MAX_POSITION_USD:.2f} per position, max {MAX_OPEN_POSITIONS} open positions, "
        f"minimum execution confidence {MIN_CONFIDENCE:.2f}, stop-loss -3%, take-profit +5%.",
        f"Current virtual cash available: ${virtual_cash:.2f}.",
        "Recommend SELL only for tickers currently held in open positions (unless expressing bearish conviction, "
        "noting unheld SELLs are ignored by the execution engine). Use HOLD whenever edge is unclear.",
        "",
        "=== CURRENT OPEN POSITIONS ===",
    ]

    if not open_positions:
        lines.append("None (100% cash).")
    else:
        for sym, pos in open_positions.items():
            entry = float(pos["entry_price"])
            cur = snapshots[sym].current_price if sym in snapshots else entry
            pnl_pct = ((cur - entry) / entry * 100.0) if entry else 0.0
            asset_type = ASSET_TYPES.get(sym, "Stock")
            lines.append(
                f"- {sym} ({asset_type}): cost=${float(pos['cost_basis_usd']):.2f}, "
                f"entry=${entry:.2f}, current=${cur:.2f}, unrealized={pnl_pct:+.2f}%"
            )

    lines.append("")
    lines.append("=== WATCHLIST MARKET DATA & NEWS (YFINANCE) ===")

    for sym, snap in snapshots.items():
        asset_type = ASSET_TYPES.get(sym, "Stock")
        lines.append(
            f"\n[{sym} | {asset_type}] Price=${snap.current_price:.2f} | 1D={snap.change_1d_pct:+.2f}% | "
            f"5D={f'{snap.change_5d_pct:+.2f}%' if snap.change_5d_pct is not None else 'N/A'} | "
            f"14D={f'{snap.change_14d_pct:+.2f}%' if snap.change_14d_pct is not None else 'N/A'} | "
            f"SMA5={snap.sma_5 or 'N/A'} | SMA14={snap.sma_14 or 'N/A'} | "
            f"RSI14={snap.rsi_14 or 'N/A'} | Vol14D={snap.volatility_14d_pct or 'N/A'}% | "
            f"VolRatio={snap.volume_ratio or 'N/A'}x"
        )
        if snap.news:
            for item in snap.news:
                lines.append(f"  * [{item.created_at} | {item.source}] {item.headline}")
        else:
            lines.append("  * No recent headlines.")

    lines.append(
        "\nReturn a structured JSON WatchlistAnalysis covering EVERY watchlist symbol exactly once."
    )
    return "\n".join(lines)


def analyze_watchlist(
    gemini_api_key: str,
    snapshots: dict[str, TickerSnapshot],
    open_positions: dict[str, dict],
    virtual_cash: float,
    max_attempts: int = 4,
) -> WatchlistAnalysis:
    """Call Gemini 3.5 Flash Lite with Pydantic structured output and retry backoff."""
    client = genai.Client(api_key=gemini_api_key)
    prompt = _build_prompt(snapshots, open_positions, virtual_cash)

    delay = 3.0
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    response_mime_type="application/json",
                    response_schema=WatchlistAnalysis,
                ),
            )
            if response.parsed is not None and isinstance(response.parsed, WatchlistAnalysis):
                analysis = response.parsed
            else:
                analysis = WatchlistAnalysis.model_validate_json(response.text)

            by_sym = {d.symbol.upper(): d for d in analysis.decisions}
            normalized: list[TradeDecision] = []
            for sym in snapshots:
                if sym in by_sym:
                    dec = by_sym[sym]
                    dec.symbol = sym
                    normalized.append(dec)
                else:
                    normalized.append(
                        TradeDecision(
                            symbol=sym,
                            action="HOLD",
                            confidence=0.0,
                            rationale="Symbol omitted in model output; defaulted to HOLD.",
                            key_risk="Missing model output",
                        )
                    )
            analysis.decisions = normalized
            return analysis
        except APIError as exc:
            last_error = exc
            is_transient = getattr(exc, "code", None) in (429, 500, 502, 503, 504)
            if not is_transient or attempt == max_attempts:
                raise
            print(f"[retry {attempt}/{max_attempts}] Gemini transient error ({exc.code}); waiting {delay:.0f}s...")
            time.sleep(delay)
            delay = min(delay * 2.0, 24.0)

    raise RuntimeError(f"Gemini analysis failed: {last_error}")
