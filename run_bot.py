"""$0 Local AI Paper-Trading Simulator with yfinance, risk guardrails, and Obsidian journaling."""

from __future__ import annotations

import argparse
import copy
import json
import logging
import msvcrt
import os
import time
from contextlib import contextmanager
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from ai_analyst import TradeDecision, WatchlistAnalysis, analyze_watchlist
from config import (
    BENCHMARK_SYMBOL,
    LOCAL_JOURNAL_DIR,
    LOCK_FILE,
    LOG_FILE,
    LOGS_DIR,
    MAX_OPEN_POSITIONS,
    MAX_POSITION_USD,
    MAX_TRADES_PER_DAY,
    MIN_CONFIDENCE,
    MIN_ORDER_USD,
    OBSIDIAN_JOURNAL_DIR,
    RUN_COOLDOWN_SECONDS,
    SLIPPAGE_PCT,
    STALE_LOCK_SECONDS,
    STATE_DIR,
    STATE_FILE,
    STOP_LOSS_PCT,
    TAKE_PROFIT_PCT,
    VIRTUAL_BUDGET_USD,
    WATCHLIST,
    load_credentials,
)
from market_data import TickerSnapshot, fetch_market_snapshots


class RunSkippedError(Exception):
    """Raised when a run is safely skipped due to an active lock or cooldown."""


def configure_logger() -> logging.Logger:
    """Configure UTF-8 file logging under ./logs/bot.log."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("paper_trading_bot")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        )
        logger.addHandler(handler)
    return logger


@contextmanager
def acquire_run_lock(logger: logging.Logger) -> Iterator[None]:
    """Acquire an exclusive OS-level non-blocking lock on state/run.lock via msvcrt."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    # Clean up stale unlocked lockfile metadata left behind by an abrupt crash.
    if LOCK_FILE.exists():
        try:
            age_seconds = time.time() - LOCK_FILE.stat().st_mtime
            if age_seconds > STALE_LOCK_SECONDS:
                LOCK_FILE.unlink(missing_ok=True)
                logger.warning(
                    "Removed stale unlocked lockfile %s (age %.0fs > %ds)",
                    LOCK_FILE,
                    age_seconds,
                    STALE_LOCK_SECONDS,
                )
        except OSError:
            # Lockfile is currently held open by another active Windows process.
            pass

    fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_RDWR)
    locked = False
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            locked = True
        except OSError as exc:
            raise RunSkippedError(
                f"Concurrent run blocked: {LOCK_FILE} is already locked ({exc})."
            ) from exc

        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        meta = f"pid={os.getpid()} started={datetime.now().astimezone().isoformat(timespec='seconds')}\n"
        os.write(fd, meta.encode("utf-8"))
        os.fsync(fd)
        yield
    finally:
        if locked:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass
        if locked:
            try:
                LOCK_FILE.unlink(missing_ok=True)
            except OSError:
                pass


def get_last_live_run_at(state: dict[str, Any]) -> datetime | None:
    """Return the timestamp of the most recent live run from state metadata."""
    raw_ts = state.get("last_live_run_at")
    if not raw_ts and state.get("trade_history"):
        raw_ts = state["trade_history"][-1].get("timestamp")
    if not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_ts))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt
    except ValueError:
        return None


def enforce_live_cooldown(state: dict[str, Any], now: datetime) -> None:
    """Prevent overlapping catch-up tasks from running within 15 minutes of a live run."""
    last_run = get_last_live_run_at(state)
    if last_run is None:
        return
    elapsed = (now - last_run).total_seconds()
    if 0 <= elapsed < RUN_COOLDOWN_SECONDS:
        remaining = int(RUN_COOLDOWN_SECONDS - elapsed)
        raise RunSkippedError(
            f"15-minute live-run cooldown active: last live run was {elapsed:.0f}s ago "
            f"at {last_run.isoformat(timespec='seconds')} ({remaining}s remaining)."
        )


def is_us_market_open(now: datetime) -> bool:
    """Check regular US equity market hours (Mon-Fri 09:30-16:00 America/New_York)."""
    et_now = now.astimezone(ZoneInfo("America/New_York"))
    if et_now.weekday() >= 5:
        return False
    return dt_time(9, 30) <= et_now.time() <= dt_time(16, 0)


