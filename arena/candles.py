"""End-labelled, unadjusted bars from the Sina source used by AKShare."""

import asyncio
import json
import logging
import sqlite3
from datetime import date, timedelta
from typing import NamedTuple

import httpx

from . import ledger, live_feed, market, universe

SOURCE = "新浪财经 · 不复权"
INDICES = {
    "sh000001": "上证指数",
    "sh000300": "沪深300",
    "sz399001": "深证成指",
    "sz399006": "创业板指",
}
URL = "https://quotes.sina.cn/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData"
log = logging.getLogger("uvicorn.error")


class Bar(NamedTuple):
    end: str
    open: int
    high: int
    low: int
    close: int
    volume: int
    amount: int | None


def clock(n):
    minutes = 570 + n if n <= 120 else 660 + n
    return f"{minutes // 60:02}:{minutes % 60:02}"


# The closing auction has a single print at 15:00.
SLOTS = {clock(i): i for i in [*range(1, 238), 240]}


def initialize():
    with ledger.database("candles", True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS bars(
          code TEXT, scale INTEGER, end TEXT, open INTEGER, high INTEGER,
          low INTEGER, close INTEGER, volume INTEGER, amount INTEGER, seen TEXT,
          PRIMARY KEY(code,scale,end)) WITHOUT ROWID""")


def parse(text, scale, started):
    rows = json.loads(text.partition("=(")[2].partition(");")[0])
    cutoff = (started - timedelta(seconds=3)).strftime("%Y-%m-%d %H:%M")
    bars = []
    for row in rows or []:
        if not isinstance(row, dict) or not isinstance(row.get("day"), str):
            continue
        end = row["day"][:16] if scale != 240 else row["day"][:10] + " 15:00"
        if end > cutoff or end[11:] not in SLOTS or SLOTS[end[11:]] % scale:
            continue
        try:
            prices = [market.fen(row[k]) for k in ("open", "high", "low", "close")]
            o, h, l, c = prices
            volume = int(row["volume"])
            amount = market.fen(row["amount"]) if row.get("amount") else None
        except (ValueError, ArithmeticError, TypeError, KeyError):
            continue
        if not 0 < l <= min(o, c) <= max(o, c) <= h or volume < 0:
            continue
        if amount is not None and not (l - 1) * volume <= amount <= (h + 1) * volume:
            amount = None
        bars.append(Bar(end, *prices, volume, amount))
    return bars


def store(code, scale, bars, seen):
    with ledger.database("candles", True) as db:
        db.executemany(
            "INSERT OR IGNORE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(code, scale, *b, seen.isoformat()) for b in bars],
        )


def read(db, code, scale, at, count, since=""):
    rows = db.execute(
        """SELECT end,open,high,low,close,volume,amount FROM bars
            WHERE code=? AND scale=? AND end BETWEEN ? AND ? AND seen<=?
            ORDER BY end DESC LIMIT ?""",
        (code, scale, since, at.strftime("%Y-%m-%d %H:%M"), at.isoformat(), count),
    )
    return [Bar(*r) for r in rows][::-1]


async def download(client, code, scale, count):
    symbol = code if code in INDICES else live_feed.exchange(code) + code
    started = ledger.now()
    response = await client.get(
        URL, params={"symbol": symbol, "scale": scale, "ma": "no", "datalen": count}
    )
    response.raise_for_status()
    seen = ledger.now()
    bars = parse(response.text, scale, started)
    if bars:
        store(code, scale, bars, seen)
    return bool(bars)


async def sync(client, jobs, stop, *, overnight=False):
    async def one(job):
        try:
            return await download(client, *job)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, sqlite3.Error):
            return False

    failed = 0
    for offset in range(0, len(jobs), 5):
        if stop.is_set() or (
            overnight and "09:00" <= ledger.now().strftime("%H:%M") < "15:10"
        ):
            return
        batch = jobs[offset : offset + 5]
        failed += len(batch) - sum(await asyncio.gather(*(one(j) for j in batch)))
        await asyncio.sleep(0.65 if overnight else 0.3)
    if failed:
        log.warning("K-line requests without data: %d of %d", failed, len(jobs))


def jobs_for(codes, focus, calendar, now):
    day = str(now.date())
    hm = now.strftime("%H:%M")
    opened = calendar.get(day)
    prior = max((d for d, v in calendar.items() if v and d < day), default=None)
    if not prior:
        return []
    live = opened and ("09:31" <= hm < "11:30" or "13:01" <= hm < "15:00")
    target = prior + " 15:00"
    if opened and hm >= "09:31":
        target = day + " " + (min(hm, "11:30") if hm < "13:01" else min(hm, "15:00"))
    daily = day if opened and hm >= "15:10" else prior
    urgent, normal, days = [], [], []
    pool = sorted(set(codes) | set(focus))
    with ledger.database("candles") as db:
        for i, code in enumerate(pool):
            last = read(db, code, 1, now, 1)
            due = not live or code in focus or i % 5 == now.minute % 5
            if due and (not last or last[-1].end < target):
                count = 1200
                if last and last[-1].end[:10] in (day, prior):
                    gap = SLOTS.get(target[11:], 240) - SLOTS[last[-1].end[11:]]
                    if target[:10] != last[-1].end[:10]:
                        gap += 240
                    count = max(12, gap + 3)
                (urgent if code in focus else normal).append((code, 1, count))
            prev = read(db, code, 240, now, 1)
            if not prev or prev[-1].end[:10] < daily:
                days.append((code, 240, 120))
    return urgent + normal + days


async def collect_pool(worker):
    last_run = None
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        while not worker.stop.is_set():
            now = ledger.now()
            hm = now.strftime("%H:%M")
            intraday = worker.calendar.get(str(now.date())) and (
                "09:31" <= hm <= "11:31" or "13:01" <= hm <= "15:01"
            )
            slot = (
                now.date(),
                now.hour,
                intraday,
                now.minute if intraday else now.minute // 10,
            )
            if worker.calendar and worker.pool and now.second >= 4 and last_run != slot:
                last_run = slot
                try:
                    jobs = jobs_for(
                        worker.pool["names"],
                        worker.all_focus | INDICES.keys(),
                        worker.calendar,
                        now,
                    )
                    await sync(client, jobs, worker.stop)
                except Exception:
                    log.exception("K-line cache refresh failed")
            await asyncio.sleep(1)


def target_end(calendar, now, scale):
    """Latest completed interval, with the same publication margin as parse()."""
    cutoff = now - timedelta(seconds=3)
    day = str(cutoff.date())
    if calendar.get(day):
        hm = cutoff.strftime("%H:%M")
        ends = [t for t, n in SLOTS.items() if t <= hm and n % scale == 0]
        if ends:
            return day + " " + ends[-1]
    prior = max(
        (d for d, opened in calendar.items() if opened and d < day), default=None
    )
    return prior + " 15:00" if prior else None


def fetch_count(scale, last, target):
    if scale != 240:
        if last and target and last[:10] == target[:10]:
            gap = SLOTS[target[11:]] - SLOTS[last[11:]]
            return max(12, gap // scale + 3)
        return 1200 if scale == 1 else 200
    if not last or not target:
        return 600
    days = (date.fromisoformat(target[:10]) - date.fromisoformat(last[:10])).days
    return min(600, max(3, days + 2))


def last_end(code, scale, now):
    with ledger.database("candles") as db:
        rows = read(db, code, scale, now, 1)
    return rows[0].end if rows else None


class ChartCache:
    """Only interactive charts can request an observation-only stock on demand."""

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=6, trust_env=False)
        self.locks = {}
        self.retry_after = {}
        self.slots = asyncio.Semaphore(4)

    async def refresh(self, code, scale, calendar):
        key = (code, scale)
        async with self.locks.setdefault(key, asyncio.Lock()):
            now = ledger.now()
            target = target_end(calendar, now, scale)
            last = last_end(code, scale, now)
            if last and target and last >= target:
                return None
            if key in self.retry_after and now < self.retry_after[key]:
                return "行情源暂无更新"
            try:
                async with self.slots:
                    await download(
                        self.client, code, scale, fetch_count(scale, last, target)
                    )
                latest = last_end(code, scale, ledger.now())
                if latest and (not target or latest >= target):
                    self.retry_after.pop(key, None)
                    return None
                reason = "行情源暂无更新"
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                reason = "行情源暂时不可用"
            self.retry_after[key] = ledger.now() + timedelta(seconds=30)
            return reason


def daily_jobs(codes, target, now):
    jobs = []
    with ledger.database("candles") as db:
        for code in codes:
            rows = read(db, code, 240, now, 1)
            last = rows[0].end if rows else None
            if not last or last < target:
                jobs.append((code, 240, fetch_count(240, last, target)))
    return jobs


async def collect_daily(worker):
    # Keep overnight history downloads independent of the minute rotation.
    completed = None
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        while not worker.stop.is_set():
            now = ledger.now()
            hm = now.strftime("%H:%M")
            target = target_end(worker.calendar, now, 240)
            if target and target != completed and (hm >= "15:10" or hm < "09:00"):
                try:
                    codes = (
                        set(universe.load().get("codes", []))
                        - worker.pool.get("names", {}).keys()
                    )
                    if codes:
                        jobs = daily_jobs(sorted(codes), target, now)
                        await sync(client, jobs, worker.stop, overnight=True)
                        completed = target
                except Exception:
                    log.exception("Daily observation K-line update failed")
            await asyncio.sleep(60)


async def collect(worker):
    await asyncio.gather(collect_pool(worker), collect_daily(worker))
