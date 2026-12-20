# AI Market Sentiment & Paper-Trading Simulator

A $0-cost, fully automated Python swing-trading research simulator that combines live multi-sector market data (`yfinance`), structured LLM sentiment & technical analysis (`gemini-3.5-flash-lite` + Pydantic), deterministic risk guardrails, and daily Markdown performance journaling.

---

## 1. Business Problem
Retail and student analysts testing systematic swing-trading hypotheses face two common barriers:
1. **Brokerage & Data Costs:** Paid market feeds and broker APIs create unnecessary overhead—and some paper-trading brokers restrict regional signups.
2. **Unstructured AI Signals:** Raw LLM market commentary lacks schema guarantees, position sizing discipline, stop-loss enforcement, and benchmark attribution, making it impossible to audit whether AI signals actually beat passive indexing (`SPY`).

**Solution:** A self-contained, zero-subscription Python simulation engine with hard-coded risk limits, realistic execution slippage (`0.05%`), automated benchmarking against Day-1 Buy-and-Hold `SPY`, and auditable daily Markdown journals.

---

## 2. System Architecture

```mermaid
flowchart LR
    A["Windows Task Scheduler (Mon-Fri 9:00 AM & 1:30 PM)"] --> B["run_bot.py (msvcrt Lock + 15m Cooldown)"]
    B --> C["market_data.py (yfinance Bars + Live Price + Top 5 News)"]
    C --> D["ai_analyst.py (Gemini 3.5 Flash Lite + Pydantic Schema)"]
    D --> E["Risk Guardrails (-3% SL / +5% TP / Conf >= 0.75 / Max 2 Trades/Day)"]
    E --> F["Atomic State Store (./state/portfolio_state.json)"]
    E --> G["Daily Markdown Journal (./logs/journal & Sync Folder)"]
```

- **Balanced Multi-Sector Watchlist (ETFs + Individual Stocks):**
  - **ETFs:** `SPY` (S&P 500), `QQQ` (Nasdaq-100), `XLF` (Financials)
  - **Large-Cap Stocks:** `AAPL`, `MSFT`, `NVDA`, `AMZN`, `GOOGL`, `JPM`, `COST`
- **Structured AI Output:** `ai_analyst.py` passes each ticker's asset class (`ETF` / `Stock`), 1D/5D/14D returns, SMA5/SMA14, RSI(14), 14D volatility, volume ratio, and top 5 news headlines into `gemini-3.5-flash-lite` constrained by Pydantic `WatchlistAnalysis` JSON schemas.

---

## 3. Engineering Features & Results

### Deterministic Risk Guardrails
| Guardrail | Configured Limit | Purpose |
|---|---|---|
| Virtual Capital | `$30.00` | Micro-portfolio simulation budget |
| Max Position Size | `$10.00` | Caps single-ticker exposure to 33.3% |
| Max Open Positions | `3` | Enforces diversification across watchlist |
| Min Execution Confidence | `0.75` | Filters out low-conviction LLM signals |
| Stop-Loss / Take-Profit | `-3.0%` / `+5.0%` | Hard automated exits run *before* new entries |
| Daily Trade Cap | `2` trades/day | Prevents overtrading during volatile sessions |
| Execution Slippage | `0.05%` | Models realistic bid-ask fill friction |

### Concurrency & Production Reliability
- **Exclusive Lockfile (`state/run.lock`):** Uses Windows `msvcrt.locking(..., LK_NBLCK)` with automatic stale-lock cleanup (`900s`) so overlapping scheduled catch-up tasks exit cleanly instead of racing on state.
- **15-Minute Live Cooldown:** Checks `last_live_run_at` before querying APIs or executing trades so back-to-back catch-up triggers cannot overwrite prior trades.
- **Atomic State Persistence:** Writes state via `.json.tmp` + `os.replace()` and mirrors daily reports locally if an external sync drive is temporarily unmounted.

### Verified 3-Week Results (`2026-11-30` → `2026-12-20`)
- **Live Benchmark Outperformance:** **+0.16% Alpha vs. `SPY`** (`$29.80` / `-0.67%` virtual equity vs. `$29.75` / `-0.83%` Day-1 `SPY` Buy-and-Hold).
- **Standout Swing Trade (Dec 17):** Captured **+4.25% (`+$0.42`)** intraday on `MSFT` by entering at oversold RSI (`23.87`, `$422.5011` fill) at `09:00` and exiting near target (`$440.4497` fill) at `15:13`.
- Full sanitized ledger: [docs/3-week-performance-summary.md](docs/3-week-performance-summary.md).

---

## 4. Local Setup

```bash
git clone https://github.com/MShamali05/ai-paper-trading-simulator.git
cd ai-paper-trading-simulator
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your Google AI Studio GEMINI_API_KEY in .env
```

Run a safe dry-run (evaluates live `yfinance` data, Gemini signals, and guardrails without mutating `./state/portfolio_state.json`):

```bash
python run_bot.py --dry-run
```

Run a live simulated session (updates `./state/portfolio_state.json` and appends today's Markdown journal):

```bash
python run_bot.py
```
