"""Local wake-up conditions. A signal can request analysis but never authorizes an order."""

import asyncio
import json
import socket
from collections import defaultdict, deque
from contextvars import ContextVar
from datetime import datetime, timedelta
from statistics import mean
from threading import Condition
from uuid import uuid4

from . import candles, ledger

SECTOR_COOLDOWN = 120
MODEL = "DeepSeek"
connection = ContextVar("event_connection", default=None)


def elapsed(later, earlier):
    return (
        datetime.fromisoformat(later) - datetime.fromisoformat(earlier)
    ).total_seconds()


def session(t):
    hm = t[11:16]
    if "09:30" <= hm < "11:30":
        return t[:10] + "am"
    if "13:00" <= hm < "14:57":
        return t[:10] + "pm"
    return None


def factor(s, c):
    series = s.get("factors", {}).get(c)
    return (
        series[3] / 100 if series and series[0] <= 1 and series[3] is not None else None
    )


def sector(s, group):
    members = s.get("pulse", {}).get("groups", {})
    prices = [
        100 * (q["close"] / q["prev"] - 1)
        for c, q in s["quotes"].items()
        if members.get(c) == group and not q["halted"] and not q["st"]
    ]
    return round(mean(prices), 3) if len(prices) >= 3 else None


def applies(event, s, quotes, at, *, submitted=False):
    """Recheck the recorded threshold against the current price or latest minute state."""
    if event["at"] > at or not session(at) or session(event["at"]) != session(at):
        return False
    c = event.get("symbol")
    test, value = event["test"], event["value"]
    if c:
        q = quotes.get(c)
        if not q or q["st"] or q["halted"] or c in s.get("paused", ()):
            return False
        if not 0 <= elapsed(at, q["time"]) <= 55:
            return False
    if not submitted and event.get("watch"):
        active = s["fast"].get("wakes", {}).get(c, [])
        rule = event["watch"]
        if not any(
            w["type"] == rule["type"] and w["value"] == rule["value"] for w in active
        ):
            return False
    if test == "price_below":
        return q["close"] <= value
    if test == "price_above":
        return q["close"] >= value
    if test == "announcement":
        return elapsed(at, event["at"]) <= 1800
    pulse = s.get("pulse", {})
    if not pulse or not 0 <= elapsed(at, pulse["stamp"]) <= 75:
        return False
    if test == "volume_ratio_above":
        ratio = factor(s, c)
        return ratio is not None and ratio >= value
    breadth = pulse["breadth"]
    if test == "phase":
        return breadth.get("phase") == value
    if test == "market_below":
        return breadth.get("median_pct") is not None and breadth["median_pct"] <= value
    if test == "sector_above":
        current = sector(s, event["industry"])
        return current is not None and current >= value
    return False


def signal(at, kind, priority, codes, test, value, symbol=None, **extra):
    return {
        "at": at,
        "kind": kind,
        "priority": priority,
        "symbols": sorted(codes),
        "symbol": symbol,
        "test": test,
        "value": value,
        **extra,
    }


def key(event):
    if event["test"] == "announcement":
        return (
            "公告提醒",
            event["symbol"],
            event.get("item") or event.get("url") or event["value"],
        )
    return (
        event["kind"],
        event.get("symbol") or event.get("industry", ""),
        event["test"],
    )


def level(value, first, step):
    """Integer units avoid rounding across a trigger boundary. Skip intermediate levels."""
    if value < first:
        return None
    return first + (value - first) // step * step


