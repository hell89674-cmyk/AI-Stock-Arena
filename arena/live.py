"""Forward-only minute paper trading. The clock and prices are server inputs."""

import asyncio
import itertools
import json
import logging
import sqlite3
from datetime import date, datetime, time, timedelta
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import monotonic

import httpx

from . import (
    actions,
    ai,
    candles,
    execution,
    experiment,
    fast,
    feeds,
    industries,
    ledger,
    live_feed,
    market,
    portfolio,
    research_feed,
    review,
    sentiment,
    signals,
    strategy,
    technical,
    wide,
)
from .engine import MODELS, STOCKS, snapshot_prices

INTERVALS = (("09:30", "11:30"), ("13:00", "15:00"))
log = logging.getLogger("uvicorn.error")


def session(stamp):
    t = stamp.strftime("%H:%M")
    return any(start <= t <= end for start, end in INTERVALS)


def poll_time(minute):
    hm = minute.strftime("%H:%M")
    # Wait for the opening quote and the final session print at the boundaries.
    second = 8 if "09:30" < hm < "11:30" or "13:00" < hm <= "14:55" else 12
    return minute.replace(second=second, microsecond=0)


def next_poll(now, calendar):
    for day, opened in sorted(calendar.items()):
        if not opened or day < str(now.date()):
            continue
        for start, end in INTERVALS:
            first = datetime.fromisoformat(day + "T" + start + ":00+08:00")
            candidate = poll_time(max(first, now))
            if candidate <= now:
                candidate = poll_time(candidate + timedelta(minutes=1))
            if candidate.date() == first.date() and candidate.strftime("%H:%M") <= end:
                return candidate.isoformat()
    return None


def check_quotes(received, quotes, expected):
    fresh = {}
    for code, q in quotes.items():
        stamp = datetime.fromisoformat(q["time"])
        if 0 <= (received - stamp).total_seconds() <= 55 and session(stamp):
            fresh[code] = q
    if not fresh or len(fresh) * 10 < expected * 9:
        raise ValueError("有效行情不足 90%")
    return fresh


def held_codes(accounts):
    return {c for a in accounts.values() for c in a["positions"]}


def last_snapshot(db, day=None, *, cutoff=None):
    if cutoff is not None:
        row = db.execute(
            """SELECT snapshot FROM ticks WHERE slot LIKE ? AND slot<=?
               AND json_extract(snapshot,'$.stamp')<=? ORDER BY slot DESC LIMIT 1""",
            ((day or "") + "%", cutoff, cutoff),
        ).fetchone()
        if not row:
            return None
        frozen = live_feed.normalize_snapshot(json.loads(row[0]))
        return fast.overlay(db, frozen, cutoff) if "fast" in frozen else frozen
    row = db.execute(
        "SELECT snapshot FROM ticks WHERE slot LIKE ? ORDER BY slot DESC LIMIT 1",
        ((day or "") + "%",),
    ).fetchone()
    return (
        fast.overlay(db, live_feed.normalize_snapshot(json.loads(row[0])))
        if row
        else None
    )


def mark(accounts, quotes):
    for a in accounts.values():
        a["equity"] = (
            a["cash"]
            + a.get("receivable", 0)
            + sum(p["qty"] * quotes[c]["close"] for c, p in a["positions"].items())
        )


def begin_day(accounts):
    books = {}
    for model, a in accounts.items():
        base = {c: p["qty"] for c, p in a["positions"].items()}
        for item in a.get("rights", []):
            if item["shares"]:
                base[item["code"]] -= item["shares"]
        books[model] = {"available": base}
    return {"accounts": accounts, "books": books, "pending": [], "quotes": {}}


