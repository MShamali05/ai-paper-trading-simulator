"""Market data and news ingestion powered by yfinance (100% free, zero API keys)."""

from __future__ import annotations

from datetime import datetime, timezone
from statistics import mean, stdev
from typing import Any

import yfinance as yf
from pydantic import BaseModel, Field


class NewsHeadline(BaseModel):
    headline: str
    source: str
    created_at: str
    summary: str = ""


class TickerSnapshot(BaseModel):
    symbol: str
    current_price: float
    prev_close: float
    change_1d_pct: float
    change_5d_pct: float | None = None
    change_14d_pct: float | None = None
    sma_5: float | None = None
    sma_14: float | None = None
    rsi_14: float | None = None
    volatility_14d_pct: float | None = None
    volume_ratio: float | None = None
    latest_bar_date: str = ""
    news: list[NewsHeadline] = Field(default_factory=list)


def _compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute rolling RSI over the latest period closes."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(-period, 0)]
    gains = [d for d in deltas if d > 0]
    losses = [-d for d in deltas if d < 0]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _parse_news_item(item: dict[str, Any]) -> NewsHeadline | None:
    """Normalize both yfinance >=1.x nested content news and legacy flat news dicts."""
    content = item.get("content")
    if isinstance(content, dict):
        title = str(content.get("title") or "").strip()
        if not title:
            return None
        provider = content.get("provider") or {}
        source = str(
            provider.get("displayName") if isinstance(provider, dict) else "Yahoo Finance"
        )
        created_at = str(content.get("pubDate") or content.get("displayTime") or "")
        summary = str(content.get("summary") or content.get("description") or "")[:220].strip()
        return NewsHeadline(
            headline=title,
            source=source or "Yahoo Finance",
            created_at=created_at,
            summary=summary,
        )

    title = str(item.get("title") or "").strip()
    if not title:
        return None
    pub_ts = item.get("providerPublishTime")
    created_at = (
        datetime.fromtimestamp(int(pub_ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if pub_ts
        else ""
    )
    return NewsHeadline(
        headline=title,
        source=str(item.get("publisher") or "Yahoo Finance"),
        created_at=created_at,
        summary="",
    )


def fetch_market_snapshots(
    symbols: list[str], news_limit: int = 5
) -> dict[str, TickerSnapshot]:
    """Fetch daily bars, latest price, technicals, and top 5 news headlines via yfinance."""
    now_utc = datetime.now(timezone.utc)
    result: dict[str, TickerSnapshot] = {}

    for sym in symbols:
        ticker = yf.Ticker(sym)
        hist = ticker.history(period="45d", interval="1d", auto_adjust=True)
        if hist.empty:
            raise RuntimeError(f"yfinance returned empty daily history for {sym}")

        closes = [float(x) for x in hist["Close"].dropna().tolist()]
        volumes = [float(x) for x in hist["Volume"].dropna().tolist()]

        fast_info = ticker.fast_info
        live_price = fast_info.get("lastPrice") if fast_info else None
        current_price = float(live_price) if live_price else closes[-1]

        prev_close_info = fast_info.get("previousClose") if fast_info else None
        if prev_close_info:
            prev_close = float(prev_close_info)
        elif len(closes) >= 2:
            prev_close = closes[-2]
        else:
            prev_close = current_price

        change_1d_pct = ((current_price - prev_close) / prev_close * 100.0) if prev_close else 0.0
        change_5d_pct = (
            ((current_price - closes[-6]) / closes[-6] * 100.0)
            if len(closes) >= 6 and closes[-6]
            else None
        )
        change_14d_pct = (
            ((current_price - closes[-15]) / closes[-15] * 100.0)
            if len(closes) >= 15 and closes[-15]
            else None
        )

        sma_5 = round(mean(closes[-5:]), 2) if len(closes) >= 5 else None
        sma_14 = round(mean(closes[-14:]), 2) if len(closes) >= 14 else None
        rsi_14 = _compute_rsi(closes, period=14)

        volatility_14d_pct: float | None = None
        if len(closes) >= 15:
            daily_rets = [
                (closes[i] - closes[i - 1]) / closes[i - 1] * 100.0
                for i in range(-14, 0)
                if closes[i - 1]
            ]
            if len(daily_rets) >= 2:
                volatility_14d_pct = round(stdev(daily_rets), 2)

        volume_ratio: float | None = None
        if len(volumes) >= 6 and mean(volumes[-6:-1]) > 0:
            volume_ratio = round(volumes[-1] / mean(volumes[-6:-1]), 2)

        latest_bar_date = hist.index[-1].strftime("%Y-%m-%d")

        headlines: list[NewsHeadline] = []
        try:
            raw_news = ticker.news or []
            for raw_item in raw_news:
                if isinstance(raw_item, dict):
                    parsed = _parse_news_item(raw_item)
                    if parsed is not None:
                        headlines.append(parsed)
                if len(headlines) >= news_limit:
                    break
        except Exception as exc:
            headlines.append(
                NewsHeadline(
                    headline=f"News unavailable ({type(exc).__name__})",
                    source="system",
                    created_at=now_utc.strftime("%Y-%m-%d %H:%M UTC"),
                )
            )

        result[sym] = TickerSnapshot(
            symbol=sym,
            current_price=round(current_price, 2),
            prev_close=round(prev_close, 2),
            change_1d_pct=round(change_1d_pct, 2),
            change_5d_pct=round(change_5d_pct, 2) if change_5d_pct is not None else None,
            change_14d_pct=round(change_14d_pct, 2) if change_14d_pct is not None else None,
            sma_5=sma_5,
            sma_14=sma_14,
            rsi_14=rsi_14,
            volatility_14d_pct=volatility_14d_pct,
            volume_ratio=volume_ratio,
            latest_bar_date=latest_bar_date,
            news=headlines,
        )

    return result