class Monitor:
    """The minute and fast producers own different signals. One worker consumes them."""

    def __init__(self):
        self.condition = Condition()
        self.pending = {}
        self.active = None
        self.active_updated = False
        self.error = None
        self.last = {}
        self.industries = {}
        self.prices = defaultdict(deque)
        self.entries = deque()
        self.recent = deque(maxlen=24)
        self.warning = None
        self.started = None
        self.transport = None
        self.lost = False

    def note(self, e, stage, reason="", stamp=None):
        with self.condition:
            at = stamp or ledger.now().isoformat()
            self.entries.append((e["task_id"], at, stage, reason, ledger.encode(e)))
            self.recent.appendleft(
                {
                    "at": at,
                    "kind": e["kind"],
                    "symbol": e.get("symbol"),
                    "stage": stage,
                    "reason": reason,
                    "task": e["task_id"],
                }
            )

    def flush(self):
        # Never wait for SQLite while holding the queue lock.
        with self.condition:
            rows = list(self.entries)
        if rows:
            with ledger.database("live", True) as db:
                db.executemany("INSERT INTO signal_log VALUES(NULL,?,?,?,?,?)", rows)
            with self.condition:
                for _ in rows:
                    self.entries.popleft()

    async def trace(self, name, info):
        if name == "connection.connect_tcp.complete":
            sock = info["return_value"].get_extra_info("socket")
            if sock is not None:
                with self.condition:
                    self.transport = (
                        sock,
                        asyncio.get_running_loop(),
                        asyncio.current_task(),
                    )

    def check_connection(self, stamp):
        with self.condition:
            if not self.active or self.lost:
                return
            if self.transport:
                sock, loop, task = self.transport
                try:
                    error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                except OSError:
                    error = 0  # Closed or unsupported handle is not proof of a failed request.
                if error and not task.done() and not loop.is_closed():
                    self.disconnected("TCP 错误 " + str(error))
                    loop.call_soon_threadsafe(task.cancel)
                    return
            if not self.warning and elapsed(stamp, self.started) >= 90:
                self.warning = "事件分析已超过90秒，连接状态待核，继续等待"
                self.note(self.active, "告警", self.warning, stamp)

    def disconnected(self, reason):
        with self.condition:
            if self.active and not self.lost:
                self.lost = True
                self.warning = "事件连接中断，旧答复失效"
                self.note(self.active, "断开", reason)

    def restore(self, db, now):
        stamp = now.isoformat()
        for row in db.execute(
            "SELECT task,seen,stage,reason,payload FROM signal_log ORDER BY id DESC LIMIT 24"
        ):
            e = json.loads(row[4])
            self.recent.append(
                {
                    "task": row[0],
                    "at": row[1],
                    "stage": row[2],
                    "reason": row[3],
                    "kind": e["kind"],
                    "symbol": e.get("symbol"),
                }
            )
        # A restart may interrupt live work. Never auto-resubmit a paid call.
        for row in db.execute(
            """SELECT stage,payload FROM signal_log WHERE id IN
                (SELECT max(id) FROM signal_log WHERE seen>=? AND seen<=? GROUP BY task)""",
            (stamp[:10], stamp),
        ):
            if row[0] in ("排队", "开始", "告警", "复核通过", "断开"):
                self.note(json.loads(row[1]), "结束", "服务已重启，不重放", stamp)
        for row in db.execute(
            """SELECT payload,started FROM event_triggers WHERE started<=?
               AND (started>=? OR json_extract(payload,'$.test')='announcement')
               ORDER BY started""",
            (stamp, stamp[:10]),
        ):
            e = json.loads(row[0])
            if e["test"] == "sector_above":
                self.industries[e["industry"]] = row[1]
            else:
                self.last[key(e)] = e

    def previous(self, k, stamp):
        e = self.last.get(k)
        if e and (
            k[0] == "公告提醒"
            or session(e["at"]) == session(stamp)
            or (k[0] == "价格唤醒" and e["at"][:10] == stamp[:10])
        ):
            return e
        return None

    def release(self, k):
        with self.condition:
            last = self.last.pop(k, None)
            queued = self.pending.pop(k, None)
            if queued or last:
                e = queued or last
                if "task_id" in e:
                    self.note(e, "解除", "触发条件已解除")

    def offer(self, e):
        if not e["symbols"]:
            return
        k = key(e)
        with self.condition:
            if e["test"] == "sector_above":
                started = self.industries.get(e["industry"])
                if started and elapsed(e["at"], started) < SECTOR_COOLDOWN:
                    return
            else:
                prior = self.previous(k, e["at"])
                if prior and (
                    e["test"] == "announcement" or prior["value"] == e["value"]
                ):
                    return
            e["task_id"] = uuid4().hex
            self.note(e, "生成", stamp=e["at"])
            if k in self.pending:
                self.note(self.pending[k], "合并", "被新信号替换", e["at"])
            self.last[k] = e
            if (
                self.active
                and key(self.active) == k
                and session(self.active["at"]) == session(e["at"])
            ):
                # A running HTTP request is immutable. Coalesce changes for one fresh analysis.
                self.active_updated = True
                e = e | {"updated_while_running": True}
                self.note(self.active, "合并", "分析中有新变化，旧指令失效", e["at"])
            self.pending[k] = e
            self.note(e, "排队", stamp=e["at"])
            self.condition.notify()

    def superseded(self, event):
        with self.condition:
            # Recovery may clear the pending signal, but cannot revive the old answer.
            if "task_id" in event and (
                not self.active or self.active.get("task_id") != event["task_id"]
            ):
                return True
            return self.lost or (self.active_updated and key(self.active) == key(event))

    def take(self, now):
        with self.condition:
            if not self.pending:
                self.condition.wait(0.5)
                return None
            stamp = now.isoformat()
            if self.active:
                return None
            for k, e in list(self.pending.items()):
                if e["at"] > stamp:
                    continue
                if session(stamp) != session(e["at"]) or not session(stamp):
                    self.note(e, "过期", "跨交易时段", stamp)
                    del self.pending[k]
                elif (
                    elapsed(stamp, e["at"]) > 75
                    and not e.get("updated_while_running")
                    and not e.get("recheck")
                ):
                    self.note(e, "过期", "等待超过75秒", stamp)
                    self.pending[k] = e | {"recheck": True}
            ready = [e for e in self.pending.values() if e["at"] <= stamp]
            if not ready:
                return None
            chosen = min(ready, key=lambda e: (e["priority"], e["at"]))
            del self.pending[key(chosen)]
            if chosen["test"] == "sector_above":
                self.industries[chosen["industry"]] = stamp
            self.active = chosen
            self.started = stamp
            self.note(chosen, "开始", stamp=stamp)
            return chosen

    def finish(self, reason=""):
        with self.condition:
            if self.active:
                self.note(self.active, "结束", reason or self.warning or "分析结束")
            self.active = None
            self.active_updated = False
            self.started = self.transport = self.warning = None
            self.lost = False

    def state(self):
        with self.condition:
            return {
                "running": self.active,
                "queued": len(self.pending),
                "error": self.error,
                "warning": self.warning,
                "recent": list(self.recent),
                "sector_cooldown": SECTOR_COOLDOWN,
            }

    def drop(self, c, q, stamp):
        hist = self.prices[c]
        t, price = q["time"], q["close"]
        if hist and t <= hist[-1][0]:
            return
        while hist and elapsed(t, hist[0][0]) > 60:
            hist.popleft()
        hist.append((t, price))
        k = ("持仓急跌", c, "price_below")
        prior = self.previous(k, stamp)
        # After the initial 60-second drop, keep the original peak until recovery.
        peak = prior["peak"] if prior else max(p for _, p in hist)
        bp = level((peak - price) * 10000 // peak, 150, 100)
        if bp is None:
            if prior:
                self.release(k)
        elif not prior or bp > prior.get("drop_bp", 150):
            self.offer(
                signal(
                    stamp,
                    "持仓急跌",
                    0,
                    [c],
                    "price_below",
                    peak * (10000 - bp) // 10000,
                    c,
                    peak=peak,
                    drop_bp=bp,
                )
            )

    def prices_changed(self, s, quotes, stamp):
        if not session(stamp):
            return
        held = s["accounts"][MODEL]["positions"]
        wakes = s["fast"].get("wakes", {})
        for c, q in quotes.items():
            if c not in held:
                self.prices.pop(c, None)
                self.release(("持仓急跌", c, "price_below"))
            if q["st"] or q["halted"] or c in s.get("paused", []):
                continue
            if c in held:
                self.drop(c, q, stamp)
            rules = {w["type"]: w for w in wakes.get(c, [])}
            for test in ("price_above", "price_below"):
                k = ("价格唤醒", c, test)
                rule = rules.get(test)
                if not rule:
                    if k in self.last:
                        self.release(k)
                    continue
                if (
                    q["time"] <= rule["authorized"]
                    or not 0 <= elapsed(stamp, q["time"]) <= 10
                ):
                    continue
                e = signal(
                    stamp, "价格唤醒", 2, [c], test, rule["value"], c, watch=rule
                )
                if applies(e, s, quotes, stamp):
                    self.offer(e)
                else:
                    self.release(k)

    def market_drop(self, stamp, scope, current, previous):
        if current is None:
            return
        k = ("全池急跌", "", "market_below")
        prior = self.previous(k, stamp)
        baseline = prior.get("baseline", prior["value"] + 0.8) if prior else previous
        if baseline is None:
            return
        # Breadth is expressed in percentage points, with three decimal places.
        change = level(round((baseline - current) * 1000), 800, 500)
        if change is None:
            if prior:
                self.release(k)
        else:
            threshold = round(baseline - change / 1000, 3)
            if not prior or threshold < prior["value"]:
                self.offer(
                    signal(
                        stamp,
                        "全池急跌",
                        0,
                        scope,
                        "market_below",
                        threshold,
                        baseline=baseline,
                    )
                )

    def volume(self, s, c, rules):
        stamp = s["stamp"]
        k = ("异常放量", c, "volume_ratio_above")
        rule = next((w for w in rules if w["type"] == k[2]), None)
        base = rule["value"] if rule else 3
        prior = self.previous(k, stamp)
        if prior and (prior.get("watch") or {}).get("value", 3) != base:
            self.release(k)
            prior = None
        ratio = factor(s, c)
        if ratio is None:
            return
        if ratio < base:
            if prior:
                self.release(k)
            return
        threshold = round(base + int(round(ratio - base, 10)), 10)
        if not prior or threshold > prior["value"]:
            self.offer(
                signal(
                    stamp,
                    "异常放量",
                    1,
                    [c],
                    k[2],
                    threshold,
                    c,
                    watch=rule,
                    ratio=ratio,
                )
            )

    def breakout(self, bars, s, c):
        stamp = s["stamp"]
        now = datetime.fromisoformat(stamp)
        price = s["quotes"][c]["close"]
        rows = candles.read(bars, c, 1, now, 16, stamp[:10])
        rows = [b for b in rows if b.end < now.strftime("%Y-%m-%d %H:%M")][-15:]
        complete = (
            len(rows) == 15
            and rows[-1].end == (now - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
            and rows[0].end == (now - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M")
        )
        for test in ("price_above", "price_below"):
            k = ("区间突破", c, test)
            prior = self.previous(k, stamp)
            if prior:
                # A moving high/low alone is not a retracement.
                if not applies(prior, s, s["quotes"], stamp):
                    self.release(k)
                continue
            if not complete:
                continue
            if test == "price_above":
                threshold = (max(r.high for r in rows) * 1005 + 999) // 1000
                hit = price >= threshold
            else:
                threshold = min(r.low for r in rows) * 995 // 1000
                hit = price <= threshold
            if hit:
                self.offer(signal(stamp, "区间突破", 1, [c], test, threshold, c))

    def minute(self, s, prior, focus):
        stamp = s["stamp"]
        if not session(stamp) or datetime.fromisoformat(stamp).weekday() >= 5:
            return
        pulse = s.get("pulse", {})
        wakes = s["fast"].get("wakes", {})
        held = set(s["accounts"][MODEL]["positions"])
        codes = {
            c
            for c in (set(focus) | held | set(wakes))
            if c in s["quotes"]
            and not s["quotes"][c]["st"]
            and not s["quotes"][c]["halted"]
            and c not in s["paused"]
        }
        if not codes:
            return
        old = (
            prior.get("pulse", {})
            if prior
            and session(prior["stamp"]) == session(stamp)
            and 0 < elapsed(stamp, prior["stamp"]) <= 80
            else {}
        )
        if old and pulse:
            b, p = pulse["breadth"], old["breadth"]
            scope = held & codes or set(sorted(codes)[:8])
            if b.get("phase") and p.get("phase") and b["phase"] != p["phase"]:
                self.offer(
                    signal(
                        stamp,
                        "情绪切换",
                        1,
                        scope,
                        "phase",
                        b["phase"],
                        previous=p["phase"],
                    )
                )
            self.market_drop(stamp, scope, b.get("median_pct"), p.get("median_pct"))
            groups = pulse.get("groups", {})
            for g in sorted({groups[c] for c in codes if c in groups}):
                a, z = sector(prior, g), sector(s, g)
                if a is not None and z is not None and round(z - a, 3) >= 1:
                    self.offer(
                        signal(
                            stamp,
                            "行业拉升",
                            2,
                            [c for c in codes if groups.get(c) == g],
                            "sector_above",
                            round(a + 1, 3),
                            industry=g,
                        )
                    )

        with ledger.database("candles") as bars:
            for c in sorted(codes):
                self.volume(s, c, wakes.get(c, []))
                if c in held:
                    self.breakout(bars, s, c)
        if (ledger.DATA / "research.db").exists():
            now = datetime.fromisoformat(stamp)
            cutoff = now.isoformat(timespec="microseconds")
            start = (now - timedelta(minutes=2)).isoformat(timespec="microseconds")
            # Incorporate disclosures made while the market was closed.
            if stamp[11:16] == "09:30" and prior and prior["stamp"][:10] < stamp[:10]:
                start = prior["stamp"][:10] + "T14:57:00.000000+08:00"
            elif stamp[11:16] == "13:00":
                start = stamp[:10] + "T11:30:00.000000+08:00"
            with ledger.database("research") as db:
                for c in sorted(codes):
                    rows = db.execute(
                        """SELECT item,body,url FROM facts WHERE code=? AND kind='announcement' AND available>? AND available<=? AND seen<=?
                        AND json_extract(body,'$.category') IN ('减持','风险','处罚','业绩预告') ORDER BY available DESC,seen DESC,item""",
                        (c, start, cutoff, cutoff),
                    )
                    for row in rows:
                        self.offer(
                            signal(
                                stamp,
                                "公告提醒",
                                0,
                                [c],
                                "announcement",
                                json.loads(row["body"])["title"],
                                c,
                                item=row["item"],
                                url=row["url"],
                            )
                        )
