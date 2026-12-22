# AI-Stock-Arena user guide

[Back to the README](../README.en.md) · [简体中文](guide.zh-CN.md) · **English**

[Setup](#setup) · [Daily modes](#daily-modes) · [Replay](#historical-replay) · [Live paper trading](#live-paper-trading) · [Costs](#costs-and-controls) · [Daily review](#daily-review) · [API](#api) · [Troubleshooting](#troubleshooting)

## Setup

Follow the [quick start](../README.en.md#quick-start) to install dependencies and build the UI. Run the commands below in PowerShell from the repository root. All session times are in Beijing time (UTC+8). Links to `127.0.0.1` point to the server on your own computer.

> [!IMPORTANT]
> Starting the server starts the market data workers, even if you only view the demo. A previously saved DeepSeek key or the `ARENA_DEEPSEEK_API_KEY` environment variable can enable billable background calls. There is no spending cap. For a first demo, use an installation without either credential.

```powershell
.\.venv\Scripts\python.exe run.py
```

Open the [dashboard](http://127.0.0.1:8000/) or [FastAPI explorer](http://127.0.0.1:8000/docs). Run one instance and keep the computer awake and online for live data. Closing the browser leaves the server running. Press `Ctrl+C` in the server terminal to stop it. The application does not register itself for automatic startup. It has no login system. Keep the binding on localhost.

Run `npm.cmd run dev` in a separate terminal for frontend development. Vite proxies API calls to port 8000. Use the backend's own page to configure keys. Rebuild with `npm.cmd run build` to serve frontend changes through `run.py`.

Each mode has a separate SQLite ledger under `data/`. A fresh clone contains no credentials, account history or market cache. Existing installations keep their local data across restarts. Stop the server before copying the data directory.

## Daily modes

### Demo · 演示环境

1. Switch modes in the top-right corner. A fresh demo starts with 91 synthetic trading days from 2026-05-06 to 2026-09-10. Each account started with CNY 100,000. The screen shows balances at the end of the seeded period.
2. Select **导入决策** (Import decision). Use a generated example or load [GPT](../examples/gpt.json) or [DeepSeek](../examples/deepseek.json). The files use the original ledger date. For later dates, generate a fresh example in the UI.
3. Confirm to lock the decision. The demo clock accepts a time from 15:00 on the last settled date up to, but excluding, 09:15 on the next trading day. Each account may submit only once at a given timestamp. The app processes submissions in receipt order and orders within a file in array order.
4. Select **推进一日** (Advance one day) and confirm. Check **交易记录** (Trades) for fills, fees and rejections, **持仓明细** (Holdings) for end-of-day positions and **决策中心** (Decision center) for the original timestamp, receipt time and rationale.

Holdings defaults to GPT in Demo. Select DeepSeek to inspect that account. The built-in DeepSeek example buys 600000, while the DeepSeek file in this repository buys 600276.

The demo calendar ends in December 2026 and cannot advance into an unsettled future date. The local database is `data/demo.db`.

### Public daily data · 公开行情

Select **同步首日基准** (Sync initial benchmark) to initialize both accounts with cash. Each subsequent sync settles one closed session. Sync even when there are no orders to maintain a daily equity history. The first sync and catch-up can request the current day after 16:00. If the feed is incomplete, wait and retry. The app does not fill gaps with synthetic prices.

Eligibility follows server receipt time. An order received before 09:15 can participate at the next eligible open, including that day. At or after 09:15 it rolls forward to the next trading day. New files cannot trade at past opens during catch-up. The app cannot verify what an external file's author knew when writing it. The database is `data/public.db`.

## Historical replay

Open [历史回放](http://127.0.0.1:8000/#quant). On a fresh installation, use **更新回放行情** (Update replay data). Advance one or five days per action. The first day sets the baseline. The following day the rules target an initial position of roughly CNY 8,500 per stock, rounded down to board lots.

- The sample starts on 2026-11-02. It covers China Merchants Bank, Ping An Bank, CITIC Securities, East Money and Ping An Insurance. It uses unadjusted BaoStock five-minute and daily bars plus H00300 closes. Downloads cover at most 61 calendar days per request, with today's data eligible after 18:00. Files live in `data/bars/` and `data/quant.db`.
- GPT and DeepSeek label two local strategies. One buys first and sells later, the other sells eligible inventory before buying back. They check prices every 15 trading minutes from 09:45. The entry thresholds are 0.8% below or above the previous close, with a first leg targeting about CNY 4,500. They try to restore the opening quantity at a 0.8% spread or at 14:45.
- Rules use closed intervals and the account state available at decision time. A 09:45 signal can first fill at the 09:50 open. The lunch break moves fills to the next eligible interval. Cash, fees, T+1, price limits and the position cap still apply. A round trip may remain incomplete.
- The paired intraday result deducts fees for both legs and already contributes to equity. Realized profit on a sale uses weighted average cost. Do not add these two metrics together.

## Live paper trading

Open [实时模拟盘](http://127.0.0.1:8000/?group=6d#live). The current live account uses DeepSeek with layered memory (6D). GPT automation is paused. The former 6C comparison account stopped after the 2026-12-21 close. Its history stays separate. Scheduled and event-driven decisions are both active on 6D.

| Page | What to check |
|---|---|
| [竞技总览 · Overview](http://127.0.0.1:8000/?group=6d#live) | Account value, quote freshness, active alerts and authorized exits |
| [市场情绪 · Sentiment](http://127.0.0.1:8000/?page=sentiment#live) | Breadth, sector rankings, one snapshot per minute and an experimental sentiment score |
| [个股研究 · Research](http://127.0.0.1:8000/?page=research#live) | Company information, valuations, financials, disclosures, comparisons and estimated flows |
| [决策中心 · Decision center](http://127.0.0.1:8000/?page=costs#live) | API usage, rationale, tools, missing evidence, order proposals, execution reports and factual checks |
| [每日复盘 · Review](http://127.0.0.1:8000/?page=review#live) | Settlement, review narrative and the next session's conditions |
| [策略分析 · Strategy](http://127.0.0.1:8000/?page=strategy#live) | Position plans, revisions, fills and outcomes after 30 trading minutes and 1, 3, 5 or 20 trading days |

### Feeds and timing

- BaoStock supplies the trading calendar. AKShare retrieves the CSI 300 roster, cached at `data/hs300.json`. If the after-close refresh fails, the last valid roster stays in use. Stocks removed from the index remain monitored while held.
- Default Tencent quotes include price, previous close, cumulative volume and source time. Quotes are requested in batches of 100 each minute from 09:30–11:30 and 13:00–15:00. The usual offset is 8 seconds, rising to 12 at session boundaries and from 14:56. If you have separate access to [Tushare real-time daily data](https://tushare.pro/document/1?doc_id=372), set `ARENA_TUSHARE_TOKEN` before launch. Without it the Tushare quote path stays off.
- A separate monitor checks positions and outstanding orders about every five seconds. The UI polls the ledger on its own five-second cycle. Neither loop requests model reasoning on each tick.
- The [broader dashboard](http://127.0.0.1:8000/?page=sentiment&scope=all#live) observes Shanghai, Shenzhen and Beijing A-shares in batches of 100 with up to five concurrent batches. At 5,582 stocks that is about 56 extra quote requests per minute. An early estimate for `data/wide.db` was about 150 MiB per trading day. There is no automatic pruning. Stale, future-dated and low-coverage snapshots are excluded from decision inputs.

### Decisions and execution

On trading days the scheduler runs on even minutes from 09:30–11:28 and 13:00–14:54. Up to 118 scheduled decisions include 24 full scans. Between scans, the model receives holdings and the latest same-day watchlist and order candidates. When no list or position is available, the fallback selects up to 30 stocks ranked by price times cumulative volume.

Sharp declines, breakouts, unusual volume, market or sector changes, announcements and model-defined reminders can trigger a separate analysis. A newer event may supersede a pending answer. The engine checks current conditions and account state again before acting. A triggered protective order takes precedence, followed by the event decision in a same-stock conflict.

| Control | Behavior |
|---|---|
| Scheduled response | 100 seconds from snapshot time, shared across the initial request and follow-ups |
| Event response | No thinking countdown. Stale events and replies crossing the lunch break or closing auction lose authority |
| Quote quality | Skip the minute decision below 90% coverage, with missing holding quotes or when quotes exceed the 55-second freshness limit. The fast monitor requires quotes within 10 seconds |
| Orders | Up to 8 per decision and 8 holdings per account. Direct orders expire within 60 seconds and no later than 11:30 or 14:57 |
| Fills | Establish a volume baseline on the first valid quote after activation. Use later quotes and incremental volume, estimate adverse slippage from the best opposing quote when available and cancel the unfilled remainder |

A buy requires a reason, horizon, profit-taking condition, stop or invalidation condition and intraday plan. A written plan cannot trigger a sale. The model may explicitly authorize a one-time exit against eligible inventory. New purchases cannot be sold the same day. Orders for multiple symbols share the same cash and available position slots.

### Tools, plans and memory

DeepSeek uses high reasoning effort for the main decision, follow-ups, regeneration and reviews. The application budgets 36,000 bytes for a full scan and 19,000 for focused or event decisions, including reserves. These are **base input budgets**. The position-plan reminders and layered memory are injected afterward, so a complete request can be larger. The app does not specify `max_tokens`.

- All queries share the initial decision cutoff. Each decision can use two tool rounds with up to eight requests per round and four concurrent reads. Strategy-memory writes run serially. Each batch uses one model follow-up. Identical requests reuse results within the same decision. Fresh evidence shares 24 KiB per round.
- The full scan provides six technical fields for holdings. Other candidates share the same four fields, including age, five-minute change, volume ratio and distance from VWAP. When space runs short, the scan removes VWAP for all such candidates before trimming the tool list. Missing or stale values are marked unknown.
- Trade memory follows actual fills. It preserves purchase reasons and plans for the current holding cycle, the latest sale and intraday inventory changes. Closing a position ends the cycle. Same-day transactions that need a buyback remain visible.
- Short-term memory includes up to five recent decisions with the execution reports available at the cutoff, plus up to eight of today's fills. Medium-term memory summarizes available reviews from the last five settled sessions. Long-term memory can include up to three previously validated lessons relevant to the current market and stocks. Pending hypotheses have no trading authority.
- The decision center records tool batches, timing, reuse, evidence sizes, failures and usage. Check actual fills and available shares before interpreting a proposed plan as an executed trade.

### Charts and data quality

From **市场情绪** (Sentiment), select a stock or search for its six-digit code. [An example five-minute chart response](http://127.0.0.1:8000/api/live/bars/600036?period=5) contains up to 120 closed bars. Prices and moving averages are in fen, volume in shares. The chart checks for updates every 30 seconds. Use the pointer or focus the chart and press the arrow keys.

Sina data is cached in `data/candles.db`. Holdings, watched stocks and order candidates get priority each minute. Other constituents rotate across five batches. The app skips incomplete aggregated bars for the trading pool. Prices are unadjusted. Public quotes and bars can arrive late or be missing, and corporate actions can distort comparisons.

Stocks outside the trading pool can be marked **仅观察** (Observation only). The app obtains closed bars on demand and backfills eligible daily history after 15:10 and before 09:00. Chart access grants no permission to place orders or expand model queries.

The `get_kline` tool defaults to the latest 20 five-minute bars. Supported intervals are 1, 5, 15, 30 and 60 minutes, daily and weekly. An explicit `all` request returns up to 20 bars per interval. Single-interval pages have up to 140 bars. Use the actual `next_offset` to fetch older bars when the evidence budget shortens a page. Read field names from `columns`.

## Costs and controls

**Enabling the model.** On Windows, open **实时模拟盘 → 模型设置** and enter a [DeepSeek key](https://platform.deepseek.com/api_keys). The local file uses Windows DPAPI for the current user. Alternatively, provide `ARENA_DEEPSEEK_API_KEY` to the server process. The environment variable takes precedence and disables the file editor. Saving a key does not perform a paid test. Eligible future tasks can start automatically.

**Disabling the model.** For a stored key, choose **移除** (Remove) in Model settings. For an environment variable, stop the process, clear the variable from its launch environment and restart. A previously saved key can become active again after the environment override is removed. Remove both sources and confirm the UI reports **待配置密钥** (Awaiting key). Existing simulated orders can still be matched.

**Data leaving the computer.** Model calls send relevant market data, simulated portfolio and position information, trade and review context and requested tool results to DeepSeek. Keep raw logs, local ledgers, credentials and API responses out of commits and issue reports.

**Usage and billing.** The [decision center](http://127.0.0.1:8000/?page=costs#live) groups calls by the Beijing date on which they were sent. It includes scheduled decisions, event analysis, tool follow-ups, regenerated answers, reviews and tests. No daily or per-call cost limit applies. The [local estimator](../arena/costs.py) uses provider token counts and hard-coded rates. It counts reasoning as output once, treats unknown cache hits as misses and flags missing usage separately. Compare with [provider pricing](https://api-docs.deepseek.com/quick_start/pricing/) and your actual bill. The app cannot see calls made by other applications.

**Optional paid checks.** These require a key and cached closing quotes. Run only the command you intend to pay for. The first two use one model request each. The last can send up to two. Checks use an isolated virtual account and do not enter the live order or ranking pipeline.

```powershell
.\.venv\Scripts\python.exe -m arena.test_deepseek
.\.venv\Scripts\python.exe -m arena.test_deepseek --minute
.\.venv\Scripts\python.exe -m arena.test_deepseek --minute --kline
```

## Daily review

After 18:00 on trading days the server attempts to obtain closing quotes and H00300, settle the day and build the review. Until then the live benchmark uses the last settled close and intraday rankings are estimates. There is no report for the opening baseline. Saturday and Sunday skip review generation and catch-up. On weekdays the maintenance loop can process one outstanding settled date at a time.

The ledger supplies equity changes, benchmark-relative performance, realized gains and losses, expenses and unfilled orders. Where available, DeepSeek reviews the opening plan, selected decisions and their outcomes. The next decision can use the previous session's observation plan and the rolling review summaries. A review cannot place orders. There is at most one review request per date being reviewed. When analysis is unavailable, the account statistics remain visible.

## API

See the [local API explorer](http://127.0.0.1:8000/docs) for schemas. For daily and replay endpoints, account amounts are in fen (100 fen per CNY), quantities are in shares, and index values are in points. Use ISO 8601 timestamps with a time zone. `mode` is `demo`, `public` or `quant` where applicable.

| Endpoint | Purpose |
|---|---|
| `GET /api/{mode}` | Settled sessions, accounts, market, decisions and results |
| `POST /api/{mode}/decisions` | Demo or public only. Submit one file with 1–50 BUY or SELL orders. Do not specify a price |
| `POST /api/{mode}/advance` | Send `{"last_day":"2026-09-10"}` for a fresh demo. Use `null` as the initial public date. Replay accepts `count` of 1 or 5. Stale requests are rejected |
| `POST /api/quant/sync` | Download more closed sessions for replay |
| `GET /api/live` | Inspect live account state, latest quotes and usage. No manual advance |
| `GET /api/live/sentiment` | Read the sentiment snapshot with `scope=pool` or `scope=all` |

## Execution and metrics

These are the simulation's assumptions. The daily engine models regular sessions for 16 established listings. Buys at the opening upper limit and sells at the lower limit are rejected. Suspended and ST stocks cannot trade. The engine checks T+1 inventory, cash and lot sizes. It prohibits leverage and short selling. A purchase must keep a stock within 15% of post-fee equity. Price appreciation alone does not force a sale.

The daily model uses opening prices, a 10% band for main-board stocks and 20% for ChiNext and STAR stocks. Main-board and ChiNext purchases use lots of 100 shares. STAR purchases start at 200 shares. A remaining odd lot must be sold in full. Modeled fees are 0.025% commission with a CNY 5 minimum per fill, 0.001% transfer fees on each side and 0.05% stamp duty on sales. Each fee is rounded to the nearest fen.

Account NAV divides cash, dividend receivables and marked holdings by starting capital. Benchmark NAV divides the H00300 close by its initial level. Maximum drawdown tracks the largest decline from a prior peak. Win rate is the share of profitable executed sales after fees, using weighted average cost. It is undefined before the first sale.

Daily mode cannot reconstruct intraday halts, queue depth, all corporate actions or actual slippage. Live paper trading uses later quotes and volume changes, with the same limitations on exchange-level fidelity. SQLite triggers protect recorded history against normal updates and deletions. A person with filesystem access can still replace a database.

## Verification

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
npm.cmd run build
```

The default tests use temporary ledgers and simulated inputs without paid model calls. Additional [historical verification](phase7c.md) requires specific local account snapshots that are not included in the repository.

## Troubleshooting

- **No frontend at startup.** Check that you are in the folder containing `run.py` and `package.json`. Run `npm.cmd ci` and `npm.cmd run build`. The Vite development server alone does not generate `dist/index.html`.
- **Empty live dashboard.** The first run needs internet access for the calendar, constituents and closing baseline. Try Demo while waiting. Check timestamps before using a previous close as today's value.
- **No key editor.** Open the backend page on localhost. Windows file editing is unavailable when the environment variable overrides the file. On other platforms use the project-specific environment variable.
- **Rejected example timestamp.** Generate a new example for the current demo date. Do not resubmit a locked decision for the same account at the same time.
- **Missing 6D ledger during migration.** Stop the service and back up the data. If `data/live.db` or an existing `data/6d/` is present, check that `data/6d/live.db` and `data/6d/strategy.db` were transferred together. The application will not rebuild 6D from the old control account.