def load_or_init_state(today_str: str, spy_price: float) -> dict[str, Any]:
    """Load local virtual portfolio state or initialize Day-1 state."""
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    else:
        state = {
            "virtual_budget_usd": VIRTUAL_BUDGET_USD,
            "virtual_cash_usd": VIRTUAL_BUDGET_USD,
            "open_positions": {},
            "day1_date": today_str,
            "day1_spy_price": round(spy_price, 4),
            "spy_benchmark_shares": round(VIRTUAL_BUDGET_USD / spy_price, 8),
            "last_trade_date": today_str,
            "trades_today": 0,
            "total_trades": 0,
            "realized_pnl_usd": 0.0,
            "trade_history": [],
        }

    if state.get("last_trade_date") != today_str:
        state["last_trade_date"] = today_str
        state["trades_today"] = 0

    if not state.get("day1_spy_price") or not state.get("spy_benchmark_shares"):
        state["day1_date"] = today_str
        state["day1_spy_price"] = round(spy_price, 4)
        state["spy_benchmark_shares"] = round(VIRTUAL_BUDGET_USD / spy_price, 8)

    return state


def save_state(state: dict[str, Any]) -> None:
    """Atomically persist local virtual portfolio state under ./state/."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp_path, STATE_FILE)


def compute_portfolio_metrics(
    state: dict[str, Any], snapshots: dict[str, TickerSnapshot]
) -> dict[str, float]:
    """Calculate current virtual portfolio value and Day-1 Buy-and-Hold SPY benchmark."""
    cash = float(state["virtual_cash_usd"])
    positions_value = 0.0
    for sym, pos in state["open_positions"].items():
        price = snapshots[sym].current_price if sym in snapshots else float(pos["entry_price"])
        positions_value += float(pos["shares"]) * price

    equity = cash + positions_value
    budget = float(state.get("virtual_budget_usd", VIRTUAL_BUDGET_USD))
    port_return_pct = ((equity - budget) / budget * 100.0) if budget else 0.0

    spy_price = snapshots[BENCHMARK_SYMBOL].current_price
    spy_shares = float(state["spy_benchmark_shares"])
    spy_value = spy_shares * spy_price
    spy_return_pct = ((spy_value - budget) / budget * 100.0) if budget else 0.0
    alpha_pct = port_return_pct - spy_return_pct

    return {
        "cash_usd": round(cash, 2),
        "positions_value_usd": round(positions_value, 2),
        "equity_usd": round(equity, 2),
        "portfolio_return_pct": round(port_return_pct, 2),
        "spy_price": round(spy_price, 2),
        "spy_benchmark_usd": round(spy_value, 2),
        "spy_return_pct": round(spy_return_pct, 2),
        "alpha_pct": round(alpha_pct, 2),
    }


def _execute_simulated_sell(
    state: dict[str, Any],
    symbol: str,
    market_price: float,
    reason: str,
    dry_run: bool,
    now: datetime,
) -> dict[str, Any]:
    """Simulate a fractional SELL fill at market_price * (1 - 0.05% slippage)."""
    pos = state["open_positions"].pop(symbol)
    shares = float(pos["shares"])
    cost_basis = float(pos["cost_basis_usd"])
    entry_price = float(pos["entry_price"])

    fill_price = round(market_price * (1.0 - SLIPPAGE_PCT), 4)
    proceeds = round(shares * fill_price, 2)
    realized_pnl = round(proceeds - cost_basis, 2)
    pnl_pct = round(((fill_price - entry_price) / entry_price) * 100.0, 2) if entry_price else 0.0

    order_id = "DRY_RUN" if dry_run else f"SIM-{now.strftime('%Y%m%d%H%M%S')}-SELL-{symbol}"

    state["virtual_cash_usd"] = round(float(state["virtual_cash_usd"]) + proceeds, 2)
    state["trades_today"] = int(state["trades_today"]) + 1
    state["total_trades"] = int(state.get("total_trades", 0)) + 1
    state["realized_pnl_usd"] = round(float(state.get("realized_pnl_usd", 0.0)) + realized_pnl, 2)

    record = {
        "timestamp": now.isoformat(timespec="seconds"),
        "symbol": symbol,
        "side": "SELL",
        "notional_usd": proceeds,
        "shares": round(shares, 6),
        "market_price": round(market_price, 2),
        "fill_price": round(fill_price, 4),
        "slippage_pct": SLIPPAGE_PCT * 100.0,
        "realized_pnl_usd": realized_pnl,
        "pnl_pct": pnl_pct,
        "reason": reason,
        "order_id": order_id,
        "dry_run": dry_run,
    }
    state["trade_history"].append(record)
    return record


def _execute_simulated_buy(
    state: dict[str, Any],
    symbol: str,
    market_price: float,
    order_usd: float,
    reason: str,
    dry_run: bool,
    now: datetime,
) -> dict[str, Any]:
    """Simulate a fractional $10 notional BUY fill at market_price * (1 + 0.05% slippage)."""
    fill_price = round(market_price * (1.0 + SLIPPAGE_PCT), 4)
    shares = round(order_usd / fill_price, 8)
    timestamp_iso = now.isoformat(timespec="seconds")
    order_id = "DRY_RUN" if dry_run else f"SIM-{now.strftime('%Y%m%d%H%M%S')}-BUY-{symbol}"

    state["virtual_cash_usd"] = round(float(state["virtual_cash_usd"]) - order_usd, 2)
    state["open_positions"][symbol] = {
        "shares": shares,
        "entry_price": fill_price,
        "cost_basis_usd": round(order_usd, 2),
        "opened_at": timestamp_iso,
    }
    state["trades_today"] = int(state["trades_today"]) + 1
    state["total_trades"] = int(state.get("total_trades", 0)) + 1

    record = {
        "timestamp": timestamp_iso,
        "symbol": symbol,
        "side": "BUY",
        "notional_usd": round(order_usd, 2),
        "shares": round(shares, 6),
        "market_price": round(market_price, 2),
        "fill_price": round(fill_price, 4),
        "slippage_pct": SLIPPAGE_PCT * 100.0,
        "realized_pnl_usd": 0.0,
        "pnl_pct": 0.0,
        "reason": reason,
        "order_id": order_id,
        "dry_run": dry_run,
    }
    state["trade_history"].append(record)
    return record


def evaluate_and_execute(
    state: dict[str, Any],
    snapshots: dict[str, TickerSnapshot],
    analysis: WatchlistAnalysis,
    dry_run: bool,
    now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Enforce risk exits and AI guardrails in priority order."""
    executed_trades: list[dict[str, Any]] = []
    guardrail_notes: dict[str, str] = {}

    # 1. Hard risk exits FIRST: stop-loss (-3%) and take-profit (+5%)
    for sym in list(state["open_positions"].keys()):
        pos = state["open_positions"][sym]
        entry_price = float(pos["entry_price"])
        cur_price = snapshots[sym].current_price
        unrealized_pct = (cur_price - entry_price) / entry_price if entry_price else 0.0

        if unrealized_pct <= STOP_LOSS_PCT:
            if state["trades_today"] >= MAX_TRADES_PER_DAY:
                guardrail_notes[sym] = "Stop-loss triggered, blocked by MAX_TRADES_PER_DAY"
            else:
                executed_trades.append(
                    _execute_simulated_sell(
                        state,
                        sym,
                        cur_price,
                        f"STOP_LOSS ({unrealized_pct * 100:+.2f}% <= {STOP_LOSS_PCT * 100:.1f}%)",
                        dry_run,
                        now,
                    )
                )
                guardrail_notes[sym] = "Executed STOP_LOSS exit"
        elif unrealized_pct >= TAKE_PROFIT_PCT:
            if state["trades_today"] >= MAX_TRADES_PER_DAY:
                guardrail_notes[sym] = "Take-profit triggered, blocked by MAX_TRADES_PER_DAY"
            else:
                executed_trades.append(
                    _execute_simulated_sell(
                        state,
                        sym,
                        cur_price,
                        f"TAKE_PROFIT ({unrealized_pct * 100:+.2f}% >= {TAKE_PROFIT_PCT * 100:.1f}%)",
                        dry_run,
                        now,
                    )
                )
                guardrail_notes[sym] = "Executed TAKE_PROFIT exit"

    # 2. AI-driven SELL signals on remaining held positions
    decisions_by_sym: dict[str, TradeDecision] = {d.symbol: d for d in analysis.decisions}
    for sym, dec in decisions_by_sym.items():
        if sym in guardrail_notes:
            continue
        if dec.action != "SELL":
            continue
        if sym not in state["open_positions"]:
            guardrail_notes[sym] = "Ignored SELL (not currently held)"
        elif dec.confidence < MIN_CONFIDENCE:
            guardrail_notes[sym] = f"Blocked SELL (confidence {dec.confidence:.2f} < {MIN_CONFIDENCE:.2f})"
        elif state["trades_today"] >= MAX_TRADES_PER_DAY:
            guardrail_notes[sym] = f"Blocked SELL (MAX_TRADES_PER_DAY={MAX_TRADES_PER_DAY} reached)"
        else:
            executed_trades.append(
                _execute_simulated_sell(
                    state,
                    sym,
                    snapshots[sym].current_price,
                    f"AI_SELL (conf {dec.confidence:.2f}): {dec.rationale}",
                    dry_run,
                    now,
                )
            )
            guardrail_notes[sym] = "Executed AI SELL"

    # 3. AI-driven BUY signals sorted by highest confidence first
    buy_candidates = sorted(
        [d for d in analysis.decisions if d.action == "BUY"],
        key=lambda d: d.confidence,
        reverse=True,
    )
    for dec in buy_candidates:
        sym = dec.symbol
        if sym in guardrail_notes:
            continue
        if sym in state["open_positions"]:
            guardrail_notes[sym] = "Blocked BUY (already holding position)"
            continue
        if dec.confidence < MIN_CONFIDENCE:
            guardrail_notes[sym] = f"Blocked BUY (confidence {dec.confidence:.2f} < {MIN_CONFIDENCE:.2f})"
            continue
        if len(state["open_positions"]) >= MAX_OPEN_POSITIONS:
            guardrail_notes[sym] = f"Blocked BUY (MAX_OPEN_POSITIONS={MAX_OPEN_POSITIONS} reached)"
            continue
        if state["trades_today"] >= MAX_TRADES_PER_DAY:
            guardrail_notes[sym] = f"Blocked BUY (MAX_TRADES_PER_DAY={MAX_TRADES_PER_DAY} reached)"
            continue

        order_usd = round(min(MAX_POSITION_USD, float(state["virtual_cash_usd"])), 2)
        if order_usd < MIN_ORDER_USD:
            guardrail_notes[sym] = f"Blocked BUY (virtual cash ${state['virtual_cash_usd']:.2f} < ${MIN_ORDER_USD:.2f})"
            continue

        executed_trades.append(
            _execute_simulated_buy(
                state,
                sym,
                snapshots[sym].current_price,
                order_usd,
                f"AI_BUY (conf {dec.confidence:.2f}): {dec.rationale}",
                dry_run,
                now,
            )
        )
        guardrail_notes[sym] = f"Executed AI BUY (${order_usd:.2f})"

    # Label remaining HOLD signals
    for sym, dec in decisions_by_sym.items():
        if sym not in guardrail_notes:
            guardrail_notes[sym] = f"HOLD (conf {dec.confidence:.2f})"

    return executed_trades, guardrail_notes