def process(s, quotes, stamp):
    today = str(stamp.date())
    prices = snapshot_prices(quotes)
    events = []
    for order in s["pending"]:
        model, code = order["model"], order["symbol"]
        book = s["books"][model]
        q = quotes.get(code)
        if order["eligible"] != stamp.isoformat(timespec="minutes"):
            result = {"error": "错过下一分钟，委托失效"}
        elif not q:
            result = {"error": "本股缺少有效新报价"}
        elif datetime.fromisoformat(q["time"]) <= datetime.fromisoformat(
            order["decided"]
        ):
            result = {"error": "未收到决策后的新报价"}
        elif (
            code not in s["quotes"]
            or s.get("source", live_feed.SOURCE) != live_feed.SOURCE
        ):
            result = {"error": "成交量来源变更或缺少上次报价"}
        else:
            result = execution.match(
                s["accounts"][model],
                book["available"],
                prices,
                order,
                q["volume"] - s["quotes"][code]["volume"],
            )
        requested = order["quantity"]
        filled = result.get("quantity", 0)
        result.update(
            requested=requested,
            filled_qty=filled,
            cancelled=requested - filled
            if not result.get("error")
            else result.get("cancelled", 0),
        )
        events.append(
            order | result | {"day": today, "filled_at": stamp.strftime("%H:%M:%S")}
        )
    s["pending"] = []
    mark(s["accounts"], quotes)
    s.update(
        quotes=quotes,
        stamp=stamp.isoformat(),
        source=live_feed.SOURCE,
        volume_unit="shares",
    )
    return events


def minute_factors(quotes, stamp, stale=None):
    try:
        return (
            technical.factors(quotes, stamp, stale=stale)
            if fast.continuous(stamp)
            else {}
        )
    except sqlite3.Error:
        log.exception("K-line cache unavailable")
        return {}


def capture(
    stamp,
    quotes,
    expected=None,
    *,
    members=None,
    industry=None,
    prior_day=None,
    realtime=False,
    features=None,
    stale=None,
):
    if not session(stamp):
        raise ValueError("非交易时段")
    quotes = check_quotes(stamp, quotes, expected or len(quotes))
    slot = stamp.isoformat(timespec="minutes")
    if features is None:
        stale = set()
        features = minute_factors(quotes, stamp, stale)
    with ledger.database("live", True) as db:
        last = ledger.latest(db)
        if not last or last["day"] >= str(stamp.date()):
            raise ValueError("等待前一交易日基准")
        row = db.execute(
            "SELECT slot,snapshot FROM ticks ORDER BY slot DESC LIMIT 1"
        ).fetchone()
        if row and row["slot"] >= slot:
            return False
        s = live_feed.normalize_snapshot(json.loads(row["snapshot"])) if row else None
        if s:
            fast.overlay(db, s)
            latest_fast = s.get("fast", {}).get("seen") or ""
            if latest_fast >= stamp.isoformat():
                # A fast fill may commit during factor computation. Freeze a
                # later cutoff under this write lock, never backdate that fill.
                cutoff = ledger.now()
                if (
                    not realtime
                    or cutoff.isoformat(timespec="minutes") != slot
                    or cutoff.isoformat() <= latest_fast
                ):
                    raise ValueError("分钟快照早于最新已提交的快速行情")
                stamp = cutoff
                quotes = check_quotes(stamp, quotes, expected or len(quotes))
        yesterday = None
        if s and row["slot"][:10] == prior_day:
            yesterday = s.get("pulse")
            if (
                not yesterday
                and members
                and row["slot"][11:16] == "15:00"
                and set(s["quotes"]) == set(members)
            ):
                yesterday = sentiment.observe(s, members, {})
        if not row or row["slot"][:10] != slot[:10]:
            use_tick = s and row["slot"][:10] > last["day"]
            accounts = s["accounts"] if use_tick else json.loads(last["accounts"])
            record = row["slot"][:10] if use_tick else last["day"]
            previous = s["quotes"] if use_tick else json.loads(last["market"])["quotes"]
            reports = actions.apply(
                accounts, record, stamp.isoformat(), quotes, previous
            )
            s = begin_day(accounts)
            s["actions"] = reports
        if realtime:
            s.setdefault("fast", fast.initial())
            # Don't mark held positions backwards if a new minute batch contains
            # an older provider timestamp than the last accepted fast observation.
            for c in held_codes(s["accounts"]):
                if (
                    c in quotes
                    and c in s["quotes"]
                    and s["quotes"][c]["time"] > quotes[c]["time"]
                ):
                    quotes[c] = s["quotes"][c]
        if not held_codes(s["accounts"]).issubset(quotes):
            raise ValueError("持仓缺少有效报价")
        if row and row["slot"][:10] == slot[:10]:
            s["pending"] = ai.pending(db, row["slot"])
        risk = s.get(
            "risk", {m: {"start": a["equity"]} for m, a in s["accounts"].items()}
        )
        # Suppress new instructions for abnormal cumulative volume. A corrected
        # next bar must establish a clean baseline before matching resumes.
        s["paused"] = [
            c
            for c, q in quotes.items()
            if c in s["quotes"] and q["volume"] < s["quotes"][c]["volume"]
        ]
        events = process(s, quotes, stamp)
        s["factors"] = features
        s["stale_factors"] = sorted(stale.intersection(quotes)) if stale else []
        if members:
            s["pulse"] = sentiment.observe(
                s, members, industry or {}, s.get("pulse"), yesterday
            )
            sentiment.compare(db, s, prior_day)
        groups = s.get("pulse", {}).get("groups", {})
        s["risk"] = {
            m: portfolio.risk(a, quotes, groups, risk[m], stamp.strftime("%H:%M"))
            for m, a in s["accounts"].items()
        }
        db.execute(
            "INSERT INTO ticks VALUES (?,?,?)",
            (slot, ledger.encode(s), ledger.encode(events)),
        )
    return s


