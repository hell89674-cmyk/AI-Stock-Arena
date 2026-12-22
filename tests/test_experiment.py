import asyncio
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from threading import Lock, Thread
from unittest.mock import patch

from test_fast import BUY, DAY, C, M, at, quotes, reply

from arena import (
    ai,
    evaluation,
    experiment,
    ledger,
    live,
    live_feed,
    memory,
    signals,
    strategy,
)


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(tmp.name)))
        self.clock = self.enterContext(
            patch.object(ledger, "now", return_value=at("19:00:00", "2026-12-15"))
        )
        self.enterContext(patch.object(ai.credentials, "get", return_value="mock"))
        ledger.initialize("live")
        strategy.initialize()
        self.worker = live.Worker(Lock())
        self.worker.calendar = {DAY: True}
        self.worker.pool = {"names": {C: "示例"}}
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": {}})
        with ledger.database("live", True) as db:
            db.execute(
                "INSERT INTO reviews VALUES(?,?,?,?,?)",
                (
                    "2026-12-15",
                    at("18:01", "2026-12-15").isoformat(),
                    "{}",
                    ledger.encode(
                        {
                            "risk": "隔夜风险",
                            "execution": "检查量价",
                            "next_session": "核对可卖量",
                        }
                    ),
                    "完成",
                ),
            )
        ai.reserve(M, at("14:00", "2026-12-15"))
        self.start = experiment.create()
        self.worker.enable_trial()

    def report(self):
        return experiment.report(self.worker, live.last_snapshot)

    def test_paired_evaluation_has_no_trading_side_effects(self):
        t = at("09:30:12")
        self.clock.return_value = t
        with ledger.branch(True):
            live.capture(t, quotes(t), members=[C], realtime=True)
            ref = ai.reserve(M, t)
            before = ledger.path("live").read_bytes()

            async def mock(model, key, body, timeout, usage, stamp):
                usage.update(prompt_tokens=100, cost_units=200)
                if body.get("tools") and len(body["messages"]) == 2:
                    from test_kline import call, response

                    return response(call(C)).json(), None
                return reply([BUY]), None

            for mode in ("fixed", "tools"):
                dst = ledger.DATA / mode
                result = asyncio.run(
                    evaluation.evaluate(ref, mode, dst, repeats=2, complete=mock)
                )
                a, b = result.values()
                self.assertEqual((a["n"], b["valid"]), (2, 2))
                self.assertEqual(a["calls"], 4 if mode == "tools" else 2)
                self.assertEqual(b["cost_units"], a["calls"] * 200)
                pair = json.loads((dst / "inputs.json").read_text(encoding="utf8"))[
                    "requests"
                ]
                data = [json.loads(x["messages"][1]["content"]) for x in pair.values()]
                self.assertIn("分层记忆", data[1])
                data[1].pop("分层记忆")
                self.assertEqual(data[0], data[1])
                self.assertEqual(
                    pair["base"].get("tools"), pair["layered"].get("tools")
                )
                self.assertNotIn("save_strategy_memory", str(pair["base"].get("tools")))
                blind = json.loads((dst / "blind.json").read_text(encoding="utf8"))
                self.assertEqual(len(blind), 4)
                self.assertNotIn("arm", blind[0])
            self.assertEqual(before, ledger.path("live").read_bytes())

    def test_layered_restart_does_not_reactivate_control(self):
        control = [ledger.path(k) for k in ("live", "strategy")]
        before = [p.read_bytes() for p in control]
        live.initialize_layered()
        w = live.Worker(Lock(), layered=True)
        w.calendar = {DAY: True}
        w.pool = {"names": {C: "示例"}, "asof": DAY, "updated": DAY, "closed": {}}
        with patch.object(Thread, "start", autospec=True) as start:
            w.start()
        names = [call.args[0].name for call in start.call_args_list]
        self.assertEqual(names.count("paper-decision-6d"), 1)
        self.assertEqual(names.count("paper-events-6d"), 1)
        self.assertEqual(names.count("paper-event-health-6d"), 1)
        self.assertFalse(any(n.endswith("-6c") for n in names))
        self.assertEqual(w.arms(), (w,))

        t = at("09:30:12")
        self.clock.return_value = t
        with patch.object(live_feed, "fetch", return_value=quotes(t)):
            w.poll(t)
        snap = w.inbox.get_nowait()
        with patch.object(ai, "complete", return_value=(reply([BUY]), None)) as call:
            w.run_branch(lambda: asyncio.run(ai.decide(snap, t)))
        call.assert_awaited_once()
        body = call.call_args.args[2]
        self.assertIn("分层记忆", json.loads(body["messages"][1]["content"]))
        for seconds, volume in [(5, 1300), (10, 1800)]:
            tick = t + timedelta(seconds=seconds)
            self.clock.return_value = tick
            with patch.object(live_feed, "fetch", return_value=quotes(tick, volume)):
                w.fast_poll(tick)
        self.clock.return_value = at("18:00")
        with patch.object(live.actions, "refresh") as refresh:
            w.refresh_actions(self.clock.return_value)
        refresh.assert_called_once_with({C}, DAY)
        daily = {"day": DAY, "level": 6001, "quotes": quotes(at("15:00"))}
        reviewed = []
        with (
            patch.object(live.market, "public_market", return_value=daily),
            patch.object(
                live.review,
                "pending",
                side_effect=lambda _: reviewed.append(ledger.layered.get()),
            ),
        ):
            w.maintenance(self.clock.return_value)
        self.assertEqual(reviewed, [True])
        with ledger.branch(True), ledger.database("live") as db:
            self.assertEqual(ledger.latest(db)["day"], DAY)
            self.assertIn(C, json.loads(ledger.latest(db)["accounts"])[M]["positions"])
        self.assertEqual([p.read_bytes() for p in control], before)

    def test_incomplete_layered_store_never_falls_back_to_control(self):
        with ledger.branch(True):
            path = ledger.path("live")
            path.rename(path.with_suffix(".offline"))
        with self.assertRaisesRegex(ValueError, "缺少 6D"):
            live.initialize_layered()
        self.assertFalse(path.exists())

    def poll(self, t):
        self.clock.return_value = t
        with patch.object(live_feed, "fetch", return_value=quotes(t)) as fetch:
            self.worker.poll(t)
        fetch.assert_called_once()
        snaps = [w.inbox.get_nowait() for w in self.worker.arms()]
        self.assertEqual(snaps[0]["stamp"], snaps[1]["stamp"])
        self.assertEqual(snaps[0]["quotes"], snaps[1]["quotes"])
        return snaps

    def test_shared_market_isolated_orders_usage_and_restart(self):
        self.assertEqual(self.report()["difference"], 0)
        self.assertEqual([a["meter"]["calls"] for a in self.report()["arms"]], [0, 0])
        t = at("09:30:12")
        snaps = self.poll(t)
        self.assertEqual(snaps[0], snaps[1])
        sent = {}

        async def complete(model, key, body, timeout, usage, stamp):
            b = ledger.layered.get()
            sent[b] = body
            usage.update(
                prompt_tokens=100, completion_tokens=10, cost_units=200 if b else 100
            )
            res = reply([BUY] if b else [])
            if b:
                message = res["choices"][0]["message"]
                message["content"] = ledger.encode(
                    json.loads(message["content"])
                    | {"memory_used": ["M1", "fake", "M1"]}
                )
            return res, None

        with patch.object(ai, "complete", side_effect=complete):

            async def run(b, s):
                with ledger.branch(b):
                    await ai.decide(s, t)

            async def parallel():
                await asyncio.gather(run(False, snaps[0]), run(True, snaps[1]))

            asyncio.run(parallel())
        self.assertEqual(set(sent), {True, False})
        a, b = [json.loads(sent[k]["messages"][1]["content"]) for k in [False, True]]
        self.assertNotIn("分层记忆", a)
        self.assertNotIn("memory_used", sent[False]["messages"][0]["content"])
        layers = b.pop("分层记忆")
        self.assertEqual(layers["近期复盘"]["M1"]["风险"], "隔夜风险")
        self.assertEqual(a, b)
        self.assertEqual(sent[False]["tools"], sent[True]["tools"])
        self.assertEqual(sent[False]["model"], sent[True]["model"])
        for seconds, vol in [(5, 1300), (10, 1800)]:
            t1 = t + timedelta(seconds=seconds)
            self.clock.return_value = t1
            with patch.object(
                live_feed, "fetch", return_value=quotes(t1, vol)
            ) as fetch:
                self.worker.fast_poll(t1)
            fetch.assert_called_once()
        r = self.report()
        self.assertEqual(r["paired"], 1)
        self.assertEqual([a["trades"] for a in r["arms"]], [0, 1])
        self.assertEqual([a["meter"]["cost_units"] for a in r["arms"]], [100, 200])
        self.assertEqual(r["pair"][1]["layers"]["used"], ["M1"])
        self.assertLess(r["difference"], 0)
        for arm in self.worker.arms():
            with ledger.branch(arm.layered), ledger.database("live") as db:
                s = live.last_snapshot(db)
                self.assertEqual(C in s["accounts"][M]["positions"], arm.layered)
                self.assertEqual(s["books"][M]["available"].get(C, 0), 0)
                self.assertEqual(
                    C in memory.restore(M, s | {"stamp": t1.isoformat()}), arm.layered
                )
        self.assertEqual(experiment.create(), self.start)
        self.worker = live.Worker(Lock())
        self.worker.enable_trial()
        self.assertEqual(self.report()["arms"][1]["trades"], 1)
        self.assertFalse(ledger.layered.get())

    def test_worker_threads_and_tools_never_cross_stores(self):
        seen = {}

        def sample():
            seen[ledger.layered.get()] = (
                ledger.path("live"),
                ledger.path("strategy"),
                ledger.path("candles"),
            )

        threads = [
            Thread(target=w.run_branch, args=(sample,)) for w in self.worker.arms()
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertNotEqual(seen[True][0], seen[False][0])
        self.assertNotEqual(seen[True][1], seen[False][1])
        self.assertEqual(seen[True][2], seen[False][2])
        with ledger.branch(True), ledger.database("strategy", True) as db:
            db.execute("insert into runs values(?)", (DAY,))
        with ledger.database("strategy") as db:
            self.assertFalse(
                db.execute("select 1 from runs where day=?", (DAY,)).fetchone()
            )

    def test_only_completed_own_history_with_cutoff_and_five_round_limit(self):
        t = at("09:30:12")
        with ledger.branch(True):
            for i in range(7):
                stamp = t + timedelta(minutes=i)
                ref = ai.reserve(M, stamp)
                plan = {"summary": str(i), "orders": [], "fast": True}
                with ledger.database("live", True) as db:
                    db.execute(
                        "INSERT INTO ai_answers VALUES(?,?,?,?,?)",
                        (ref, stamp.isoformat(), "OK", "{}", ledger.encode(plan)),
                    )
            result = memory.layers((t + timedelta(minutes=6)).isoformat())
            self.assertEqual(
                [d["决策"] for d in result["近期决定"].values()],
                ["5", "4", "3", "2", "1"],
            )
            self.assertEqual(
                memory.layers(at("17:00", "2026-12-15").isoformat())["近期复盘"], {}
            )
        self.assertEqual(memory.layers(at("15:00").isoformat())["近期决定"], {})

    def test_shared_close_and_both_reviews_independent(self):
        self.worker.pool.update(asof=DAY, updated=DAY, closed={})
        t = at("18:00:00")
        self.clock.return_value = t
        daily = {"day": DAY, "level": 6001, "quotes": quotes(at("15:00"))}
        groups = []
        with (
            patch.object(live.market, "public_market", return_value=daily) as feed,
            patch.object(
                live.review,
                "pending",
                side_effect=lambda _: groups.append(ledger.layered.get()),
            ),
        ):
            self.worker.maintenance(t)
        feed.assert_called_once()
        self.assertEqual(groups, [False, True])
        for arm in self.report()["arms"]:
            self.assertEqual(arm["points"][-1]["day"], DAY)
            self.assertFalse(arm["intraday"])

    def test_event_only_in_experiment_and_no_fallback_to_control(self):
        t = at("09:30:12")
        self.poll(t)
        event = signals.signal(
            t.isoformat(), "价格唤醒", 2, [C], "price_above", 1000, C
        )
        w = self.worker.trial
        w.monitor.offer(event)
        self.assertFalse(self.worker.monitor.pending)

        async def complete(model, key, body, timeout, usage, stamp):
            self.assertIsNone(timeout)
            self.assertTrue(ledger.layered.get())
            self.assertIn("分层记忆", json.loads(body["messages"][1]["content"]))
            return None, "超时或网络错误"

        with patch.object(ai, "complete", side_effect=complete):
            w.run_branch(lambda: w.run_event(w.monitor.take(t)))
        w.monitor.finish()
        r = self.report()
        self.assertEqual(r["paired"], 0)
        a, b = r["arms"]
        self.assertEqual(a["decisions"], 0)
        self.assertEqual(b["events"], 1)
        self.assertEqual(b["valid"], 0)
        self.assertEqual(b["meter"]["unmetered"], 1)
        self.assertEqual(b["latest"]["status"], "超时或网络错误")

    def test_verified_specific_memory_only_when_relevant(self):
        s = {
            "stamp": self.start["created"],
            "pulse": {
                "breadth": {"phase": "修复"},
                "groups": {C: "银行", "600001": "能源"},
            },
        }

        def case(industry=None):
            return {
                "conditions": {
                    "intent": "加仓",
                    **({"phase": "修复", "industry": industry} if industry else {}),
                },
                "validation": {"n": 4, "mean_pct": 0.6},
                "version": 1,
                "checked": s["stamp"],
            }

        with patch.object(
            strategy, "lessons", return_value=[case(), case("能源"), case("银行")]
        ) as lookup:
            self.assertNotIn("industry", strategy.hints(s)[0])
            selected = strategy.hints(s, relevant={C})
            self.assertEqual(selected[0]["industry"], "银行")
            self.assertEqual(len(selected), 2)
            lookup.assert_called_with(s["stamp"], verified=True)
