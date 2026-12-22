# AI-Stock-Arena

[简体中文](README.md) · **English**　|　[Quick start](#quick-start) · [User guide](docs/guide.en.md) · [Architecture](ARCHITECTURE.md) · [Roadmap](docs/roadmap.md)

A local paper trading platform for mainland Chinese A-shares. Trace a simulated fill back to the quote timestamp, the model’s cited memories and its trade rationale. See which proposals passed the risk checks, which orders filled and why others failed.

Each account starts with **CNY 100,000 in virtual cash**. The benchmark is the **CSI 300 Total Return Index (H00300)**. Only **DeepSeek** makes automated decisions in live paper trading. GPT automation is paused. The app has no brokerage connection and sends no real orders.

**Demo · 91 trading days of synthetic data**

GPT and DeepSeek are account labels in this screenshot. Prices, decisions and returns are simulated. These figures cannot be used to compare model performance.

![Demo equity curves and leaderboard showing returns, maximum drawdown and the percentage of profitable sales](docs/images/demo-overview.png)

## Quick start

> [!IMPORTANT]
> **The demo needs no model API key.** The server starts background market data collection at launch. If a DeepSeek key is already configured, live tasks can incur charges automatically. **There is no daily or per-request spending cap.** Switching modes or closing the browser leaves these tasks running.

Use Git, Python 3.11 and Node.js 22 or 24. These commands assume Windows PowerShell and read access to the repository.

```powershell
git clone https://github.com/hell89674-cmyk/AI-Stock-Arena.git
cd AI-Stock-Arena
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci
npm.cmd run build
.\.venv\Scripts\python.exe run.py
```

Open the [local app](http://127.0.0.1:8000/). Run one server instance and press `Ctrl+C` to stop it. Keep it bound to localhost because the app has no login system.

### Make your first paper trade

The UI is in Chinese. The labels below match the buttons in the app.

1. Use the top-right mode selector to switch from **实时模拟盘** (Live paper trading) to **演示环境** (Demo). A fresh ledger contains 91 trading days ending on 2026-09-10.
2. Click **导入决策** (Import decision), select **DeepSeek 示例** (DeepSeek example) and click **确认导入并锁定** (Confirm and lock). You can also load the [DeepSeek JSON](examples/deepseek.json) or [GPT JSON](examples/gpt.json).
3. Click **推进一日** (Advance one day) and confirm. The date should change to 2026-09-11. Open **交易记录** (Trades) to inspect the fill price, fees or rejection reason.
4. In **持仓明细** (Holdings), select the account you just used. With the built-in **DeepSeek 示例** on a fresh ledger, expect 100 shares of Shanghai Pudong Development Bank (600000).

The files use timestamps for the initial ledger. After advancing, generate a fresh example in the UI. The demo calendar ends in December 2026.

## Choose a mode

| Mode | Market data | Decision source |
|---|---|---|
| 演示环境 · Demo | Synthetic daily bars for 16 stocks | Seeded examples and imported JSON |
| 历史回放 · Historical replay | Historical 5-minute bars for 5 stocks | Two local intraday rules. Advance 1 or 5 days |
| 公开行情 · Public daily data | Closed daily bars for 16 stocks | Imported JSON. Receipt time determines the earliest eligible open |
| 实时模拟盘 · Live paper trading | CSI 300 constituents and existing holdings | With an API key, DeepSeek selects stocks and proposes simulated orders |

Each mode has a separate ledger. The first three modes use no LLM for their own decisions. The sentiment dashboard can also monitor A-shares across Shanghai, Shenzhen and Beijing without expanding the tradable universe.

<details>
<summary>View the market sentiment dashboard at the CSI 300 close</summary>

![Market breadth, the share of advancing stocks through the session, the return distribution and price-limit activity](docs/images/market-sentiment.png)

The snapshot shows the CSI 300 on 2026-12-22. The sentiment score is experimental. Stock research also covers five levels of market depth, seven bar intervals and company announcements.

</details>

## How live paper trading works

**Python, FastAPI and SQLite** power the backend. The UI uses **React, TypeScript and Vite**. AKShare supplies constituent lists, BaoStock provides the trading calendar, Tencent supplies default quotes and Sina supplies price bars. See the [data and scheduling guide](docs/guide.en.md#live-paper-trading).

```mermaid
flowchart TD
    Q["Quotes, disclosures and account state"] --> T["Scheduled every 2 minutes"]
    Q --> E["Market event"]
    T --> A["DeepSeek"]
    E --> A
    A <-->|On demand| D["Bars, order book and trade history"]
    A -->|Proposal| G["Local risk checks"]
    G -->|Accepted| F["Match against later quotes"]
    G -->|Rejection| L[("SQLite ledger")]
    F -->|Execution report| L
    L --> M["Trade history and daily review"]
    M -->|Next decision| A
```

- **Screening and monitoring.** During trading hours the model reviews holdings and watchlist stocks every two minutes. A full scan replaces that review every ten minutes. Market events can trigger a separate analysis. A local loop checks holdings and pending orders about every five seconds. An alert alone cannot authorize a trade.
- **Research and memory.** Each decision has a fixed data cutoff. DeepSeek can request two rounds of up to eight tools each, with at most four concurrent reads. Context includes recent decisions and execution reports, available reviews from the last five settled trading days, and validated lessons.
- **Risk controls.** Under T+1, shares bought today cannot be sold today. Intraday sales draw on eligible inventory. Leverage, short sales and trading stocks under special treatment (ST) are prohibited. Purchases face a 15% single-stock cap plus checks for halts, price limits, lot size, cash and fees.
- **Audit and review.** Open **决策中心** (Decision center) to compare proposals, tool failures and execution reports. Settlement and review are attempted after 18:00 Beijing time on trading days. Review generation and catch-up pause on weekends.

### Enable DeepSeek

On Windows, enter a [DeepSeek API key](https://platform.deepseek.com/api_keys) under **实时模拟盘 → 模型设置** (Live paper trading → Model settings). Alternatively, set `ARENA_DEEPSEEK_API_KEY` before starting the server. The environment variable takes precedence over the encrypted local file. The model provider receives relevant market data, simulated account state, trade history and tool results.

The decision center estimates daily costs. Event analysis, follow-up calls, reviews and paid API checks can all incur charges. To stop model calls, remove the configured key. If you used an environment variable, clear it and restart. See [costs and disabling the model](docs/guide.en.md#costs-and-controls).

## Development and documentation

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
npm.cmd run build
```

- [English user guide](docs/guide.en.md) · [Local API explorer](http://127.0.0.1:8000/docs) (requires a running server) · [Execution and metrics](docs/guide.en.md#execution-and-metrics)
- Design notes in Chinese cover [scheduled and event-driven decisions](docs/phase6c.md), [layered memory](docs/phase6d.md), [position plans](docs/phase7d.md), [tool scheduling and replay](docs/phase7c.md) and [decision evaluation](docs/phase7.md).

For simulation and research only. Public feeds can lag or have gaps. Simulated fills cannot reproduce exchange queue priority, full market depth or all slippage. The results are not investment advice.
