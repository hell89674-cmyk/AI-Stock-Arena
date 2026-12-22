import asyncio
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Lock, Thread
from unittest.mock import patch

from arena import (
    ai,
    candles,
    corrections,
    fast,
    ledger,
    live,
    live_feed,
    memory,
    portfolio,
    receipts,
    review,
    signals,
)
from arena.engine import INITIAL

DAY = "2026-12-16"
NEXT = "2026-12-17"
M = "DeepSeek"
C = "600036"


def at(clock, day=DAY):
    return datetime.fromisoformat(day + "T" + clock + "+08:00")


def quotes(t, volume=1000, price=1000):
    return {C: live_feed.quote(C, "示例", price / 100, 10, volume, t)}


def reply(orders=None, exits=None, wakes=None):
    plan = {
        "summary": "测试",
        "watch": [],
        "orders": orders or [],
        "exits": exits or [],
    }
    if wakes is not None:
        plan["wake_conditions"] = wakes
    return {
        "choices": [
            {"message": {"content": ledger.encode(plan)}, "finish_reason": "stop"}
        ]
    }


BUY = {
    "symbol": C,
    "quantity": 500,
    "side": "BUY",
    "intent": "建仓",
    "reason": "测试",
    "strategy": {
        "horizon": "三日",
        "take_profit": "冲高",
        "stop_loss": "破位",
        "intraday": "不做T",
    },
}
SELL = {
    "symbol": C,
    "quantity": 100,
    "side": "SELL",
    "intent": "止损",
    "reason": "主动卖出",
}
RULE = {"symbol": C, "quantity": 100, "stop": 980, "take": 1040, "reason": "底仓保护"}


class FastTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(tmp.name)))
        self.clock = self.enterContext(
            patch.object(ledger, "now", return_value=at("09:30:12"))
        )
        self.enterContext(patch.object(ai.credentials, "get", return_value=""))
        ledger.initialize("live")
        candles.initialize()
        self.worker = self.restart()
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": {}})

    def restart(self):
        w = live.Worker(Lock())
        w.calendar = {DAY: True, NEXT: True}
        w.pool = {"names": {C: "示例"}}
        return w

    def minute(self, t, volume=1000, price=1000):
        self.clock.return_value = t
        return live.capture(t, quotes(t, volume, price), members=[C], realtime=True)

    def send(self, s, answer, seconds=3, probe=False):
        t = datetime.fromisoformat(s["stamp"])
        self.clock.return_value = t + timedelta(seconds=seconds)
        with patch.object(ai, "complete", return_value=(answer, None)):
            ref = asyncio.run(ai.ask(M, "mock", s, t, probe=probe))
        with ledger.database("live") as db:
            return db.execute(
                "SELECT status,plan FROM ai_answers WHERE ref=?", (ref,)
            ).fetchone()

    def quick(self, t, volume=1000, price=1000, lag=0):
        self.clock.return_value = t
        feed = quotes(t - timedelta(seconds=lag), volume, price) if volume else {}
        with patch.object(live_feed, "fetch", return_value=feed):
            self.worker.fast_poll(t)
        with ledger.database("live") as db:
            return live.last_snapshot(db)

    def events(self):
        with ledger.database("live") as db:
            return list(ledger.events(db))

    def buy(self):
        s = self.minute(at("09:30:12"))
        self.assertEqual(self.send(s, reply([BUY]))[0], "已决策")
        self.quick(at("09:30:20"), 5000)
        return self.quick(at("09:30:25"), 5300)

    def protect(self):
        self.buy()
        s = self.minute(at("09:30:12", NEXT))
        self.assertEqual(self.send(s, reply(exits=[RULE]))[0], "更新条件")
        registered = self.quick(at("09:30:20", NEXT), 1010)
        self.assertIn(C, registered["fast"]["rules"])
        return s

    def test_new_volume_only_once_restart_and_cutoff(self):
        s = self.minute(at("09:30:12"))
        self.send(s, reply([BUY]))
        stale = self.quick(at("09:30:20"), 4000, lag=6)
        self.assertNotIn("base_time", stale["fast"]["pending"][C])
        self.quick(at("09:30:25"), 9000)
        self.quick(at("09:30:30"), 9000)
        self.assertFalse(self.events())
        self.worker = self.restart()
        tick = self.quick(at("09:30:35"), 9150)
        self.assertEqual(tick["accounts"][M]["positions"][C]["qty"], 100)
        self.assertEqual(tick["books"][M]["available"], {})
        self.assertEqual(tick["accounts"][M]["cash"], INITIAL - 100501)
        self.assertEqual(len(self.events()), 1)
        e = self.events()[0]
        self.assertEqual(
            (e["requested"], e["quantity"], e["cancelled"], e["volume_delta"]),
            (500, 100, 400, 150),
        )
        self.assertFalse(memory.restore(M, s))
        with ledger.database("live") as db:
            self.assertFalse(
                ai.pending(db, at("09:30:12").isoformat(timespec="minutes"))
            )
            self.assertEqual(
                portfolio.history(db, at("09:30:32").isoformat(), DAY, C)[0]["status"],
                "待撮合",
            )
            self.assertEqual(
                portfolio.history(db, at("09:30:36").isoformat(), DAY, C)[0]["filled"],
                100,
            )
        self.worker = self.restart()
        self.quick(at("09:30:40"), 9700)
        fresh = self.minute(at("09:31:12"), 10000)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(memory.restore(M, fresh)[C]["buys"][0][1], 100)
        with (
            ledger.database("live", True) as db,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            db.execute("DELETE FROM fast_ticks")

    def test_receipts_at_exact_cutoff_and_restart(self):
        self.buy()

        def read(hm):
            return memory.layers(at(hm).isoformat())["近期决定"]["S1"]["当时可见回执"]

        self.assertEqual(read("09:30:16")[0][2], "待处理")
        self.assertEqual(read("09:30:20")[0][2], "待撮合")
        self.assertEqual(read("09:30:25")[0][2:], ["部分成交", "300股"])
        self.worker = self.restart()
        self.quick(at("09:30:29"), 5400)
        with ledger.database("live") as db:
            rows = next(iter(receipts.read(db, "9999").values()))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1]["facts"]["available"], 0)
            self.assertEqual(rows[-1]["facts"]["cancelled"], 200)
        with (
            ledger.database("live", True) as db,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            db.execute("UPDATE action_receipts SET status='已成交'")

    def test_protection_has_parent_and_separate_fill(self):
        self.protect()
        self.quick(at("09:30:25", NEXT), 1100, 1040)
        self.quick(at("09:30:30", NEXT), 1200, 1038)
        with ledger.database("live") as db:
            entries = next(
                v for k, v in receipts.read(db, "9999").items() if k.startswith(NEXT)
            )
            self.assertEqual(
                [r["status"] for r in entries], ["已生效", "已触发", "待撮合", "已成交"]
            )
            self.assertEqual(
                entries[2]["facts"]["parent"], [entries[0]["ref"], "exits", 1, C]
            )
            self.assertEqual(entries[-1]["kind"], "condition")

    def test_skipped_wakes_and_old_authorization(self):
        self.protect()
        s = self.minute(at("09:31:12", NEXT), 1300)
        old = s["fast"]["rules"][C]
        stale = self.event(s)
        self.send(
            stale,
            reply(
                exits=[RULE],
                wakes=[
                    {"symbol": C, "type": t, "value": 1000}
                    for t in ("price_above", "price_below")
                ],
            ),
        )
        self.quick(at("09:31:20", NEXT), 1350, 990)
        with ledger.database("live") as db:
            entries = list(receipts.read(db, "9999").values())[-1]
            self.assertEqual(len(entries), 3)
            self.assertEqual({e["status"] for e in entries}, {"已跳过"})
            self.assertEqual(entries[1]["facts"]["authorization"]["ref"], old["ref"])
            self.assertEqual(entries[2]["facts"]["wakes"], [])

    def test_correct_only_observable_claims_and_one_relevant_reminder(self):
        s = self.buy()
        original = {
            "summary": "价格唤醒，今日买入不可卖，观望",
            "checks": [{"symbol": C, "wake": True}],
        }
        self.assertEqual(corrections.assess(original, s, {C}), [])
        old = corrections.summarize(
            [{"symbol": C, "kind": "wake", "source": "结构化核对", "error": True}]
        )
        self.assertEqual(
            (
                old["checked"],
                old["legacy_checked"],
                old["legacy_conflicts"],
                old["cases"],
            ),
            (0, 1, 1, []),
        )
        s["fast"]["wakes"][C] = [{"type": "price_above", "value": 1000}]
        explicit = {
            "summary": original["summary"],
            "checks": [{"symbol": C, "reminder_is_fill": False}],
        }
        checks = corrections.assess(explicit, s, {C})
        self.assertEqual(
            [(x["source"], x["error"]) for x in checks], [("reminder_is_fill", False)]
        )
        explicit["checks"][0]["reminder_is_fill"] = True
        self.assertTrue(corrections.assess(explicit, s, {C})[0]["error"])
        cases = corrections.assess(
            {"summary": f"复核{C}，今日不可卖，沿用自动止损。价格提醒已成交。"}, s, {C}
        )
        self.assertEqual([i["kind"] for i in cases], ["protection", "wake"])
        self.assertTrue(all(c["error"] for c in cases))
        self.assertFalse(
            corrections.assess({"summary": "考虑止损，价格提醒待定"}, s, {C})
        )
        self.assertFalse(
            corrections.assess({"summary": "沿用自动止损"}, s, {C, "000001"})
        )
        self.assertFalse(corrections.assess({"summary": "不能沿用自动止损"}, s, {C}))
        with ledger.database("live", True) as db:
            ref = "2026-12-16T09:32+08:00_DeepSeek"
            db.execute(
                "INSERT INTO ai_calls VALUES(?,?,?,?,?,1)",
                (ref, DAY, M, "mock", at("09:32").isoformat()),
            )
            db.execute(
                "INSERT INTO ai_answers VALUES(?,?,?,?,?)",
                (
                    ref,
                    at("09:32:15").isoformat(),
                    "观望",
                    ledger.encode({"checks": cases}),
                    "{}",
                ),
            )
            data = {"positions": [[C]], "quotes": [[C]]}
            self.assertIsNone(corrections.remind(db, at("09:32:15").isoformat(), data))
            self.assertIsNone(
                corrections.remind(
                    db, at("09:33").isoformat(), {"positions": [], "quotes": [[C]]}
                )
            )
            self.assertEqual(
                corrections.remind(db, at("09:33").isoformat(), data)[0], C
            )
            items = list(corrections.history(db, "9999"))
            self.assertIsNone(corrections.summarize(items)["repeat_rate"])
            again = [
                x
                | {
                    "ref": "next",
                    "asof": at("09:33").isoformat(),
                    "received": at("09:33:10").isoformat(),
                    "error": i == 0,
                }
                for i, x in enumerate(items)
            ]
            report = corrections.summarize(items + again)
            self.assertEqual(
                (
                    report["checked"],
                    report["errors"],
                    report["opportunities"],
                    report["repeats"],
                ),
                (4, 3, 2, 1),
            )
            self.assertEqual(report["cases"][0]["next"]["ref"], "next")
        self.assertIsNone(corrections.summarize([])["error_rate"])

    def test_trigger_restart_take_and_review(self):
        self.protect()
        armed = self.quick(at("09:30:25", NEXT), 1100, 1040)
        self.assertFalse(armed["fast"]["rules"])
        self.assertIn(C, armed["fast"]["pending"])
        self.assertEqual(len(self.events()), 1)
        self.worker = self.restart()
        self.quick(at("09:30:30", NEXT), 1200, 1038)
        self.quick(at("09:30:35", NEXT), 1300, 1042)
        e = self.events()[-1]
        self.assertEqual(
            (e["origin"], e["intent"], e["trigger_price"], e["price"]),
            ("condition", "止盈", 1040, 1038),
        )
        self.assertEqual(len(self.events()), 2)
        with ledger.database("live") as db:
            state = live.state(db, self.worker)
            self.assertEqual(len(state["history"]), 2)
            self.assertEqual(
                state["days"][-1]["accounts"][M]["positions"][C]["qty"], 200
            )
            self.assertEqual(
                portfolio.history(db, at("09:30:31", NEXT).isoformat(), NEXT, C)[0][
                    "filled"
                ],
                100,
            )
        for day in [DAY, NEXT]:
            live.close_day(
                {"day": day, "level": 6010, "quotes": quotes(at("15:00:00", day))}
            )
        with ledger.database("live") as db:
            stats, _, _, _ = review.collect(db, NEXT)
            self.assertEqual(
                (stats["automatic"], stats["sales"], stats["positions"][C]["qty"]),
                (1, 1, 200),
            )

    def test_no_text_inference_and_t_plus_one(self):
        self.buy()
        s = self.minute(at("09:31:12"), 5600)
        self.assertFalse(s["fast"]["rules"])
        with self.assertRaisesRegex(ValueError, "T\\+1"):
            ai.parse(reply(exits=[RULE]), {C}, s)
        self.send(s, reply([SELL]))
        self.quick(at("09:31:20"), 5800, 940)
        self.quick(at("09:31:25"), 6000, 940)
        self.assertIn("T+1", self.events()[-1]["error"])
        self.assertEqual(len(self.events()), 2)

    def test_bad_rules_cancel_and_lunch(self):
        old = self.protect()
        for changes in [
            {"stop": 1000},
            {"take": 940},
            {"quantity": True},
            {"quantity": 400},
            {"stop": None, "take": None},
            {"symbol": "920001"},
        ]:
            with self.assertRaises(ValueError):
                ai.parse(reply(exits=[RULE | changes]), {C}, old)
        with self.assertRaises(ValueError):
            ai.parse(reply([SELL], [RULE]), {C}, old)
        s = self.minute(at("09:31:12", NEXT), 1200)
        self.send(s, reply(exits=[{"symbol": C, "quantity": 0, "reason": "撤销"}]))
        after = self.quick(at("09:31:20", NEXT), 1400, 990)
        self.assertFalse(after["fast"]["rules"])
        self.assertFalse(after["fast"]["pending"])
        s = self.minute(at("11:29:12", NEXT), 1500)
        self.send(s, reply([SELL]), seconds=45)
        self.quick(at("11:29:58", NEXT), 1900)
        self.quick(at("11:30:01", NEXT), 2400)
        self.assertIn("过期", self.events()[-1]["error"])
        self.assertEqual(self.events()[-1]["cancelled"], 100)
        self.assertFalse(fast.continuous(at("11:30:00")))
        self.assertFalse(fast.continuous(at("14:57:00")))
        self.assertTrue(fast.continuous(at("13:00:00")))

    def test_hung_model_does_not_block_or_replay(self):
        self.protect()
        w = self.worker
        started, release, done = Event(), Event(), Event()

        async def blocked(*args):
            started.set()
            release.wait(3)
            done.set()
            return reply([SELL]), None

        t = at("09:32:12", NEXT)
        self.clock.return_value = t
        with (
            patch.object(ai.credentials, "get", return_value="mock"),
            patch.object(ai, "complete", side_effect=blocked),
            patch.object(live_feed, "fetch", return_value=quotes(t, 1200)),
        ):
            thread = Thread(target=w.decisions, daemon=True)
            thread.start()
            try:
                w.poll(t)
                self.assertTrue(started.wait(2))
                self.quick(at("09:32:21", NEXT), 1300, 975)
                end = self.quick(at("09:32:26", NEXT), 1500, 973)
                self.assertFalse(done.is_set())
                self.assertEqual(end["accounts"][M]["positions"][C]["qty"], 200)
                self.assertEqual(self.events()[-1]["intent"], "止损")
            finally:
                release.set()
                w.stop.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
        self.worker = self.restart()
        s = self.quick(at("09:32:31", NEXT), 1700)
        self.assertIn("持仓已变化", self.events()[-1]["error"])
        self.assertEqual(s["books"][M]["available"][C], 200)
        self.assertFalse(s["fast"]["pending"])

    def test_stale_missing_future_and_expiry(self):
        s = self.minute(at("09:30:12"))
        self.send(s, reply([BUY]))
        self.quick(at("09:30:20"), 3000, lag=-1)
        self.quick(at("09:30:35"), 7000, lag=15)
        self.quick(at("09:30:40"), 0)
        self.assertFalse(self.events())
        self.minute(at("09:31:12"), 8000)
        end = self.quick(at("09:31:16"), 9000)
        self.assertEqual(end["accounts"][M]["cash"], INITIAL)
        self.assertIn("过期", self.events()[0]["error"])

    def test_probe_and_late_response_cannot_enqueue(self):
        s = self.minute(at("09:30:12"))
        self.send(s, reply([BUY]), probe=True)
        late = self.send(s, reply([BUY]), seconds=101)
        self.assertIsNone(late[1])
        with ledger.database("live") as db:
            self.assertEqual(fast.watch(db, s, at("09:31:15").isoformat()), [])
        self.assertFalse(self.events())

    def test_latest_only_inbox_and_no_retroactive_capture(self):
        for clock in ("09:30:12", "09:31:12", "09:32:12"):
            t = at(clock)
            self.clock.return_value = t
            with patch.object(live_feed, "fetch", return_value=quotes(t)):
                self.worker.poll(t)
        self.assertEqual(self.worker.inbox.qsize(), 1)
        self.assertEqual(self.worker.inbox.get_nowait()["stamp"], t.isoformat())
        with ledger.database("live") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0], 3)

    def test_concurrent_fill_during_minute_freeze_uses_later_cutoff(self):
        t = at("09:30:12")
        s = self.minute(t)
        self.send(s, reply([BUY]), seconds=35)
        self.quick(at("09:31:07"), 2000)
        started = at("09:31:12")
        self.quick(at("09:31:13"), 2300, 1002)
        self.clock.return_value = at("09:31:14")
        snap = live.capture(started, quotes(started, 2100), members=[C], realtime=True)
        self.assertEqual(snap["stamp"], at("09:31:14").isoformat())
        self.assertEqual(snap["accounts"][M]["positions"][C]["qty"], 300)
        self.assertEqual(snap["quotes"][C]["close"], 1002)
        self.assertEqual(memory.restore(M, snap)[C]["buys"][0][1], 300)
        self.assertEqual(len(self.events()), 1)

    def test_missing_price_and_network_failure_recover_without_reusing_old_quote(self):
        import httpx

        self.protect()
        t = at("09:30:25", NEXT)
        self.clock.return_value = t
        with patch.object(
            live_feed, "fetch", side_effect=httpx.ConnectTimeout("timeout")
        ):
            self.worker.fast_poll(t)
        self.assertTrue(self.worker.fast_error)
        tick = self.quick(at("09:30:32", NEXT), 1300, 970, lag=11)
        self.assertIn(C, tick["fast"]["rules"])
        self.assertIn(C, tick["fast"]["missing"])
        self.assertEqual(tick["fast"]["count"], 1)
        self.quick(at("09:30:36", NEXT), 1400, 970)
        self.quick(at("09:30:41", NEXT), 1500, 968)
        self.assertIsNone(self.worker.fast_error)
        self.assertEqual(self.events()[-1]["intent"], "止损")
        self.assertEqual(self.events()[-1]["volume_delta"], 100)

    def test_end_of_day_rules_expire_and_do_not_trade_in_auction(self):
        self.protect()
        self.quick(at("14:56:56", NEXT), 8000, 980)
        expired = self.quick(at("14:57:01", NEXT), 8200, 970)
        self.assertEqual(expired["fast"]["rules"], {})
        self.assertFalse(expired["fast"]["pending"])
        self.assertEqual(expired["accounts"][M]["positions"][C]["qty"], 300)
        self.assertEqual(self.events()[-1]["filled_qty"], 0)

    def test_untriggered_exit_removed_at_auction(self):
        self.protect()
        end = self.quick(at("14:57:00", NEXT), 1900, 980)
        self.assertFalse(end["fast"]["rules"])
        self.assertEqual(len(self.events()), 1)

    def test_active_answer_can_cross_minute(self):
        s = self.minute(at("09:30:12"))
        result = self.send(s, reply([BUY]), seconds=70)
        self.assertEqual(result[0], "已决策")
        self.quick(at("09:31:25"), 2500)
        self.quick(at("09:31:30"), 2800)
        self.assertEqual(self.events()[-1]["filled_qty"], 300)

    def test_event_long_thinking_runs_beside_active_and_stop(self):
        self.protect()
        start = at("09:31:12", NEXT)
        s = self.minute(start, 1300)
        event = self.event(s)["event"]
        self.worker.monitor.offer(event)
        entered, release = Event(), Event()

        def finish_event():
            self.worker.run_event(event)
            self.worker.monitor.finish()

        async def respond(model, key, body, timeout, usage, stamp):
            if usage.get("event"):
                self.assertIsNone(timeout)
                self.assertEqual(body["reasoning_effort"], "high")
                entered.set()
                release.wait(5)
                return reply([SELL]), None
            self.assertEqual(timeout, 100)
            return reply(), None

        with (
            patch.object(ai.credentials, "get", return_value="mock"),
            patch.object(ai, "complete", side_effect=respond) as requests,
        ):
            self.assertEqual(self.worker.monitor.take(start), event)
            thread = Thread(target=finish_event)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                for clock in ("09:32:12", "09:34:12"):
                    t = at(clock, NEXT)
                    snap = self.minute(t, 1500)
                    asyncio.run(ai.decide(snap, t))
                self.assertEqual(requests.call_count, 3)
                self.quick(at("09:34:20", NEXT), 1600, 975)
                self.quick(at("09:34:25", NEXT), 1800, 970)
                self.assertEqual(self.events()[-1]["intent"], "止损")
            finally:
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
        self.worker = self.restart()
        self.quick(at("09:34:30", NEXT), 2000, 1000)
        self.assertIn("持仓已变化", self.events()[-1]["error"])
        with ledger.database("live") as db:
            log = ai.report(db, NEXT)[0]["log"]
            r = next(x for x in log if x["usage"].get("event"))
            self.assertEqual(r["status"], "已决策")
            self.assertEqual(r["usage"]["phase"], "事件决策")
            self.worker.monitor.restore(db, at("09:34:32", NEXT))
        self.worker.monitor.offer(event | {"at": at("09:34:33", NEXT).isoformat()})
        self.assertFalse(self.worker.monitor.pending)
        with (
            self.assertRaises(sqlite3.IntegrityError),
            ledger.database("live", True) as db,
        ):
            db.execute("DELETE FROM event_triggers")

    def event(self, s):
        e = signals.signal(s["stamp"], "价格唤醒", 2, [C], "price_above", 1000, C)
        return s | {"event": e, "market_stamp": s["stamp"]}

    def test_event_older_request_arrives_after_newer_answer_and_restart(self):
        s = self.minute(at("09:30:12"))
        later = self.minute(at("09:32:12"), 1200)
        self.send(later, reply())
        self.quick(at("09:32:20"), 1500)
        self.send(self.event(s), reply([BUY]), seconds=140)
        self.worker = self.restart()
        self.quick(at("09:32:35"), 2000)
        self.quick(at("09:32:40"), 2500)
        self.assertEqual(self.events()[0]["filled_qty"], 500)
        self.assertEqual(self.events()[0]["event"]["symbol"], C)
        self.worker = self.restart()
        self.quick(at("09:32:45"), 2700)
        self.assertEqual(len(self.events()), 1)

    def test_same_cycle_event_wins_then_rechecks_price_before_execution(self):
        s = self.minute(at("09:30:12"))
        self.send(s, reply([BUY]))
        self.send(self.event(s), reply([BUY | {"reason": "事件"}]), seconds=4)
        accepted = self.quick(at("09:30:20"), 1500)
        self.assertEqual(accepted["fast"]["pending"][C]["reason"], "事件")
        self.assertIn("事件决策优先", self.events()[0]["error"])
        end = self.quick(at("09:30:25"), 2000, 990)
        self.assertIn("条件已解除", self.events()[1]["error"])
        self.assertEqual(end["accounts"][M]["cash"], INITIAL)

    def test_signal_task_cannot_reserve_twice_or_commit_after_failure(self):
        t = at("09:30:12")
        s = self.event(self.minute(t))
        mon = self.worker.monitor
        mon.offer(s["event"])
        e = mon.take(t)

        async def answer(*args):
            mon.disconnected("ReadError")
            return reply([BUY]), None

        with patch.object(ai, "complete", side_effect=answer):
            ref = asyncio.run(ai.ask(M, "mock", s, t, minute=True, monitor=mon))
        self.assertIsNone(ai.reserve(M, t + timedelta(seconds=1), event=e))
        with ledger.database("live") as db:
            self.assertIsNone(
                db.execute(
                    "SELECT plan FROM ai_answers WHERE ref=?", (ref,)
                ).fetchone()[0]
            )
            self.assertFalse(list(fast.commands(db, s["fast"], t.isoformat())))
        mon.finish()
        mon.flush()
        with ledger.database("live") as db:
            other = signals.Monitor()
            other.restore(db, t)
            self.assertFalse(other.pending)
            self.assertIn("断开", [r["stage"] for r in other.state()["recent"]])

    def test_old_signal_requires_current_valid_condition(self):
        t = at("09:30:12")
        s = self.event(self.minute(t))
        mon = self.worker.monitor
        mon.offer(s["event"])
        now = t + timedelta(seconds=76)
        self.minute(now, 1100, 990)
        with patch.object(ai, "decide") as decide:
            reason = self.worker.run_event(mon.take(now))
            self.assertIn("解除", reason)
            decide.assert_not_called()

    def test_late_event_has_no_authority_if_reversed_or_after_lunch(self):
        s = self.minute(at("09:30:12"))
        self.send(self.event(s), reply([BUY]), seconds=110)
        self.quick(at("09:32:05"), 1800, 990)
        self.assertIn("条件已解除", self.events()[0]["error"])
        s = self.minute(at("11:29:12"), 2000)
        received = self.send(self.event(s), reply([BUY]), seconds=6000)
        self.assertIsNone(received[1])
        self.assertIn("跨交易时段", received[0])

    def test_stop_preempts_unfilled_model_order_even_while_event_busy(self):
        self.protect()
        s = self.minute(at("09:32:12", NEXT), 1200)
        self.send(s, reply([SELL]))
        self.quick(at("09:32:18", NEXT), 1300)
        self.worker.monitor.active = self.event(s)["event"] | {"value": 950}
        self.quick(at("09:32:23", NEXT), 1400, 975)
        self.quick(at("09:32:28", NEXT), 1700, 975)
        self.assertIn("保护单优先", self.events()[-2]["error"])
        self.assertEqual(self.events()[-1]["origin"], "condition")

    def test_wake_only_not_a_trade_and_reject_bad_rules(self):
        s = self.minute(at("09:30:12"))
        w = {"symbol": C, "type": "price_below", "value": 990}
        for invalid in [
            [w, w],
            [w | {"symbol": "600000"}],
            [w | {"value": 990.1}],
            [w | {"value": True}],
        ]:
            with self.assertRaises(ValueError):
                ai.parse(reply(wakes=invalid), {C}, s)
        self.assertEqual(self.send(s, reply(wakes=[w]))[0], "更新提醒")
        self.quick(at("09:30:20"), 1500)
        self.quick(at("09:30:25"), 1700, 985)
        mon = self.worker.monitor
        self.assertEqual(mon.state()["queued"], 1)
        event = mon.take(at("09:30:26"))
        mon.finish()
        self.assertEqual(event["symbol"], C)
        self.quick(at("09:30:30"), 1800, 980)
        self.assertFalse(mon.pending)
        later = self.minute(at("09:32:12"), 2000)
        self.send(later, reply(wakes=[]))
        end = self.quick(at("09:32:20"), 2100)
        self.assertFalse(end["fast"]["wakes"])
        self.assertFalse(self.events())

    def test_worsening_drop_supersedes_old_sell_and_reassesses_once(self):
        self.buy()
        self.minute(at("09:30:12", NEXT))
        self.quick(at("09:30:20", NEXT), 1100)
        self.quick(at("09:30:25", NEXT), 1200, 985)
        mon = self.worker.monitor
        first = mon.take(at("09:30:25", NEXT))
        calls = []

        async def analyze(model, key, body, timeout, usage, stamp):
            self.assertIsNone(timeout)
            calls.append(usage["event"]["drop_bp"])
            if len(calls) == 1:
                self.quick(at("09:30:30", NEXT), 1300, 970)
                self.quick(at("09:30:35", NEXT), 1400, 950)
            return reply([SELL]), None

        with (
            patch.object(ai.credentials, "get", return_value="mock"),
            patch.object(ai, "complete", side_effect=analyze),
        ):
            self.worker.run_event(first)
            mon.finish()
            s = self.quick(at("09:30:40", NEXT), 1500, 950)
            self.assertFalse(s["fast"]["pending"])
            self.assertEqual(mon.state()["queued"], 1)
            with ledger.database("live") as db:
                answer = db.execute(
                    "SELECT status,plan FROM ai_answers JOIN event_triggers USING(ref)"
                ).fetchone()
                self.assertIn("新变化", answer["status"])
                self.assertIsNone(answer["plan"])
            self.worker.run_event(mon.take(at("09:30:40", NEXT)))
            mon.finish()
        self.assertEqual(calls, [150, 450])
        self.quick(at("09:30:45", NEXT), 1600, 950)
        state = self.quick(at("09:30:50", NEXT), 1700, 950)
        self.assertEqual(self.events()[-1]["filled_qty"], 100)
        self.assertEqual(state["accounts"][M]["positions"][C]["qty"], 200)
        self.assertFalse(mon.pending)