def _append_journal_file(
    journal_dir: Path, date_str: str, section: str
) -> Path:
    """Create daily journal file with YAML frontmatter if missing, then append run section."""
    journal_dir.mkdir(parents=True, exist_ok=True)
    report_path = journal_dir / f"{date_str}.md"

    if not report_path.exists():
        header = f"""---
type: ai-paper-trading-journal
date: "{date_str}"
engine: "local-yfinance-sim"
benchmark: "{BENCHMARK_SYMBOL}"
virtual_budget_usd: {VIRTUAL_BUDGET_USD:.2f}
slippage_pct: {SLIPPAGE_PCT * 100:.2f}
model: "gemini-3.5-flash-lite"
tags:
  - portfolio
  - paper-trading
  - ai
---

# AI Paper-Trading Journal — {date_str}
"""
        report_path.write_text(header, encoding="utf-8")

    with report_path.open("a", encoding="utf-8") as fh:
        fh.write(section)

    return report_path


def append_obsidian_report(
    now: datetime,
    dry_run: bool,
    market_open: bool,
    state: dict[str, Any],
    metrics: dict[str, float],
    snapshots: dict[str, TickerSnapshot],
    analysis: WatchlistAnalysis,
    executed_trades: list[dict[str, Any]],
    guardrail_notes: dict[str, str],
    logger: logging.Logger,
) -> Path:
    """Append daily paper-trading journal entry locally and to the configured journal directory."""
    date_str = now.strftime("%Y-%m-%d")

    mode_label = "DRY-RUN" if dry_run else "SIM-LIVE"
    time_label = now.strftime("%H:%M:%S %Z") or now.strftime("%H:%M:%S")
    callout = "info" if dry_run else "success"

    pos_rows = []
    for sym, pos in state["open_positions"].items():
        cur = snapshots[sym].current_price if sym in snapshots else float(pos["entry_price"])
        entry = float(pos["entry_price"])
        shares = float(pos["shares"])
        val = shares * cur
        pnl_usd = val - float(pos["cost_basis_usd"])
        pnl_pct = ((cur - entry) / entry * 100.0) if entry else 0.0
        pos_rows.append(
            f"| {sym} | {shares:.6f} | ${entry:.2f} | ${cur:.2f} | ${val:.2f} | "
            f"{pnl_usd:+.2f} ({pnl_pct:+.2f}%) |"
        )
    if not pos_rows:
        pos_rows.append("| — | — | — | — | — | No open positions |")

    sig_rows = []
    for dec in analysis.decisions:
        snap = snapshots[dec.symbol]
        safe_rat = dec.rationale.replace("|", "\\|").replace("\n", " ")
        safe_note = guardrail_notes.get(dec.symbol, "").replace("|", "\\|")
        sig_rows.append(
            f"| {dec.symbol} | ${snap.current_price:.2f} | {snap.change_1d_pct:+.2f}% | "
            f"{dec.action} | {dec.confidence:.2f} | {safe_note} | {safe_rat} |"
        )

    trade_rows = []
    for tr in executed_trades:
        safe_reason = str(tr["reason"]).replace("|", "\\|").replace("\n", " ")
        trade_rows.append(
            f"| {tr['side']} | {tr['symbol']} | ${tr['notional_usd']:.2f} | "
            f"${tr['fill_price']:.4f} (mkt ${tr['market_price']:.2f}) | `{tr['order_id']}` | {safe_reason} |"
        )
    if not trade_rows:
        trade_rows.append("| — | — | — | — | — | No trades executed this run |")

    section = f"""
---

## Run {time_label} [{mode_label}]

> [!{callout}] Market Regime & Simulator Summary
> - **Mode:** `{mode_label}` | **Engine:** Local `yfinance` Simulator (0.05% slippage) | **US Regular Market Open:** `{market_open}`
> - **Market Regime:** {analysis.market_regime}
> - **Guardrails:** Budget ${VIRTUAL_BUDGET_USD:.2f} | Max Pos ${MAX_POSITION_USD:.2f} | Max Open {MAX_OPEN_POSITIONS} | Min Conf {MIN_CONFIDENCE:.2f} | SL {STOP_LOSS_PCT * 100:.0f}% / TP +{TAKE_PROFIT_PCT * 100:.0f}% | Trades Today {state['trades_today']}/{MAX_TRADES_PER_DAY}

### Virtual $30 Portfolio vs. Day-1 Buy-and-Hold `SPY`

| Metric | Value | Notes |
|---|---:|---|
| Virtual Cash | ${metrics['cash_usd']:.2f} | Uninvested virtual budget |
| Virtual Positions Value | ${metrics['positions_value_usd']:.2f} | Marked to latest `yfinance` price |
| **Virtual Portfolio Equity** | **${metrics['equity_usd']:.2f}** | Start: ${VIRTUAL_BUDGET_USD:.2f} |
| **Virtual Portfolio Return** | **{metrics['portfolio_return_pct']:+.2f}%** | Realized P&L: ${float(state.get('realized_pnl_usd', 0.0)):+.2f} |
| `SPY` Benchmark Value (Day 1: {state['day1_date']} @ ${float(state['day1_spy_price']):.2f}) | ${metrics['spy_benchmark_usd']:.2f} | {float(state['spy_benchmark_shares']):.6f} shares @ ${metrics['spy_price']:.2f} |
| **`SPY` Buy-and-Hold Return** | **{metrics['spy_return_pct']:+.2f}%** | Passive baseline |
| **Alpha vs. `SPY`** | **{metrics['alpha_pct']:+.2f}%** | Portfolio minus SPY return |

### Open Virtual Positions ({len(state['open_positions'])}/{MAX_OPEN_POSITIONS})

| Symbol | Shares | Entry (w/ Slippage) | Current | Value | Unrealized P&L |
|---|---:|---:|---:|---:|---|
{chr(10).join(pos_rows)}

### AI Analyst Decisions (`gemini-3.5-flash-lite`)

| Symbol | Price | 1D % | Signal | Conf | Guardrail Outcome | Rationale |
|---|---:|---:|---|---:|---|---|
{chr(10).join(sig_rows)}

### Simulated Trades This Run

| Side | Symbol | Notional | Fill Price | Order ID | Reason |
|---|---|---:|---:|---|---|
{chr(10).join(trade_rows)}
"""
    local_path = _append_journal_file(LOCAL_JOURNAL_DIR, date_str, section)
    if OBSIDIAN_JOURNAL_DIR.parent.exists():
        try:
            return _append_journal_file(OBSIDIAN_JOURNAL_DIR, date_str, section)
        except OSError as exc:
            logger.warning(
                "Failed writing Obsidian journal %s (%s); kept local copy at %s",
                OBSIDIAN_JOURNAL_DIR,
                exc,
                local_path,
            )
    else:
        logger.warning(
            "Obsidian vault path unavailable (%s); kept local journal copy at %s",
            OBSIDIAN_JOURNAL_DIR.parent,
            local_path,
        )
    return local_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="$0 Local AI Paper-Trading Simulator")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run yfinance data, Gemini analysis, and guardrails without mutating saved portfolio state.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logger = configure_logger()
    mode_str = "DRY-RUN" if args.dry_run else "SIM-LIVE"

    try:
        with acquire_run_lock(logger):
            creds = load_credentials()
            now = datetime.now().astimezone()
            today_str = now.strftime("%Y-%m-%d")

            # Enforce 15-minute cooldown before fetching data/API calls on live runs.
            if not args.dry_run and STATE_FILE.exists():
                existing_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                enforce_live_cooldown(existing_state, now)

            market_open = is_us_market_open(now)
            snapshots = fetch_market_snapshots(WATCHLIST, news_limit=5)
            spy_price = snapshots[BENCHMARK_SYMBOL].current_price

            persisted_state = load_or_init_state(today_str, spy_price)
            if not args.dry_run:
                enforce_live_cooldown(persisted_state, now)
            working_state = (
                copy.deepcopy(persisted_state) if args.dry_run else persisted_state
            )

            analysis = analyze_watchlist(
                gemini_api_key=creds.gemini_api_key,
                snapshots=snapshots,
                open_positions=working_state["open_positions"],
                virtual_cash=float(working_state["virtual_cash_usd"]),
            )

            executed_trades, guardrail_notes = evaluate_and_execute(
                state=working_state,
                snapshots=snapshots,
                analysis=analysis,
                dry_run=args.dry_run,
                now=now,
            )

            metrics = compute_portfolio_metrics(working_state, snapshots)

            if not args.dry_run:
                working_state["last_live_run_at"] = now.isoformat(timespec="seconds")
                save_state(working_state)

            report_path = append_obsidian_report(
                now=now,
                dry_run=args.dry_run,
                market_open=market_open,
                state=working_state,
                metrics=metrics,
                snapshots=snapshots,
                analysis=analysis,
                executed_trades=executed_trades,
                guardrail_notes=guardrail_notes,
                logger=logger,
            )

            summary = (
                f"[{mode_str}] US Market Open={market_open} | Portfolio=${metrics['equity_usd']:.2f} "
                f"({metrics['portfolio_return_pct']:+.2f}%) | SPY=${metrics['spy_benchmark_usd']:.2f} "
                f"({metrics['spy_return_pct']:+.2f}%) | Alpha={metrics['alpha_pct']:+.2f}%"
            )
            logger.info("%s | trades=%d | journal=%s", summary, len(executed_trades), report_path)
            print(summary)
            for dec in analysis.decisions:
                print(
                    f"  {dec.symbol}: {dec.action} (conf={dec.confidence:.2f}) -> {guardrail_notes.get(dec.symbol, '')}"
                )
            print(f"Journal updated -> {report_path}")
            return 0
    except RunSkippedError as exc:
        logger.info("[%s] [SKIP] %s", mode_str, exc)
        print(f"[SKIP] {exc}")
        return 0
    except Exception:
        logger.exception("[%s] Unhandled error during bot execution", mode_str)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
