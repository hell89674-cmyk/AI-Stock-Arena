import asyncio
import json
import random
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from arena import ai, candles, ledger, live, live_feed, technical
from arena.candles import Bar

DAY = "2026-12-16"
PRIOR = "2026-12-15"
CODE = "000001"


def at(hm):
    return datetime.fromisoformat(DAY + "T" + hm + ":12+08:00")


def bar(slot, price=1000, vol=100):
    return Bar(
        DAY + " " + candles.clock(slot),
        price,
        price + 1,
        price - 1,
        price,
        vol,
        price * vol,
    )


class Technical(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        candles.initialize()

    def test_auction_lunch_and_missing_minutes(self):
        rows = [bar(i, 1000 + i) for i in candles.SLOTS.values()]
        for width in (5, 15, 30, 60):
            out = technical.aggregate(rows, str(width), at("15:00"))
            self.assertEqual(len(out), 240 // width)
            self.assertEqual(out[-1].volume, (width - 2) * 100)
            self.assertEqual(out[-1].end, DAY + " 15:00")
            self.assertEqual(out[120 // width - 1].end, DAY + " 11:30")
            self.assertEqual(out[120 // width].open, 1121)
            self.assertEqual(out[0][1:5], (1001, 1001 + width, 1000, 1000 + width))
            self.assertEqual(
                technical.aggregate(rows[:-1], str(width), at("14:57")), out[:-1]
            )
            self.assertEqual(
                technical.aggregate(rows[1:], str(width), at("15:00")), out[1:]
            )

    def test_closed_weeks_only(self):
        rows = [
            bar(i)._replace(end="2026-12-" + d + " 15:00")
            for i, d in enumerate(["07", "08", "09", "10", "11", "14", "15"], 1)
        ]
        self.assertEqual(
            technical.aggregate(rows, "week", at("09:35")), [technical.merge(rows[:5])]
        )

    def test_sina_jsonp_and_unfinished_candle(self):
        raw = {
            "day": DAY + " 09:31:00",
            "open": "10",
            "close": "10.00",
            "low": "9.99",
            "high": "10.01",
            "volume": "100",
            "amount": "1000.00",
        }
        response = (
            "/*sina*/=("
            + json.dumps(
                [raw, raw | {"high": "9.90"}, raw | {"day": DAY + " 09:32:00"}]
            )
            + ");"
        )
        self.assertEqual(candles.parse(response, 1, at("09:31").replace(second=1)), [])
        self.assertEqual(candles.parse(response, 1, at("09:31")), [bar(1)])
        daily = "=(" + json.dumps([raw | {"day": DAY}]) + ");"
        self.assertEqual(candles.parse(daily, 240, at("14:55")), [])

        async def load():
            def handler(request):
                self.assertEqual(request.url.params["symbol"], "sz000001")
                return httpx.Response(200, text=response)

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                await candles.download(client, CODE, 1, 12)

        with patch.object(ledger, "now", return_value=at("09:31")):
            asyncio.run(load())
        self.assertEqual(
            technical.chart(CODE, "1", at("09:31"))["bars"][0]["volume"], 100
        )

    def test_no_lookahead_or_retroactive_insert(self):
        stamp = at("09:45")
        rows = [bar(i) for i in range(1, 16)]
        candles.store(CODE, 1, rows[1:], stamp)
        before = technical.factors([CODE], stamp)
        chart = technical.chart(CODE, "5", stamp)
        candles.store(CODE, 1, [bar(16, 9000)], stamp)
        candles.store(CODE, 1, [bar(1), bar(15, 1)], stamp + timedelta(seconds=5))
        self.assertEqual(technical.factors([CODE], stamp), before)
        self.assertEqual(technical.chart(CODE, "5", stamp), chart)
        self.assertEqual(before[CODE], [0, 0, None, 100, None, None])
        self.assertEqual(technical.factors([CODE], at("09:46"))[CODE][1], 80000)
        self.assertEqual(
            technical.chart(CODE, "5", at("09:46"))["bars"][-1]["close"], 1000
        )
        stale = set()
        self.assertFalse(technical.factors([CODE, "600000"], at("09:52"), stale=stale))
        self.assertEqual(stale, {CODE})

    def test_volume_vwap_and_ma20(self):
        rows = [
            bar(i, 1000 if i <= 10 else 1100, 100 if i <= 10 else 200)
            for i in range(1, 16)
        ]
        self.assertEqual(
            technical.summary(rows, [bar(1)] * 20, 17), [2, 0, 1000, 200, 476, 1000]
        )
        flat = [bar(i, vol=0) for i in range(1, 11)]
        self.assertEqual(
            technical.summary(flat, [], 10), [0, 0, None, None, None, None]
        )
        self.assertIsNone(technical.summary(rows, [], 14))
        self.assertIsNone(technical.summary(rows, [], 21))
        self.assertIsNone(technical.summary(rows[1:], [], 15)[4])

    def test_indicators(self):
        data = technical.indicators([bar(i, 1000 + i) for i in range(1, 61)])
        self.assertIsNone(data[18]["ma20"])
        self.assertIsNone(data[13]["rsi"])
        self.assertEqual(data[-1]["ma60"], 1030.5)
        self.assertEqual(data[-1]["ma20"], 1050.5)
        self.assertEqual(data[-1]["rsi"], 100)
        self.assertEqual(data[-1]["atr"], 2)
        self.assertAlmostEqual(sum(data[-1]["boll"]), 2101)
        self.assertAlmostEqual(data[-1]["kdj"][0], 90, places=5)
        dif, dea, hist = data[-1]["macd"]
        self.assertAlmostEqual(hist, 2 * (dif - dea))

    def test_focus_and_round_robin(self):
        cal = {DAY: True, PRIOR: True}
        pool = [str(600000 + i) for i in range(10)]
        seen = set()
        for i in range(5):
            jobs = candles.jobs_for(pool, {CODE}, cal, at("10:0" + str(i)))
            self.assertEqual(jobs[0], (CODE, 1, 1200))
            normal = {c for c, p, _ in jobs if p == 1 and c != CODE}
            self.assertEqual(len(normal), 2)
            seen.update(normal)
        self.assertEqual(seen, set(pool))
        yesterday = bar(240)._replace(end=PRIOR + " 15:00")
        for scale in [1, 240]:
            candles.store(CODE, scale, [yesterday], at("09:00"))
        self.assertEqual(candles.jobs_for([CODE], set(), cal, at("09:29")), [])
        self.assertEqual(
            candles.jobs_for([CODE], {CODE}, cal, at("09:31")), [(CODE, 1, 12)]
        )

    def test_full_and_minute_payload_preserve_holdings(self):
        codes = [str(600000 + i) for i in range(300)]
        account = {
            "positions": {c: {"qty": 100, "cost": 100000} for c in codes[-8:]},
            "cash": 9200000,
            "equity": 10000000,
        }
        q = live_feed.quote(CODE, "测试股份", 10, 10, 1000000, at("10:00"))
        s = {
            "stamp": at("10:00").isoformat(),
            "accounts": {"DeepSeek": account},
            "books": {"DeepSeek": {"available": {}}},
            "quotes": dict.fromkeys(codes, q),
            "factors": {key: [2, -33, 12, 130, -30, 80] for key in codes},
        }
        history = {
            c: {
                "buys": [["09:50", 100, 1000, "建仓", "测" * 60, ["计" * 32] * 4]],
                "t_net": 0,
            }
            for c in codes[-8:]
        }
        for context, cap, margin, n in [
            (None, ai.MAX_INPUT, 2048, 300),
            ((codes[-46:], {}), ai.MINUTE_INPUT, 512, 46),
        ]:
            body, allowed = ai.payload(
                "DeepSeek",
                s,
                context,
                history,
                {"next_session": "测" * 160},
                tools=True,
            )
            self.assertLessEqual(
                sum(len(m["content"].encode()) for m in body["messages"])
                + margin
                + len(ai.kline.encode(body["tools"]).encode()),
                cap,
            )
            data = json.loads(body["messages"][1]["content"])
            self.assertEqual(len(allowed), n)
            self.assertEqual(set(data["memory"]), set(history))
            self.assertEqual(set(data["持仓核算"]), set(history))
            self.assertTrue(all(r[5] == 0 for r in data["quotes"][:-8]))
            self.assertNotIn("max_tokens", body)
            self.assertIn("VWAP", body["messages"][0]["content"])
            self.assertTrue(
                all(
                    r[6:] == [2, "5m-0.33%", "15m+0.12%", "1.30x放量", -0.3, 0.8]
                    for r in data["quotes"][-8:]
                )
            )
        s["factors"] = {
            key: [5, -10000, 12000, 999999999, -10000, 34000] for key in codes
        }
        body, _ = ai.payload("DeepSeek", s, None, history)
        rows = json.loads(body["messages"][1]["content"])["quotes"]
        self.assertEqual(len(rows), 300)
        self.assertEqual(len(rows[-1]), 12)
        self.assertEqual(len({len(row) for row in rows[:-8]}), 1)
        self.assertGreaterEqual(len(rows[0]), 9)

    def test_pool_features_follow_quotes_not_symbols_or_iteration_order(self):
        a, b = "000768", "600000"
        codes = [a, b] + [str(600001 + i) for i in range(298)]
        t = at("10:00")
        quotes = {
            c: live_feed.quote(c, f"样本{i}", (965 + i % 70) / 100, 10, 1000000 + i, t)
            for i, c in enumerate(codes)
        }
        factors = {c: [1, i - 33, 220, 78, -95, 200] for i, c in enumerate(codes)}
        factors[a] = [0, -33, None, 0, None, None]
        factors[b] = [2, 209, None, 78, -95, None]
        s = {
            "stamp": t.isoformat(),
            "accounts": {
                "DeepSeek": {"positions": {}, "cash": 10000000, "equity": 10000000}
            },
            "books": {"DeepSeek": {"available": {}}},
            "quotes": quotes,
            "factors": factors,
        }

        def screen():
            body, allowed = ai.payload("DeepSeek", s, tools=True)
            rows = json.loads(body["messages"][1]["content"])["quotes"]
            self.assertEqual(allowed, set(codes))
            self.assertEqual(len(rows), 300)
            return {r[0]: r[1:] for r in rows}

        original = screen()
        self.assertEqual(original[a][5:], [0, -0.33, 0, None])
        self.assertEqual(original[b][5:], [2, 2.09, 0.78, -0.95])
        self.assertTrue(all(len(r) == 9 for r in original.values()))
        shuffled = codes.copy()
        random.Random(7).shuffle(shuffled)
        s["quotes"] = {c: quotes[c] for c in shuffled}
        self.assertEqual(screen(), original)
        for d in (s["quotes"], s["factors"], original):
            d[a], d[b] = d[b], d[a]
        self.assertEqual(screen(), original)

    def test_pool_uniform_degradation_and_latest_plans_under_pressure(self):
        codes = [str(600000 + i) for i in range(300)]
        t = at("10:00")
        q = live_feed.quote(CODE, "测试股票", 10, 10, 1000000, t)
        held = {c: {"qty": 100, "cost": 100000} for c in codes[-8:]}
        s = {
            "stamp": t.isoformat(),
            "accounts": {
                "DeepSeek": {"positions": held, "cash": 9200000, "equity": 10000000}
            },
            "books": {"DeepSeek": {"available": {}}},
            "quotes": dict.fromkeys(codes, q),
            "factors": {c: [1, 0, -10, 109, -30, 100] for c in codes},
        }
        latest = ["09:45", 100, 1000, "建仓", "测" * 60, ["计" * 32] * 4]
        history = {c: {"buys": [latest], "t_net": 0} for c in held}
        body, _ = ai.payload("DeepSeek", s, history=history, tools=True)
        base = ai.input_bytes(
            body["messages"][0]["content"],
            body["messages"][1]["content"],
            body["tools"],
        )
        original = json.loads(body["messages"][1]["content"])["quotes"]
        for item in history.values():
            item["buys"] = [["09:30", 100, 999, "加仓", "旧" * 60]] * 50 + [latest]
        for cap in [ai.MAX_INPUT, base + 2048 - 100, base + 2048 - 1700]:
            with patch.object(ai, "MAX_INPUT", cap):
                body, _ = ai.payload("DeepSeek", s, history=history, tools=True)
            system, user = [m["content"] for m in body["messages"]]
            data = json.loads(user)
            rows = data["quotes"]
            self.assertLessEqual(
                ai.input_bytes(system, user, body.get("tools")) + 2048, cap
            )
            self.assertEqual([r[:6] for r in rows], [r[:6] for r in original])
            self.assertEqual(rows[-8:], original[-8:])
            self.assertEqual(
                {len(r) for r in rows[:-8]}, {10 if cap == ai.MAX_INPUT else 9}
            )
            for c in held:
                self.assertEqual(data["memory"][c]["buys"][-1], latest)
            audit = ai.pool_coverage(s, rows)
            self.assertEqual(audit["vwap_omitted"], 0 if cap == ai.MAX_INPUT else 292)
        self.assertNotIn("tools", body)
        with (
            patch.object(ai, "MAX_INPUT", 20000),
            self.assertRaisesRegex(ValueError, "统一指标"),
        ):
            ai.payload("DeepSeek", s, history=history, tools=True)

    def test_live_snapshot_and_decision_audit(self):
        ledger.initialize("live")
        stamp = at("09:40")
        qs = {
            c: live_feed.quote(c, c, 10, 10, 1000, stamp)
            for c in (CODE, "600000", "600001")
        }
        live.close_day({"day": PRIOR, "level": 6000, "quotes": qs})
        candles.store(CODE, 1, [bar(i) for i in range(1, 11)], stamp)
        candles.store("600000", 1, [bar(4)], stamp)
        snapshot = live.capture(stamp, qs)
        with (
            patch.object(ledger, "now", return_value=stamp),
            patch.object(ai, "complete", return_value=({}, "测试")) as call,
        ):
            asyncio.run(ai.ask("DeepSeek", "mock", snapshot, stamp))
        payload = json.loads(call.call_args.args[2]["messages"][1]["content"])
        self.assertEqual(payload["quotes"][0][6:], [0, 0, 1, 0])
        self.assertEqual([r[6:] for r in payload["quotes"][1:]], [[None] * 4] * 2)
        with ledger.database("live") as db:
            self.assertEqual(live.last_snapshot(db)["factors"], snapshot["factors"])
            usage = json.loads(db.execute("SELECT usage FROM ai_answers").fetchone()[0])
            self.assertEqual(usage["technical_codes"], [CODE])
            self.assertEqual(usage["quote_count"], 3)
            audit = usage["pool_coverage"]
            self.assertEqual(
                (audit["missing"], audit["stale"], audit["ratio"]), (1, 1, 1)
            )
            self.assertEqual(
                audit["request_bytes"],
                len(ai.kline.encode(call.call_args.args[2]).encode()),
            )