def close_day(daily):
    with ledger.database("live", True) as db:
        last = ledger.latest(db)
        day = daily["day"]
        daily = daily | {"settled_at": ledger.now().isoformat()}
        if last is None:
            ledger.post(db, daily)
            return
        if last["day"] >= day:
            return
        snapshot = last_snapshot(db, day)
        accounts = snapshot["accounts"] if snapshot else json.loads(last["accounts"])
        if snapshot:
            daily["actions"] = snapshot.get("actions", {})
        else:
            daily["actions"] = actions.apply(
                accounts,
                last["day"],
                day + "T15:00:59+08:00",
                daily["quotes"],
                json.loads(last["market"])["quotes"],
            )
        mark(accounts, daily["quotes"])
        settled = json.loads(last["accounts"])
        daily["risk"] = {
            m: portfolio.risk(
                a,
                daily["quotes"],
                snapshot.get("pulse", {}).get("groups", {}) if snapshot else {},
                (snapshot.get("risk", {}).get(m, {}) if snapshot else {})
                | {"start": settled[m]["equity"]},
            )
            for m, a in accounts.items()
        }
        db.execute(
            "INSERT INTO days VALUES (?,?,?)",
            (day, ledger.encode(daily), ledger.encode(accounts)),
        )


def state(db, worker):
    data = ledger.state(db, False)
    now = ledger.now()
    snapshot = last_snapshot(db)
    days = data["days"]
    pool = worker.pool
    names = pool.get("names", {})
    data["stocks"] = {k: v[0] for k, v in STOCKS.items()} | names
    for d in days:
        for c, q in d["quotes"].items():
            if q.get("name"):
                data["stocks"].setdefault(c, q["name"])
    # A decision and its fill are immutable events in successive snapshots.
    start = experiment.checkpoint() if worker.layered else None
    budget, watch, submitted = ai.report(
        db, str(now.date()), since=start["created"] if start else None
    )
    orders = {(e["decided"], e["model"], e["symbol"]): e for e in submitted}
    control = snapshot.get("fast", {}) if snapshot else {}
    for e in control.get("pending", {}).values():
        orders[e["decided"], e["model"], e["symbol"]] = e
    for e in ledger.events(db):
        orders[e["decided"], e["model"], e["symbol"]] = e
    data["history"] = sorted(orders.values(), key=lambda e: e["decided"], reverse=True)
    for order in data["history"]:
        if not order["day"] and order.get("expires"):
            if order["expires"] <= now.isoformat():
                order.update(
                    day=order["decided"][:10],
                    error="快照委托已过期",
                    cancelled=order["quantity"],
                    filled_qty=0,
                )
        elif not order["day"] and order["eligible"] < now.isoformat(timespec="minutes"):
            order.update(day=order["decided"][:10], error="错过下一分钟，委托失效")
    active = snapshot and snapshot["stamp"][:10] > days[-1]["day"]
    if active:
        days.append(
            {
                "day": snapshot["stamp"][:10],
                "quotes": snapshot["quotes"],
                "level": days[-1]["level"],
                "accounts": snapshot["accounts"],
                "actions": snapshot.get("actions", {}),
                "risk": snapshot.get("risk"),
                "benchmark_day": days[-1]["day"],
            }
        )
    # Only a display overlay. Never write freshly calculated fields to old ticks.
    for previous, current_day in itertools.pairwise(days):
        if current_day.get("risk"):
            continue
        key = current_day["day"]
        if key not in worker.legacy_risk:
            groups = (
                worker.industry.get("groups", {})
                if worker.industry.get("effective", "") <= key
                else {}
            )
            trends = {
                m: {"start": a["equity"]} for m, a in previous["accounts"].items()
            }
            count = 0
            for slot, accounts in db.execute(
                "SELECT slot,json_extract(snapshot,'$.accounts') FROM ticks WHERE slot LIKE ? ORDER BY slot",
                (key + "T%",),
            ):
                count += 1
                for m, a in json.loads(accounts).items():
                    trends[m] = portfolio.drawdown(a["equity"], trends[m], slot[11:16])
            reports = {
                m: portfolio.risk(a, current_day["quotes"], groups, trends[m])
                for m, a in current_day["accounts"].items()
            }
            worker.legacy_risk[key] = (reports, count)
        current_day["risk"], current_day["risk_samples"] = worker.legacy_risk[key]
    monitored = {}
    current = {m: {} for m in MODELS}
    if days:
        current = {m: a["positions"] for m, a in days[-1]["accounts"].items()}
        if active:
            monitored = snapshot["quotes"]
        elif pool.get("asof") == days[-1]["day"]:
            monitored = pool["closed"]
        for c, q in monitored.items():
            data["stocks"].setdefault(c, q["name"])
    # Avoid returning every stock of every past day on each dashboard refresh.
    for d in days:
        held = held_codes(d["accounts"])
        d["quotes"] = {c: q for c, q in d["quotes"].items() if c in held}
    data["live"] = {
        "paused": snapshot.get("paused", []) if active else [],
        "fast": {
            "interval": fast.INTERVAL,
            "last": control.get("seen"),
            "valid": control.get("valid"),
            "count": control.get("count", 0),
            "pending": [
                e["symbol"]
                for e in data["history"]
                if not e["day"] and e.get("expires")
            ],
            "missing": control.get("missing", []),
            "error": worker.fast_error,
            "slow": worker.thinking,
            "slow_error": worker.slow_error,
            "event": worker.monitor.state(),
            "wakes": control.get("wakes", {})
            if active
            and snapshot["stamp"][:10] == str(now.date())
            and now.strftime("%H:%M") < "14:57"
            else {},
            "decision_seconds": ai.ACTIVE_SECONDS,
            "rules": control.get("rules", {})
            if active
            and snapshot["stamp"][:10] == str(now.date())
            and now.strftime("%H:%M") < "14:57"
            else {},
            "notices": control.get("notices", []),
            "continuous": fast.continuous(now)
            and worker.calendar.get(str(now.date()), False),
        },
        "pool_date": pool.get("updated"),
        "factors": snapshot.get("factors", {}) if active else {},
        "codes": list(names),
        "quotes": monitored,
        "watch": {
            m: list(dict.fromkeys([*current[m], *watch[m]]))[:30] for m in MODELS
        },
        "ai": budget,
        "reviews": review.history(db),
        "pool_error": worker.pool_error,
        "source": live_feed.SOURCE,
        "session": session(now) and worker.calendar.get(str(now.date()), False),
        "last": snapshot["stamp"] if snapshot else None,
        "next": next_poll(now, worker.calendar),
        "attempt": worker.attempt,
        "wide_stamp": getattr(worker, "wide_stamp", None),
        "error": worker.error,
        "settlement_error": worker.settlement_error,
        "closed": days[-2 if active else -1]["day"] if days else None,
        "today": str(now.date()),
        "count": db.execute(
            "SELECT count(*) FROM ticks WHERE slot LIKE ?", (str(now.date()) + "%",)
        ).fetchone()[0],
    }
    return data


