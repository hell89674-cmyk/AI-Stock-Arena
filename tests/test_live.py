import asyncio
import json
import sqlite3
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import patch

import httpx

from arena import ai, feeds, ledger, live, live_feed, review

D = "2026-12-16"
NEXT = "2026-12-17"
CODE = feeds.CODES[0]


def at(hm, day=D):
    return datetime.fromisoformat(day + "T" + hm + ":12+08:00")


def quotes(t, price=1000, volume=1000):
    return {
        c: live_feed.quote(c, "正常", price / 100, 10, volume, t - timedelta(seconds=4))
        for c in feeds.CODES
    }


class RealTime(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(temp.name)))
        self.clock = self.enterContext(
            patch.object(ledger, "now", return_value=at("09:30"))
        )
        self.key = self.enterContext(
            patch.object(ai.credentials, "get", return_value="")
        )
        self.enabled = ai.ACTIVE
        self.enterContext(patch.object(ai, "ACTIVE", ai.MODELS))
        self.post = self.enterContext(patch.object(httpx.AsyncClient, "post"))
        ledger.initialize("live")
        self.worker = live.Worker(Lock())
        self.worker.pool = {"names": {c: "正常" for c in feeds.CODES}}
        self.worker.calendar = {D: True, NEXT: True, "2026-12-19": False}
        live.close_day(
            {"day": "2026-12-15", "level": 6000, "quotes": quotes(at("09:30"))}
        )

    def state(self):
        with ledger.database("live") as db:
            return live.state(db, self.worker)

    def tick(self, t, price=1000, volume=1000):
        self.clock.return_value = t
        return live.capture(t, quotes(t, price, volume))

    def decide(
        self,
        t,
        side="BUY",
        snapshot=None,
        codes=feeds.CODES,
        reason="成交活跃",
        intent=None,
        volume=1000,
    ):
        self.key.return_value = "mocked-key"
        self.clock.return_value = t
        snapshot = snapshot or self.tick(t, volume=volume)

        def mock(url, *, json, headers):
            m = "GPT" if "openai" in url else "DeepSeek"
            self.assertEqual(url, ai.ENDPOINT[m])
            self.assertEqual(json["model"], ai.MODEL[m])
            self.assertEqual(headers, {"Authorization": "Bearer mocked-key"})
            watch = list(codes)[:30] if m == "GPT" else list(codes)[-30:]
            plan = {
                "summary": "观察成交量",
                "watch": watch,
                "orders": [
                    {
                        "side": side,
                        "symbol": c,
                        "quantity": 100,
                        "reason": reason,
                        "intent": intent or ("建仓" if side == "BUY" else "减仓"),
                        "strategy": {
                            "horizon": "两日",
                            "take_profit": "冲高回落",
                            "stop_loss": "跌破昨收",
                            "intraday": "有底仓且价差覆盖费用",
                        }
                        if side == "BUY"
                        else None,
                    }
                    for c in watch[:8]
                ]
                if side
                else [],
            }
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": ledger.encode(plan)},
                        }
                    ],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                },
            )

        self.post.side_effect = mock
        asyncio.run(ai.decide(snapshot, t))
        return snapshot

    def test_tencent_share_units_and_fallback_ranking(self):
        t = at("09:42")
        codes = ["688729", "600036", "000001"]

        def raw(code, volume):
            fields = ["0"] * 32
            fields[1:5] = ["示例", code, "10", "10"]
            fields[6] = str(volume)
            fields[30] = "20261216094207"
            return (
                "v_"
                + ("sh" if code.startswith("6") else "sz")
                + code
                + '="'
                + "~".join(fields)
                + '";'
            )

        def handler(request):
            lines = [
                raw(c, v) for c, v in zip(codes, [8055479, 90000, 100000], strict=True)
            ]
            return httpx.Response(200, content="\n".join(lines).encode("gb18030"))

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            market = live_feed.tencent(client, codes)
        self.assertEqual(
            [market[c]["volume"] for c in codes], [8055479, 9000000, 10000000]
        )
        snap = live.capture(t, market)
        self.assertEqual(snap["volume_unit"], "shares")
        self.assertEqual(ai.minute_context(snap, t)[0], codes[::-1])
        with ledger.database("live") as db:
            self.assertEqual(live.last_snapshot(db)["quotes"], market)

    def test_legacy_volume_is_corrected_only_on_read(self):
        t = at("09:42")
        c = "688729"
        pool = {
            "source": "腾讯公开行情",
            "closed": {c: {"volume": 805547900}, "000001": {"volume": 200}},
        }
        file = ledger.DATA / "hs300.json"
        file.write_text(ledger.encode(pool), encoding="utf8")
        self.assertEqual(live_feed.load_pool()["closed"][c]["volume"], 8055479)
        self.assertEqual(json.loads(file.read_text(encoding="utf8")), pool)
        pool["source"] = "Tushare rt_k"
        self.assertEqual(
            live_feed.normalize_snapshot(pool)["closed"][c]["volume"], 805547900
        )
        q = live_feed.quote(c, "示例", 10, 10, 805547900, t)
        old = live.begin_day(
            {
                m: {"positions": {}, "equity": 10000000, "cash": 10000000}
                for m in ai.MODELS
            }
        )
        old.update(quotes={c: q}, source="腾讯公开行情", stamp=t.isoformat())
        with ledger.database("live", True) as db:
            db.execute(
                "INSERT INTO ticks VALUES(?,?,?)",
                (t.isoformat(timespec="minutes"), ledger.encode(old), "[]"),
            )
        due = at("09:43")
        order = {
            "model": "DeepSeek",
            "symbol": c,
            "quantity": 200,
            "side": "BUY",
            "decided": t.isoformat(),
            "eligible": due.isoformat(timespec="minutes"),
        }
        with patch.object(ai, "pending", return_value=[order]):
            snap = live.capture(
                due, {c: live_feed.quote(c, "示例", 10, 10, 8055679, due)}
            )
        self.assertEqual(snap["accounts"]["DeepSeek"]["positions"][c]["qty"], 200)
        self.assertEqual(
            live_feed.normalize_snapshot(snap)["quotes"][c]["volume"], 8055679
        )
        with ledger.database("live") as db:
            stored = json.loads(
                db.execute(
                    "SELECT snapshot FROM ticks ORDER BY slot LIMIT 1"
                ).fetchone()[0]
            )
        self.assertEqual(stored, old)

    def test_long_narrative_does_not_bypass_order_checks(self):
        plan = {"summary": "长文" * 250, "watch": [], "orders": []}
        reply = {
            "choices": [
                {"finish_reason": "stop", "message": {"content": ledger.encode(plan)}}
            ]
        }
        self.assertEqual(ai.parse(reply, {CODE})["summary"], plan["summary"])
        plan["orders"] = [
            {
                "symbol": CODE,
                "side": "BUY",
                "quantity": 100,
                "intent": "建仓",
                "reason": "缺少计划",
            }
        ]
        reply["choices"][0]["message"]["content"] = ledger.encode(plan)
        with self.assertRaises(ValueError):
            ai.parse(reply, {CODE})

    def test_deepseek_only_and_isolated_probe(self):
        self.assertEqual(self.enabled, ("DeepSeek",))
        t = at("09:30")
        with patch.object(ai, "ACTIVE", self.enabled):
            snap = self.decide(t)
            self.post.assert_awaited_once()
            call = self.post.call_args
            self.assertEqual(call.args[0], ai.ENDPOINT["DeepSeek"])
            self.assertEqual(call.kwargs["json"]["thinking"], {"type": "enabled"})
            self.assertEqual(call.kwargs["json"]["reasoning_effort"], "high")
            self.assertFalse(asyncio.run(ai.ask("GPT", "mocked-key", snap, t)))
            self.assertTrue(
                asyncio.run(ai.ask("DeepSeek", "mocked-key", snap, t, probe=True))
            )
        self.assertEqual(self.post.call_count, 2)
        state = self.state()
        self.assertEqual(len(state["history"]), 5)
        self.assertIsNone(state["live"]["ai"]["reserved"])
        self.assertEqual(sum(bool(r["preview"]) for r in state["live"]["ai"]["log"]), 1)
        with ledger.database("live") as db:
            self.assertEqual(len(ai.pending(db, t.isoformat(timespec="minutes"))), 5)
        self.tick(at("09:31"), 1000, 2000)
        self.assertEqual(len(self.state()["history"]), 5)
        self.assertTrue(
            all(
                r["model"] == "DeepSeek" and r.get("price")
                for r in self.state()["history"]
            )
        )

    def test_strategy_memory_and_intraday_reentry(self):
        with patch.object(ai, "ACTIVE", self.enabled):
            self.decide(at("09:30"), codes=[CODE], reason="第一笔")
            first = self.tick(at("09:31"), 1003, 2000)
            self.decide(
                at("09:32"), codes=[CODE], reason="第二笔", intent="加仓", volume=2100
            )
            self.tick(at("09:33"), 1004, 3000)
            self.decide(at("09:34"), "SELL", codes=[CODE], intent="止损", volume=3100)
            late = self.tick(at("09:35"), 1001, 4000)
            mem = ai.memory.restore("DeepSeek", late)[CODE]
            self.assertNotIn("last_sale", mem)
            self.assertEqual([r[4] for r in mem["buys"]], ["第一笔", "第二笔"])
            self.assertEqual(len(ai.memory.restore("DeepSeek", first)[CODE]["buys"]), 1)
            self.assertEqual(ai.memory.restore("GPT", late), {})
            ledger.initialize("live")
            self.decide(at("09:30", NEXT), "SELL", codes=[CODE], intent="做T卖出")
            data = json.loads(
                self.post.call_args.kwargs["json"]["messages"][1]["content"]
            )
            self.assertEqual(
                data["memory"][CODE]["buys"][0][5]["stop_loss"], "跌破昨收"
            )
            self.assertEqual(data["memory"][CODE]["count"], 2)
            self.tick(at("09:31", NEXT), 1020, 2000)
            snap = self.tick(at("09:32", NEXT), 1020, 2000)
            self.decide(at("09:32", NEXT), side=None, snapshot=snap)
            data = json.loads(
                self.post.call_args.kwargs["json"]["messages"][1]["content"]
            )
            self.assertEqual(data["memory"][CODE]["t_net"], -100)
            self.assertEqual(data["memory"][CODE]["last_t"][2:4], [1020, "做T卖出"])
            self.decide(
                at("09:34", NEXT), "SELL", codes=[CODE], intent="清仓", volume=2100
            )
            closed = self.tick(at("09:35", NEXT), 1010, 3000)
            self.assertEqual(ai.memory.restore("DeepSeek", closed)[CODE]["buys"], [])
            self.decide(
                at("09:36", NEXT),
                codes=[CODE],
                intent="做T买入",
                reason="回补",
                volume=3100,
            )
            again = self.tick(at("09:37", NEXT), 1000, 4000)
            mem = ai.memory.restore("DeepSeek", again)[CODE]
            self.assertEqual(mem["t_net"], 0)
            self.assertEqual([r[4] for r in mem["buys"]], ["回补"])
            self.assertEqual(
                self.state()["history"][-1]["strategy"]["take_profit"], "冲高回落"
            )

    def test_missing_buy_strategy_is_rejected(self):
        order = {
            "symbol": CODE,
            "quantity": 100,
            "side": "BUY",
            "reason": "观察",
            "intent": "建仓",
        }
        for bad in (
            None,
            {},
            {"horizon": "", "take_profit": "a", "stop_loss": "b", "intraday": "c"},
        ):
            plan = {
                "watch": [],
                "summary": "观察",
                "orders": [order | {"strategy": bad}],
            }
            reply = {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": ledger.encode(plan)},
                    }
                ]
            }
            with self.assertRaises(ValueError):
                ai.parse(reply, {CODE})

    def test_memory_size(self):
        fields = ("horizon", "take_profit", "stop_loss", "intraday")
        record = [
            "2026-12-15 09:31",
            100,
            1200,
            "加仓",
            "股" * 60,
            dict.fromkeys(fields, "量" * 32),
        ]
        history = {
            str(600000 + i): {"buys": [record] * 100, "t_net": 0} for i in range(8)
        }
        packed = ai.memory.compact(history, 7000)
        self.assertEqual(len(packed), 8)
        self.assertLessEqual(len(ledger.encode(packed).encode()), 7000)
        self.assertTrue(all(v["count"] == 100 and v["buys"] for v in packed.values()))

    def test_earlier_poll_keeps_open_close_and_auction_times(self):
        for hm, second in [
            ("09:30", 12),
            ("09:31", 8),
            ("11:29", 8),
            ("11:30", 12),
            ("13:00", 12),
            ("13:01", 8),
            ("14:55", 8),
            ("14:56", 12),
            ("15:00", 12),
        ]:
            t = at(hm).replace(second=second)
            self.assertEqual(
                live.next_poll(t - timedelta(seconds=1), self.worker.calendar),
                t.isoformat(),
            )
            self.assertEqual(
                live.next_poll(
                    t.replace(second=0) - timedelta(seconds=1), self.worker.calendar
                ),
                t.isoformat(),
            )
        t = at("09:31").replace(second=8)
        with patch.object(live_feed, "fetch", return_value=quotes(t)) as fetch:
            for when in [t - timedelta(seconds=1), t, t.replace(second=12)]:
                self.clock.return_value = when
                self.worker.poll(when)
                self.assertEqual(fetch.call_count, int(when >= t))

    def test_poll_once_per_minute(self):
        with patch.object(
            live_feed, "fetch", side_effect=lambda codes: quotes(ledger.now())
        ) as fetch:
            for now in [
                at("09:29"),
                at("09:30"),
                at("09:30"),
                at("09:31"),
                at("12:30"),
                at("15:01"),
                at("10:10", "2026-12-19"),
            ]:
                self.clock.return_value = now
                self.worker.poll(now)
            self.assertEqual(fetch.call_count, 2)
            self.post.assert_not_called()
            self.assertFalse(self.state()["history"])
        self.assertTrue(
            live.next_poll(at("11:30"), self.worker.calendar).startswith(D + "T13:00")
        )
        self.assertTrue(
            live.next_poll(at("15:00"), self.worker.calendar).startswith(
                NEXT + "T09:30"
            )
        )

    def test_restart_and_t_plus_one(self):
        self.decide(at("09:30"))
        s = self.state()
        self.assertEqual(len(s["history"]), 10)
        self.assertTrue(all(not o["day"] for o in s["history"]))
        self.assertFalse(self.tick(at("09:30")))
        ledger.initialize("live")
        self.tick(at("09:31"), 1005, 2000)
        s = self.state()
        self.assertEqual(len(s["history"]), 10)
        self.assertTrue(all(o["price"] == 1005 for o in s["history"]))
        self.tick(at("09:32"), 1020, 3000)
        self.assertEqual(len(self.state()["history"]), 10)
        self.decide(at("09:40"), "SELL", volume=3100)
        self.tick(at("09:41"), 1020, 4000)
        self.assertEqual(
            sum("T+1" in r.get("error", "") for r in self.state()["history"]), 10
        )
        self.decide(at("09:30", NEXT), "SELL")
        self.tick(at("09:31", NEXT), 1018, 2000)
        s = self.state()
        self.assertEqual(len(s["history"]), 30)
        for a in s["days"][-1]["accounts"].values():
            self.assertEqual(a["positions"], {})
            self.assertGreater(a["cash"], 10000000)
        self.assertIsNone(s["live"]["ai"]["reserved"])

    def test_no_cost_block_across_days_and_restart(self):
        (ledger.DATA / "observe_day.txt").write_text(D, encoding="utf8")
        with patch.object(ai, "ACTIVE", self.enabled):
            # Legacy nominal charges and observation dates cannot gate requests.
            self.assertTrue(ai.reserve("DeepSeek", at("09:00"), fen=1001, probe=True))
            snap = self.decide(at("09:30"), side=None)
            ledger.initialize("live")
            self.decide(at("09:30"), snapshot=snap)
            self.decide(at("09:32"), side=None)
            self.assertEqual(self.post.call_count, 2)
            self.assertEqual(
                [
                    call.kwargs["json"]["reasoning_effort"]
                    for call in self.post.call_args_list
                ],
                ["high", "high"],
            )
            self.assertTrue(ai.reserve("DeepSeek", at("18:00"), review_day=D))
            status = self.state()["live"]["ai"]
            self.assertIsNone(status["limit"])
            self.assertIsNone(status["reserved"])
            usage = status["daily_costs"][D]
            self.assertEqual(usage["cost_units"], 560000)
            self.assertEqual(usage["unmetered"], 2)
            self.assertEqual(usage["cache_unknown"], 2)
            self.assertEqual(usage["calls"], 4)
            self.clock.return_value = at("00:00", NEXT)
            self.assertTrue(ai.reserve("DeepSeek", at("09:30", NEXT), fen=1001))
            status = self.state()["live"]["ai"]
            self.assertIsNone(status["limit"])
            self.assertEqual(status["daily_costs"][NEXT]["calls"], 1)
            self.assertEqual(status["daily_costs"][D], usage)

    def test_peak_cached_and_reasoning_cost(self):
        raw = {
            "prompt_tokens": 1000,
            "completion_tokens": 100,
            "prompt_cache_hit_tokens": 500,
            "completion_tokens_details": {"reasoning_tokens": 90},
        }
        for t, multiple in [
            ("09:30", 2),
            ("12:00", 1),
            ("13:59", 1),
            ("14:00", 2),
            ("18:00", 1),
        ]:
            self.assertEqual(
                ai.costs.metered_usage(raw, at(t))["cost_units"], 91000 * multiple
            )
        self.assertFalse(ai.costs.peak(at("10:00"), {D: False}))
        self.assertFalse(ai.costs.peak(at("10:00", "2026-12-19"), {}))
        self.key.return_value = "mocked-key"
        self.post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]),
            json={"usage": raw, "choices": [{"finish_reason": "length"}]},
        )
        t = at("09:30")
        asyncio.run(ai.ask("DeepSeek", "mocked-key", self.tick(t), t))
        daily = self.state()["live"]["ai"]["daily_costs"][D]
        self.assertEqual(daily["cost_units"], 182000)
        self.assertEqual(daily["prompt_cache_hit_tokens"], 500)
        self.assertEqual(daily["reasoning_tokens"], 90)
        self.assertEqual(daily["completion_tokens"], 100)
        self.assertEqual(daily["phases"]["全池选股"]["cost_units"], 182000)
        self.assertEqual(daily["cache_unknown"], 0)

    def test_restart_and_duplicate(self):
        t = at("09:30")
        snap = self.decide(t, side=None)
        ledger.initialize("live")
        self.decide(t, snapshot=snap)
        self.assertEqual(self.post.call_count, 2)
        s = self.state()
        self.assertEqual(len(s["history"]), 0)
        self.assertTrue(all(r["status"] == "观望" for r in s["live"]["ai"]["log"]))
        self.assertNotIn("mocked-key", json.dumps(s))
        self.assertIsNone(s["live"]["ai"]["reserved"])
        self.decide(at("09:40"))
        self.assertEqual(self.post.call_count, 4)
        with ledger.database("live", True) as db:
            for table in ("ai_calls", "ai_answers"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM " + table)

    def test_cadence(self):
        times = [at("00:00") + timedelta(minutes=i) for i in range(1440)]
        steps = [t for t in times if ai.due(t)]
        self.assertEqual(len(steps), 118)
        self.assertEqual(sum(t.minute % 10 == 0 for t in steps), 24)
        self.key.return_value = "mocked-key"
        for t in (
            at("09:31").replace(second=50),
            at("09:40").replace(second=40),
            at("11:30"),
            at("14:56"),
            at("15:00"),
        ):
            snap = self.tick(t)
            asyncio.run(ai.decide(snap, t))
        self.post.assert_not_called()

    def test_minute_cycle_uses_prior_watch_and_price(self):
        with patch.object(ai, "ACTIVE", self.enabled):
            self.decide(at("09:30"), side=None, codes=[CODE])
            self.tick(at("09:31"), 1000, 1000)
            first = self.tick(at("09:32"), 1010, 2000)
            asyncio.run(ai.decide(first, at("09:32")))
            self.assertEqual(self.post.call_count, 2)
            call = self.post.call_args.kwargs["json"]
            self.assertEqual(call["reasoning_effort"], "high")
            self.assertEqual(call["thinking"], {"type": "enabled"})
            self.assertEqual(
                json.loads(call["messages"][1]["content"])["quotes"],
                [[CODE, 1010, 1000, 1000, 2000, 1400]],
            )
            ledger.initialize("live")
            self.decide(at("09:34"), codes=[CODE], volume=2100)
            self.tick(at("09:35"), 1003, 3000)
            s = self.state()
            self.assertEqual(len(s["history"]), 1)
            self.assertEqual(s["history"][0]["price"], 1003)
            self.assertIsNone(s["live"]["ai"]["reserved"])
            self.assertEqual(
                [r["usage"]["phase"] for r in s["live"]["ai"]["log"]],
                ["分钟决策", "分钟决策", "全池选股"],
            )

    def test_all_minutes_keep_full_pool_cadence_even_on_timeout(self):
        self.key.return_value = "mocked-key"
        self.post.side_effect = httpx.ReadTimeout("timeout")
        with (
            patch.object(ai, "ACTIVE", self.enabled),
            patch.object(ai.httpx, "AsyncClient") as client,
        ):
            client.return_value.__aenter__.return_value.post = self.post
            for i in range(330):
                t = at("09:30") + timedelta(minutes=i)
                if ai.due(t):
                    snap = self.tick(t)
                    asyncio.run(ai.decide(snap, t))
        self.assertEqual(self.post.call_count, 118)
        status = self.state()["live"]["ai"]
        self.assertIsNone(status["limit"])
        self.assertEqual(status["daily_costs"][D]["unmetered"], 118)
        self.assertEqual(status["daily_costs"][D]["phases"]["全池选股"]["calls"], 24)

    def test_request_bound_and_isolation(self):
        snap = self.tick(at("09:30"))
        snap["accounts"]["GPT"]["cash"] = 500000
        snap["accounts"]["GPT"]["positions"] = {CODE: {"qty": 500, "cost": 460000}}
        snap["books"]["GPT"]["available"] = {CODE: 300}
        body, _ = ai.payload("DeepSeek", snap)
        info = json.loads(body["messages"][1]["content"])
        self.assertEqual(info["cash"], 10000000)
        self.assertEqual(info["positions"], [])
        self.assertNotIn("max_tokens", body)
        body, _ = ai.payload("GPT", snap)
        self.assertEqual(body["max_completion_tokens"], ai.GPT_OUTPUT)
        self.assertEqual(
            json.loads(body["messages"][1]["content"])["positions"],
            [[CODE, 500, 300, 460000]],
        )
        snap["quotes"][CODE]["name"] = "x" * ai.MAX_INPUT
        self.decide(at("09:30"), snapshot=snap)
        self.post.assert_not_called()
        self.assertIsNone(self.state()["live"]["ai"]["reserved"])

    def test_late_answer(self):
        t = at("09:30")
        snap = self.tick(t)
        complete = ai.complete

        async def delayed_response(*args):
            result = await complete(*args)
            await asyncio.sleep(0)
            self.clock.return_value = at("09:31")
            return result

        with patch.object(ai, "complete", side_effect=delayed_response):
            self.decide(t, snapshot=snap)
        self.assertEqual(self.post.call_count, 2)
        self.assertFalse(self.state()["history"])
        self.assertTrue(
            all(
                e["status"] == "跨分钟回复已失效"
                for e in self.state()["live"]["ai"]["log"]
            )
        )

    def test_failure_preserves_call_id(self):
        t = at("09:30")
        snap = self.tick(t)
        self.key.return_value = "mocked-key"
        self.post.side_effect = [
            httpx.ReadTimeout("timeout"),
            httpx.Response(
                200, request=httpx.Request("POST", "https://example.org"), json={}
            ),
        ]
        asyncio.run(ai.decide(snap, t))
        asyncio.run(ai.decide(snap, t))
        s = self.state()
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(s["history"], [])
        self.assertIsNone(s["live"]["ai"]["reserved"])
        self.assertEqual(
            {r["status"] for r in s["live"]["ai"]["log"]},
            {"超时或网络错误", "回复无效或截断"},
        )

    def test_gap_expiry_no_backfill(self):
        self.decide(at("09:30"))
        self.clock.return_value = at("09:32")
        self.assertTrue(all("error" in r for r in self.state()["history"]))
        self.tick(at("09:32"), 1001, 2000)
        self.assertTrue(all("error" in r for r in self.state()["history"]))
        self.assertFalse(self.tick(at("09:31")))
        self.assertEqual(self.state()["days"][-1]["accounts"]["GPT"]["cash"], 10000000)

    def test_quote_freshness(self):
        t = at("09:30")
        for delta in (-80, 20):
            with self.assertRaises(ValueError):
                live.capture(t, quotes(t + timedelta(seconds=delta)))
        with self.assertRaises(ValueError):
            live.capture(t, {})
        self.assertEqual(self.state()["live"]["count"], 0)
        self.decide(t)
        self.tick(at("09:31"))
        self.assertTrue(all("error" in r for r in self.state()["history"]))

    def test_block_st_and_halt(self):
        t = at("09:30")
        q = quotes(t)
        q[CODE]["st"] = True
        q[feeds.CODES[1]]["halted"] = True
        snap = live.capture(t, q)
        _body, allowed = ai.payload("GPT", snap)
        self.assertEqual(allowed, set(feeds.CODES[2:]))
        self.decide(t, snapshot=snap)
        self.assertEqual(self.state()["history"], [])
        self.assertTrue(
            all(
                r["status"] == "回复无效或截断"
                for r in self.state()["live"]["ai"]["log"]
            )
        )

    def test_review_after_close_and_carry_forward(self):
        with patch.object(ai, "ACTIVE", self.enabled):
            self.decide(at("09:30"), codes=[CODE])
            self.tick(at("09:31"), 1000, 2000)
            self.decide(at("09:40"), "SELL", codes=[CODE], intent="止损", volume=2100)
            self.tick(at("09:41"), 990, 3000)
            self.worker.pool.update(asof=D, updated=D, closed={})
            self.worker.calendar["2026-12-15"] = True
            self.clock.return_value = at("17:59")
            review.pending("2026-12-15")
            self.assertEqual(self.state()["live"]["reviews"], [])
            self.clock.return_value = at("18:00")
            analysis = {
                "summary": "净值上涨",
                "execution": "T+1 拒单",
                "risk": "持仓波动",
                "next_session": "复核昨日持仓",
            }
            self.post.side_effect = None
            self.post.return_value = httpx.Response(
                200,
                request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]),
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": ledger.encode(analysis)},
                        }
                    ],
                    "usage": {"prompt_tokens": 1200, "completion_tokens": 500},
                },
            )
            daily = {"day": D, "level": 6060, "quotes": quotes(at("15:00"), 1010)}
            with patch.object(live.market, "public_market", return_value=daily):
                self.worker.maintenance(ledger.now())
                ledger.initialize("live")
                self.worker.maintenance(ledger.now())
            self.assertEqual(self.post.call_count, 3)
            review_body = self.post.call_args.kwargs["json"]
            self.assertEqual(review_body["thinking"], {"type": "enabled"})
            self.assertEqual(review_body["reasoning_effort"], "high")
            sent = json.loads(review_body["messages"][1]["content"])
            self.assertEqual(sent["orders"][0]["strategy"]["horizon"], "两日")
            self.assertIn("T+1", sent["orders"][1]["error"])
            s = self.state()
            self.assertEqual(len(s["history"]), 2)
            self.assertEqual(len(s["live"]["reviews"]), 1)
            rec = s["live"]["reviews"][0]
            self.assertEqual(rec["analysis"], analysis)
            stats = rec["stats"]
            self.assertEqual(stats["fees"], 501)
            self.assertEqual(stats["pnl"], 499)
            self.assertEqual(stats["benchmark"], 1)
            self.assertEqual(stats["buys"], 1)
            self.assertEqual(stats["rejected"], 1)
            self.assertIsNone(ai.previous_note(at("15:00").isoformat()))
            self.decide(at("09:30", NEXT), side=None)
            request = json.loads(
                self.post.call_args.kwargs["json"]["messages"][1]["content"]
            )
            self.assertEqual(
                request["previous_review"], {"day": D, "next_session": "复核昨日持仓"}
            )
            with (
                ledger.database("live", True) as db,
                self.assertRaises(sqlite3.IntegrityError),
            ):
                db.execute("DELETE FROM reviews")

    def test_weekend_skips_even_pending_weekday_until_monday(self):
        live.close_day({"day": D, "level": 6000, "quotes": quotes(at("15:00"))})
        self.worker.pool.update(asof=D, updated=D, closed={})
        self.worker.calendar = {D: True, "2026-12-19": False, "2026-12-20": False}
        for day in ["2026-12-19", "2026-12-20"]:
            self.clock.return_value = at("18:10", day)
            with patch.object(review, "pending") as pending:
                self.worker.maintenance(ledger.now())
                pending.assert_not_called()
            review.pending(day)
            self.assertFalse(self.state()["live"]["reviews"])
        self.post.assert_not_called()
        self.clock.return_value = at("09:00", "2026-12-21")
        review.pending("2026-12-20")
        self.assertEqual(self.state()["live"]["reviews"][0]["day"], D)

    def test_review_no_trade_timeout_once(self):
        with patch.object(ai, "ACTIVE", self.enabled):
            self.decide(at("09:30"), side=None)
        live.close_day({"day": D, "level": 5940, "quotes": quotes(at("15:00"))})
        self.post.side_effect = httpx.ReadTimeout("timeout")
        self.clock.return_value = at("18:10")
        review.pending(D)
        review.pending(D)
        self.assertNotIn("max_tokens", self.post.call_args.kwargs["json"])
        self.assertEqual(self.post.call_count, 2)
        s = self.state()["live"]
        self.assertIsNone(s["ai"]["reserved"])
        self.assertIsNone(s["reviews"][0]["analysis"])
        self.assertEqual(s["reviews"][0]["stats"]["holds"], 1)
        self.assertEqual(s["reviews"][0]["stats"]["excess"], 1)
        self.assertIsNone(ai.previous_note(at("09:30", NEXT).isoformat()))

    def test_review_ignores_probes_and_baseline(self):
        self.key.return_value = "mocked-key"
        review.pending(D)
        self.assertFalse(self.state()["live"]["reviews"])
        live.close_day({"day": D, "level": 6000, "quotes": quotes(at("15:00"))})
        self.clock.return_value = at("18:10")
        review.pending(D)
        self.post.assert_not_called()
        self.assertEqual(self.state()["live"]["reviews"][0]["stats"]["decisions"], 0)

    def test_settle_no_duplicate(self):
        self.decide(at("09:30"))
        self.tick(at("09:31"), 1000, 2000)
        daily = {"day": D, "level": 6011, "quotes": quotes(at("15:00"), 1010)}
        live.close_day(daily)
        live.close_day(daily)
        s = self.state()
        self.assertEqual(len(s["days"]), 2)
        self.assertGreater(s["days"][-1]["accounts"]["GPT"]["equity"], 10000000)
        with (
            ledger.database("live", True) as db,
            self.assertRaises(sqlite3.IntegrityError),
        ):
            db.execute("DELETE FROM ticks")

    def test_no_order_at_lunch_or_auction(self):
        for t in ("11:30", "14:57", "15:00"):
            self.tick(at(t))
        self.assertEqual(self.state()["history"], [])

    def test_screen_300_cap_and_t_plus_one(self):
        t = at("09:30")
        stocks = {
            str(600000 + i): live_feed.quote(
                str(600000 + i), f"测试{i}", (960 + i % 80) / 100, 10, 5000 + i, t
            )
            for i in range(300)
        }
        self.worker.pool = {"names": {c: q["name"] for c, q in stocks.items()}}
        snap = live.capture(t, stocks, 300)
        self.decide(t, snapshot=snap, codes=stocks)
        for call in self.post.call_args_list:
            payload = json.loads(call.kwargs["json"]["messages"][1]["content"])
            self.assertEqual(len(payload["quotes"]), 300)
        s = self.state()
        self.assertEqual(len(s["history"]), 16)
        self.assertEqual(len(s["live"]["quotes"]), 300)
        a, b = s["live"]["watch"].values()
        self.assertEqual(len(a), 30)
        self.assertTrue(set(a).isdisjoint(b))
        t = at("09:31")
        for q in stocks.values():
            q.update(time=t.isoformat(), volume=q["volume"] + 500)
        live.capture(t, stocks, 300)
        s = self.state()
        self.assertEqual(len(s["history"]), 16)
        for model, account in s["days"][-1]["accounts"].items():
            self.assertEqual(len(account["positions"]), 8)
            self.assertTrue(
                set(account["positions"]).issubset(s["live"]["watch"][model])
            )
            self.assertGreater(account["cash"], 3000000)

        t = at("09:40")
        for q in stocks.values():
            q.update(time=t.isoformat())
        snap = live.capture(t, stocks, 300)
        self.decide(t, snapshot=snap, codes=["600100"])
        t = at("09:41")
        for q in stocks.values():
            q.update(time=t.isoformat(), volume=q["volume"] + 50)
        live.capture(t, stocks, 300)
        self.assertEqual(
            sum("8 只" in r.get("error", "") for r in self.state()["history"]), 2
        )

    def test_partial_coverage(self):
        t = at("09:30")
        universe = {
            str(600000 + i): live_feed.quote(str(600000 + i), "股票", 10, 10, 5000, t)
            for i in range(300)
        }
        universe["600001"]["time"] = at("09:25").isoformat()
        self.assertEqual(len(live.check_quotes(t, universe, 300)), 299)
        with self.assertRaises(ValueError):
            live.check_quotes(t, dict(list(universe.items())[:250]), 300)

    def test_batch_100(self):
        with (
            patch.object(
                live_feed,
                "tencent",
                side_effect=lambda client, codes: dict.fromkeys(codes, True),
            ) as request,
            patch.object(live_feed, "SOURCE", "腾讯公开行情"),
        ):
            result = live_feed.fetch([str(600000 + i) for i in range(300)])
        self.assertEqual(len(result), 300)
        self.assertEqual([len(c.args[1]) for c in request.call_args_list], [100] * 3)
