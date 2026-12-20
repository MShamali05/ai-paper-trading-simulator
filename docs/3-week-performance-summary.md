# 3-Week Simulated Paper-Trading Performance Summary (Nov 30 – Dec 20, 2026)

Sanitized audit of the first 3 weeks of live automated runs under strict risk guardrails (`$30.00` virtual budget, `$10.00` max position, `3` max open positions, `0.75` minimum AI confidence, `-3%` stop-loss, `+5%` take-profit, `2` max trades/day, `0.05%` execution slippage).

## Portfolio Snapshot (as of 2026-12-20)

| Metric | Value | Notes |
|---|---:|---|
| Starting Virtual Budget (Day 1: `2026-11-30`) | $30.00 | 100% self-contained local simulator |
| Uninvested Cash | $19.77 | Available for next high-conviction entry |
| Open Position (`1 / 3`) — `QQQ` (ETF) | $10.03 | `0.014793` sh @ `$675.98` → `$677.90` (`+$0.03` / `+0.28%`) |
| **Virtual Portfolio Equity** | **$29.80 (-0.67%)** | Realized P&L across closed trades: `-$0.23` |
| **`SPY` Day-1 Buy-and-Hold Benchmark** | **$29.75 (-0.83%)** | `0.040901` sh from `2026-11-30` (`$733.48` → `$727.39`) |
| **Live Alpha vs. `SPY`** | **+0.16%** | Outperforming passive `SPY` benchmark |

## Sanitized Trade Ledger (11 Executions)

| # | Timestamp (ET/CT) | Side | Symbol | Notional | Shares | Market → Fill (`0.05%` slip) | Realized P&L | Trigger & Rationale |
|---:|---|---|---|---:|---:|---|---:|---|
| 1 | `2026-11-30 14:55:41` | `BUY` | `MSFT` | $10.00 | 0.020478 | $488.08 → $488.3240 | — | `AI_BUY` (`0.80`) oversold RSI (`20.4`) pullback entry |
| 2 | `2026-11-30 14:55:41` | `BUY` | `NVDA` | $10.00 | 0.066118 | $151.17 → $151.2456 | — | `AI_BUY` (`0.78`) strong 5D momentum (`+20.43%`) |
| 3 | `2026-12-01 11:51:54` | `SELL` | `MSFT` | $9.71 | 0.020478 | $474.52 → $474.2827 | -$0.29 (-2.88%) | `AI_SELL` (`0.85`) risk cut near -3% stop-loss |
| 4 | `2026-12-01 13:30:04` | `SELL` | `NVDA` | $10.35 | 0.066118 | $156.65 → $156.5717 | +$0.35 (+3.52%) | `AI_SELL` (`0.85`) locked in +3.52% swing gain |
| 5 | `2026-12-03 13:04:35` | `BUY` | `QQQ` | $10.00 | 0.014831 | $673.93 → $674.2670 | — | `AI_BUY` (`0.81`) reclaimed short-term SMAs |
| 6 | `2026-12-03 13:04:35` | `BUY` | `SPY` | $10.00 | 0.013507 | $740.00 → $740.3700 | — | `AI_BUY` (`0.78`) reclaimed 5D & 14D moving averages |
| 7 | `2026-12-07 17:08:40` | `SELL` | `QQQ` | $9.55 | 0.014831 | $644.16 → $643.8379 | -$0.45 (-4.51%) | `STOP_LOSS` rule triggered (`-4.47% <= -3.0%`) |
| 8 | `2026-12-07 17:08:40` | `SELL` | `SPY` | $9.74 | 0.013507 | $721.14 → $720.7794 | -$0.26 (-2.65%) | `AI_SELL` (`0.85`) macro headwind exit near stop |
| 9 | `2026-12-17 09:00:04` | `BUY` | `MSFT` | $10.00 | 0.023669 | $422.29 → $422.5011 | — | `AI_BUY` (`0.78`) oversold dip (RSI `23.87`) |
| 10 | `2026-12-17 15:13:27` | `SELL` | `MSFT` | $10.42 | 0.023669 | $440.67 → $440.4497 | **+$0.42 (+4.25%)** | `AI_SELL` (`0.85`) captured intraday rebound near +5% target |
| 11 | `2026-12-18 14:23:43` | `BUY` | `QQQ` | $10.00 | 0.014793 | $675.64 → $675.9778 | — | `AI_BUY` (`0.82`) breakout above SMA5 (`+2.19%` day) |

## Highlight: Dec 17 `MSFT` +4.25% Swing Trade
- **Entry (`09:00:04`):** `MSFT` had pulled back sharply with a 14-day RSI of `23.87`. Gemini 3.5 Flash Lite flagged an oversold dip-buy (`conf = 0.78`), opening a `$10.00` notional position at `$422.5011` (after `0.05%` slippage).
- **Exit (`15:13:27`):** `MSFT` rebounded `4.25%` intraday; the afternoon run exited at `$440.4497` (`conf = 0.85`), locking in **`+$0.42` (`+4.25%`)** before close.

## Production Reliability Fix: Concurrent Catch-Up Race Condition
- **Incident:** When Windows Task Scheduler woke from sleep (`-StartWhenAvailable`), the Morning and Afternoon scheduled tasks fired within 1 second of each other (observed on Dec 7, 8, 9, 11, and 18), creating a read-modify-write race where the second run overwrote `portfolio_state.json`.
- **Fix Implemented:**
  1. **OS-Level Exclusive Lockfile (`state/run.lock`):** Non-blocking `msvcrt.locking(..., msvcrt.LK_NBLCK, 1)` with stale-lock cleanup (`900s`) immediately exits duplicate instances cleanly.
  2. **15-Minute Live Cooldown (`RUN_COOLDOWN_SECONDS = 900`):** Blocks back-to-back live catch-up executions via `last_live_run_at` persisted atomically (`os.replace`) in `portfolio_state.json`.
  3. **Resilient Journaling & Logging:** Mirrors daily Markdown reports to `./logs/journal/YYYY-MM-DD.md` and logs errors to `./logs/bot.log` whenever an external sync drive is offline.