def initialize_layered():
    """Use the original 6D stores. Never restart an experiment from its control."""
    folder = ledger.DATA / "6d"
    with ledger.branch(True):
        if folder.exists() or (ledger.DATA / "live.db").exists():
            if not all(ledger.path(k).is_file() for k in ("live", "strategy")):
                raise ValueError("缺少 6D 账本，请检查 data/6d，未启用 6C")
        else:
            folder.mkdir(parents=True)
        ledger.initialize("live")
        strategy.initialize()


class Worker:
    def __init__(self, feed_lock, *, layered=False):
        self.layered = layered
        self.trial = None
        self.freeze = Lock()
        candles.initialize()
        self.focus = set()
        self.wide_stamp = None
        self.legacy_risk = {}
        self.feed_lock = feed_lock
        self.pool = live_feed.load_pool()
        self.industry = industries.load()
        self.pool_error = None
        self.calendar = {}
        self.error = None
        self.settlement_error = None
        self.attempt = None
        self.stop = Event()
        self.inbox = Queue(maxsize=1)
        self.fast_error = None
        self.slow_error = None
        self.thinking = None
        self.monitor = signals.Monitor()
        self.thread = Thread(target=self.run, daemon=True, name="paper-minute")

    def arms(self):
        if not self.trial:
            return (self,)
        self.trial.calendar = self.calendar
        self.trial.pool = self.pool
        self.trial.industry = self.industry
        self.trial.wide_stamp = self.wide_stamp
        return self, self.trial

    @property
    def all_focus(self):
        return self.focus | self.trial.focus if self.trial else self.focus

    def enable_trial(self):
        initialize_layered()
        self.trial = Worker(self.feed_lock, layered=True)
        self.trial.stop = self.stop

    def run_branch(self, target):
        with ledger.branch(self.layered):
            target()

    def start_decisions(self):
        with ledger.branch(self.layered), ledger.database("live") as db:
            snapshot = last_snapshot(db)
            plan = ai.watch_plan(db, ledger.now())
            self.monitor.restore(db, ledger.now())
        self.focus = (
            (held_codes(snapshot["accounts"]) if snapshot else set())
            | set(plan["watch"])
            | {order["symbol"] for order in plan["orders"]}
        )
        for name, target in (
            ("decision", self.decisions),
            ("events", self.event_decisions),
            ("event-health", self.event_health),
        ):
            Thread(
                target=self.run_branch,
                args=(target,),
                daemon=True,
                name=f"paper-{name}-{'6d' if self.layered else '6c'}",
            ).start()

    def start(self):
        for w in self.arms():
            w.start_decisions()
        Thread(target=self.fast_loop, daemon=True, name="paper-fast").start()
        self.thread.start()
        Thread(
            target=wide.collect, args=(self,), daemon=True, name="paper-market"
        ).start()
        Thread(
            target=lambda: asyncio.run(candles.collect(self)),
            daemon=True,
            name="paper-candles",
        ).start()
        Thread(
            target=research_feed.collect,
            args=(self,),
            daemon=True,
            name="paper-research",
        ).start()
        Thread(target=self.maintain, daemon=True, name="paper-close").start()

    def run(self):
        while not self.stop.is_set():
            self.poll(ledger.now())
            self.stop.wait(1)

    def maintain(self):
        last_maintenance = None
        while not self.stop.is_set():
            now = ledger.now()
            period = now.strftime("%Y%m%d%H") + str(now.minute // 10)
            if period != last_maintenance:
                last_maintenance = period
                try:
                    self.maintenance(now)
                    self.settlement_error = None
                except Exception:
                    log.exception("Daily live data unavailable")
                    self.settlement_error = "日历或收盘数据暂不可用，10 分钟后重试"
                for w in self.arms():
                    try:
                        with ledger.branch(w.layered):
                            strategy.maintain(ledger.now())
                    except Exception:
                        log.exception("Strategy validation unavailable")
                asof = self.pool.get("asof")
                if (
                    asof
                    and not session(now)
                    and self.industry.get("day", "") < asof
                    and getattr(self, "industry_attempt", None) != asof
                ):
                    self.industry_attempt = asof
                    try:
                        with self.feed_lock:
                            self.industry = industries.refresh(asof)
                    except Exception:
                        log.exception(
                            "Industry update unavailable, retaining dated cache"
                        )
                if self.calendar.get(str(now.date())) and (
                    "16:00" <= now.strftime("%H:%M") or now.strftime("%H:%M") < "09:20"
                ):
                    try:
                        self.refresh_actions(now)
                    except Exception:
                        log.exception("Corporate actions unavailable")
            self.stop.wait(5)

    def refresh_actions(self, now):
        with ledger.branch(self.layered), ledger.database("live") as db:
            recent = last_snapshot(db)
            last = ledger.latest(db)
        if not last:
            return
        if recent and recent["stamp"][:10] > last["day"]:
            record, accounts = recent["stamp"][:10], recent["accounts"]
        else:
            record, accounts = last["day"], json.loads(last["accounts"])
        codes = held_codes(accounts)
        if self.trial:
            with ledger.branch(True), ledger.database("live") as db:
                other = last_snapshot(db, record) or {
                    "accounts": json.loads(ledger.latest(db)["accounts"])
                }
                codes.update(held_codes(other["accounts"]))
        if not codes or getattr(self, "actions_attempt", None) == (
            record,
            str(now.date()),
        ):
            return
        self.actions_attempt = record, str(now.date())
        with self.feed_lock:
            actions.refresh(codes, record)

    def maintenance(self, now):
        if str(now.date()) not in self.calendar:
            with self.feed_lock:
                self.calendar = live_feed.calendar(now.date())
        cutoff = now.date() - timedelta(days=int(now.time() < time(18)))
        eligible = sorted(
            day
            for day, opened in self.calendar.items()
            if opened and day <= str(cutoff)
        )
        if not eligible:
            return
        held = set()
        previous = []
        for w in self.arms():
            with ledger.branch(w.layered), ledger.database("live") as db:
                last = ledger.latest(db)
                recent = last_snapshot(db)
                accounts = (
                    recent["accounts"]
                    if recent
                    else json.loads(last["accounts"])
                    if last
                    else {}
                )
                held.update(held_codes(accounts))
                if last:
                    previous.append(last)
        last = min(previous, key=lambda r: r["day"]) if previous else None
        if (
            self.pool.get("asof") != eligible[-1]
            or self.pool.get("updated", "") < eligible[-1]
        ):
            try:
                self.pool = live_feed.refresh_pool(eligible[-1], held)
                self.pool_error = None
            except Exception:
                log.exception("CSI 300 refresh failed")
                self.pool_error = (
                    "名单更新失败，沿用缓存" if self.pool else "等待沪深 300 名单"
                )
        if last and last["day"] >= eligible[-1]:
            self.reviews(now, cutoff)
            return
        target = next(d for d in eligible if d > last["day"]) if last else eligible[-1]
        if last:
            held = set()
            for w in self.arms():
                with ledger.branch(w.layered), ledger.database("live") as db:
                    snap = last_snapshot(db, target)
                    held.update(
                        held_codes(
                            snap["accounts"]
                            if snap
                            else json.loads(ledger.latest(db)["accounts"])
                        )
                    )
        prev = date.fromisoformat(last["day"]) if last else None
        cached = feeds.folder() / (eligible[-1] + ".json")
        if not last and cached.exists():
            daily = json.loads(cached.read_text(encoding="utf8"))
            daily.pop("bars")
        else:
            with self.feed_lock:
                daily = market.public_market(prev, date.fromisoformat(target), held)
                for c, q in daily["quotes"].items():
                    q["name"] = self.pool.get("names", {}).get(c, c)
        if daily["day"] != target or daily["day"] > str(cutoff):
            raise ValueError("未收盘")
        for w in self.arms():
            with ledger.branch(w.layered):
                close_day(daily)
        self.reviews(now, cutoff)

    def reviews(self, now, cutoff):
        if now.weekday() < 5:
            for w in self.arms():
                with ledger.branch(w.layered):
                    review.pending(cutoff)

    def poll(self, now):
        if (
            not self.calendar.get(str(now.date()))
            or not session(now)
            or now < poll_time(now)
        ):
            return
        if self.attempt and self.attempt[:16] == now.isoformat()[:16]:
            return
        arms = self.arms()
        requests = {}
        try:
            for w in arms:
                w.attempt = now.isoformat()
                try:
                    with ledger.branch(w.layered), ledger.database("live") as db:
                        previous = last_snapshot(db)
                except sqlite3.Error:
                    w.error = "本组账本暂不可用"
                    log.exception("Minute read failed, 6D=%s", w.layered)
                    continue
                watch = set(self.pool.get("names", {}))
                if not watch:
                    raise ValueError("等待成分股")
                if previous:
                    watch.update(held_codes(previous["accounts"]))
                requests[w] = (previous, watch)
            if not requests:
                return
            codes = set().union(*(watch for _, watch in requests.values()))
            quotes = live_feed.fetch(sorted(codes))
            stamp = ledger.now()
            if stamp.replace(second=0, microsecond=0) != now.replace(
                second=0, microsecond=0
            ):
                raise ValueError("行情请求跨分钟")
            prior_day = max(
                (
                    d
                    for d, opened in self.calendar.items()
                    if opened and d < str(stamp.date())
                ),
                default=None,
            )
            stale = set()
            factors = minute_factors(quotes, stamp, stale)
        except Exception:
            for w in arms:
                w.error = "本分钟行情缺失、过期或异常，跳过本轮模型决策"
            log.exception("Skipped live minute %s", self.attempt)
            return
        ready = []
        # Freeze both account views against the same quote batch before dispatch.
        with self.freeze:
            if self.trial:
                stamp = ledger.now()
                if stamp.isoformat()[:16] != now.isoformat()[:16]:
                    for w in arms:
                        w.error = "两组冻结快照时已跨分钟，跳过本轮"
                    return
            for w, (previous, watch) in requests.items():
                try:
                    with ledger.branch(w.layered):
                        snapshot = capture(
                            stamp,
                            {c: q for c, q in quotes.items() if c in watch},
                            len(watch),
                            members=self.pool["names"],
                            industry=self.industry,
                            prior_day=prior_day,
                            realtime=True,
                            features={c: f for c, f in factors.items() if c in watch},
                            stale=stale,
                        )
                    w.error = None
                    if snapshot:
                        ready.append((w, snapshot, previous))
                except Exception:
                    w.error = "本分钟行情缺失、过期或异常，跳过本轮模型决策"
                    log.exception("Minute freeze failed, 6D=%s", w.layered)
        for w, snapshot, previous in ready:
            with ledger.branch(w.layered):
                w.dispatch(snapshot, previous)

    def dispatch(self, snapshot, previous):
        stamp = datetime.fromisoformat(snapshot["stamp"])
        if ai.due(stamp):
            # A busy model never blocks the market thread or builds a backlog.
            try:
                self.inbox.put_nowait(snapshot)
            except Full:
                try:
                    self.inbox.get_nowait()
                except Empty:
                    pass
                self.inbox.put_nowait(snapshot)

        if fast.continuous(stamp):
            try:
                self.monitor.minute(snapshot, previous, self.focus)
            except Exception:
                log.exception("Minute event detection failed")
                self.monitor.error = "分钟事件检测失败"

    def event_health(self):
        while not self.stop.wait(1):
            try:
                self.monitor.check_connection(ledger.now().isoformat())
                self.monitor.flush()
            except (sqlite3.Error, RuntimeError):
                log.exception("Event monitor unavailable")
                self.monitor.error = "事件监测异常，暂存日志待重试"
        self.monitor.flush()

    def event_decisions(self):
        while not self.stop.is_set():
            event = self.monitor.take(ledger.now())
            if not event:
                continue
            reason = "事件分析异常"
            try:
                reason = self.run_event(event)
                self.monitor.error = None
            except Exception:
                log.exception("Event decision failed")
                self.monitor.error = "事件分析失败，继续监控"
            finally:
                self.monitor.finish(reason)

    def run_event(self, event):
        now = ledger.now()
        if (
            not self.calendar.get(str(now.date()))
            or not fast.continuous(now)
            or self.stop.is_set()
        ):
            return "不在连续交易时段"
        with ledger.database("live") as db:
            s = last_snapshot(db, str(now.date()))
            if (
                not s
                or not s.get("fast")
                or ledger.latest(db)["day"] >= str(now.date())
            ):
                return "缺少当日快照或已结算"
            stamp = ledger.now()
        at = stamp.isoformat()
        if not 0 <= signals.elapsed(at, s["stamp"]) <= 75:
            return "快照过期，未请求"
        if not signals.applies(event, s, s["quotes"], at):
            return "条件已解除或缺少新行情，未请求"
        codes = [
            c
            for c in event["symbols"]
            if c in s["quotes"]
            and not s["quotes"][c]["st"]
            and not s["quotes"][c]["halted"]
            and c not in s.get("paused", [])
            and 0 <= signals.elapsed(at, s["quotes"][c]["time"]) <= 55
        ]
        if not codes:
            return "没有有效报价，未请求"
        if event.get("recheck"):
            self.monitor.note(event, "复核通过", "使用新快照重新决策", at)
        s.update(event=event | {"symbols": codes}, market_stamp=s["stamp"], stamp=at)
        token = signals.connection.set(self.monitor)
        try:
            ref = asyncio.run(ai.decide(s, stamp, monitor=self.monitor))
        finally:
            signals.connection.reset(token)
        if not ref:
            return "未发起模型请求"
        with ledger.database("live") as db:
            return db.execute(
                "SELECT status FROM ai_answers WHERE ref=?", (ref,)
            ).fetchone()[0]

    def decisions(self):
        while not self.stop.is_set():
            try:
                snapshot = self.inbox.get(timeout=0.5)
            except Empty:
                continue
            stamp = datetime.fromisoformat(snapshot["stamp"])
            current = ledger.now()
            if (
                self.stop.is_set()
                or current.isoformat()[:16] != snapshot["stamp"][:16]
                or current.second >= 32
            ):
                continue
            self.thinking = snapshot["stamp"]
            try:
                try:
                    observation = wide.latest(stamp)
                    if observation:
                        snapshot = snapshot | {"wide": observation}
                except (sqlite3.Error, ValueError):
                    log.warning("Full-market snapshot unavailable")
                asyncio.run(ai.decide(snapshot, stamp))
                with ledger.database("live") as db:
                    plan = ai.watch_plan(db, ledger.now())
                self.focus = (
                    held_codes(snapshot["accounts"])
                    | set(plan["watch"])
                    | {o["symbol"] for o in plan["orders"]}
                )
                self.slow_error = None
            except Exception:
                self.slow_error = "模型决策异常，未生成新委托"
                log.exception("Decision failed")
            finally:
                self.thinking = None

    def fast_loop(self):
        with httpx.Client(
            timeout=3, limits=httpx.Limits(keepalive_expiry=25)
        ) as client:
            while not self.stop.is_set():
                start = monotonic()
                try:
                    self.fast_poll(ledger.now(), client)
                except Exception:
                    self.fast_error = "快速行情或账本异常，本轮暂停"
                    log.exception("Fast paper cycle failed")
                self.stop.wait(max(0.25, fast.INTERVAL - (monotonic() - start)))

    def fast_poll(self, now, client=None):
        if not self.calendar.get(str(now.date())) or not session(now):
            return False
        requests = {}
        for w in self.arms():
            try:
                with ledger.branch(w.layered), ledger.database("live") as db:
                    s = last_snapshot(db, str(now.date()))
                    if not s or "fast" not in s:
                        continue
                    ctrl = s["fast"]
                    if (
                        not fast.continuous(now)
                        and not ctrl["pending"]
                        and (now.hour < 12 or not (ctrl["rules"] or ctrl.get("wakes")))
                    ):
                        continue
                    codes = fast.watch(db, s, now.isoformat())
                    if codes:
                        requests[w] = codes
                    else:
                        w.fast_error = None
            except sqlite3.Error:
                w.fast_error = "本组快速账本暂不可用"
                log.exception("Fast read failed, 6D=%s", w.layered)
        if not requests:
            return False
        quotes = {}
        if fast.continuous(now):
            try:
                codes = sorted(set().union(*requests.values()))
                quotes = live_feed.fetch(codes, client=client)
                for w in requests:
                    w.fast_error = None
            except (httpx.HTTPError, ValueError, OSError):
                for w in requests:
                    w.fast_error = "快速行情暂不可用，等待下一轮"
        saved = False
        with self.freeze:
            at = ledger.now()
            if at.date() != now.date() or self.stop.is_set():
                return False
            for w, codes in requests.items():
                with ledger.branch(w.layered):
                    try:
                        result = w.commit_fast(
                            now, at, {c: quotes[c] for c in codes if c in quotes}
                        )
                        saved = result or saved
                    except Exception:
                        w.fast_error = "快速行情或账本异常，本轮暂停"
                        log.exception("Fast commit failed, 6D=%s", w.layered)
        return saved

    def commit_fast(self, now, at, quotes):
        with ledger.database("live", True) as db:
            # Re-read inside the transaction. The minute thread may have
            # committed new accounts, risk or corporate actions during HTTP.
            s = last_snapshot(db, str(at.date()))
            if not s or "fast" not in s or ledger.latest(db)["day"] >= str(at.date()):
                return False
            saved = fast.advance(
                db,
                s,
                quotes,
                at,
                fetched_at=now.isoformat(),
                active=self.monitor.active,
            )
        if saved and fast.continuous(at) and s["fast"].get("valid") == at.isoformat():
            self.monitor.prices_changed(
                s,
                {
                    c: q
                    for c, q in quotes.items()
                    if signals.session(q["time"]) == signals.session(at.isoformat())
                    and q["volume"] >= s["quotes"].get(c, q)["volume"]
                    and 0 <= signals.elapsed(at.isoformat(), q["time"]) <= fast.MAX_AGE
                    and q["time"] >= s["quotes"].get(c, q)["time"]
                },
                at.isoformat(),
            )
        return saved
