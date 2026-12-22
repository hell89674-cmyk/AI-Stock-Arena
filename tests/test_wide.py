import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from arena import (
    ai,
    candles,
    ledger,
    live,
    live_feed,
    market_tools,
    sentiment,
    universe,
    wide,
)
from arena.engine import INITIAL

A, B, C = "600036", "000001", "920001"
DAY = "2026-12-16"


def at(hm, day=16):
    return datetime(2026, 12, day, *map(int, hm.split(":")), 7, tzinfo=ledger.CN)


class MarketView(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        wide.initialize()
        self.roster = {
            "day": DAY,
            "seen": at("09:29").isoformat(),
            "codes": sorted([A, B, C]),
            "counts": {"sh": 1, "star": 0, "sz": 1, "bj": 1},
            "bj_groups": {C: "银行"},
        }
        self.industry = {
            "seen": at("09:29").isoformat(),
            "effective": DAY,
            "groups": {A: "J66银行"},
        }

    def tick(self, t, price=10, amount=100, closing=False, missing=None):
        qs = {
            c: live_feed.quote(c, c, price if c != C else 10, 10, 100, t)
            for c in self.roster["codes"]
            if c != missing
        }
        for q in qs.values():
            q["amount_yuan"] = amount
        qs[C].update(upper=1300, close=1300)
        s = {
            "stamp": t.isoformat(),
            "quotes": qs,
            "source": wide.SOURCE,
            "closing": closing,
        }
        self.assertTrue(
            wide.store(s, self.roster, self.industry, DAY if t.day == 17 else None)
        )
        return s

    def test_exchange_fields(self):
        fields = ["0"] * 50
        fields[1:7] = ["北交样本", C, "13", "10", "10", "100"]
        fields[30] = "20261216101501"
        fields[47:49] = ["13", "7"]
        fields[9:11] = ["13", "7"]

        def respond(request):
            self.assertIn("q=bj920001", str(request.url))
            return httpx.Response(
                200,
                content=('v_bj920001="' + "~".join(fields) + '~";').encode("gb18030"),
            )

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            q = live_feed.tencent(client, [C], observation=True)[C]
        self.assertEqual(
            (q["upper"], q["volume"], q["book"]["bids"][0]), (1300, 10000, [1300, 7])
        )
        fields[3], fields[47] = "11", ""
        q = live_feed.observation_quote(C, fields)
        self.assertIsNone(q["upper"])
        s = {"stamp": at("10:15").isoformat(), "quotes": {C: q}}
        self.assertEqual(sentiment.observe(s, [C], {})["events"], {})

    def test_roster_effective_time(self):
        row = lambda code: {"证券代码": code, "上市日期": DAY}
        frames = {
            "sh": [row(A)],
            "star": [row("688001")],
            "bj": [row(C), dict(row("920002"), 上市日期="2026-12-17")],
            "sz": [{"A股代码": "1", "A股上市日期": DAY}],
        }
        with (
            patch.object(ledger, "now", return_value=at("09:30")),
            patch.object(live_feed, "load_pool", return_value={"names": {A: "test"}}),
        ):
            roster = universe.update(frames)
            self.assertEqual(roster["codes"], sorted([A, B, C, "688001"]))
            frames["sh"].append(row(A))
            with self.assertRaises(ValueError):
                universe.update(frames)
            self.assertEqual(universe.load(), roster)
        self.assertFalse(
            wide.store(
                {"stamp": at("09:29").isoformat(), "quotes": {A: {}}}, roster, {}, None
            )
        )

    def test_reception_time(self):
        t = at("15:00")
        quotes = {
            c: {"time": (t + timedelta(seconds=d)).isoformat()}
            for c, d in zip([A, B, C], [0, -8, 1])
        }
        self.assertEqual(list(wide.filter_quotes(quotes, t)), [A])
        self.assertEqual(list(wide.filter_quotes(quotes, at("18:00"), True)), [A, C])
        self.assertFalse(wide.filter_quotes(quotes, at("18:00", 17), True))
        self.assertFalse(
            wide.filter_quotes({A: {"time": at("10:00").isoformat()}}, at("10:01"))
        )

    def test_score_and_phase(self):
        self.assertEqual(
            [
                sentiment.phase(*p)
                for p in [
                    (20, None),
                    (80, None),
                    (50, -8),
                    (50, 8),
                    (55, 8),
                    (60, 0),
                    (54, 0),
                    (50, None),
                ]
            ],
            ["冰点", "高潮", "退潮", "修复", "发酵", "发酵", "分歧", None],
        )
        q = live_feed.quote(A, A, 10, 10, 1, at("09:30"))
        codes = [str(600001 + i) for i in range(10)]
        s = {"stamp": at("09:30").isoformat(), "quotes": {c: q for c in codes[:9]}}
        b = sentiment.observe(s, codes, {})["breadth"]
        self.assertEqual((b["score"], b["risk"], b["phase"]), (50.0, 50.0, None))
        first = self.tick(at("09:30"), 9)
        self.assertEqual(first["pulse"]["breadth"]["seal_pct"], 100)
        self.assertEqual(first["pulse"]["groups"][C], "J66银行")
        self.tick(at("09:44"), 10)
        last = self.tick(at("09:45"), 11)
        b = last["pulse"]["breadth"]
        self.assertEqual(b["score_delta"], 100 - first["pulse"]["breadth"]["score"])
        self.assertEqual(b["phase"], "高潮")
        self.assertEqual(len(wide.dashboard()["history"]), 3)
        with ledger.database("wide") as db:
            self.assertEqual(len(wide.history(db, first)), 1)
        self.roster["codes"].remove(B)
        self.tick(at("10:00"))
        self.assertEqual(len(wide.dashboard()["history"]), 1)
        self.assertIsNone(wide.dashboard()["breadth"]["score_delta"])

    def test_freshness_and_coverage(self):
        t = at("09:30")
        first = self.tick(t)
        self.assertIsNone(wide.latest(t - timedelta(seconds=1)))
        self.assertEqual(wide.latest(t + timedelta(seconds=75)), first)
        self.assertIsNone(wide.latest(t + timedelta(seconds=76)))
        self.assertFalse(wide.store(first, self.roster, self.industry, None))
        self.tick(at("09:32"), missing=A)
        self.assertIsNone(wide.latest(at("09:32")))
        self.assertEqual(wide.dashboard()["missing"], [A])
        self.assertIsNone(wide.dashboard()["breadth"]["score"])
        self.tick(at("18:00"), closing=True)
        self.assertIsNone(wide.latest(at("18:00")))
        close = wide.dashboard()
        self.assertFalse(close["history"])
        self.assertIsNone(close["breadth"]["seal_pct"])
        self.assertIsNone(close["rows"][0]["limit"]["first"])

    def test_next_trading_day(self):
        self.tick(at("09:30"))
        self.tick(at("15:00"))
        s = self.tick(at("09:30", 17), amount=140)
        p = s["pulse"]
        self.assertEqual(p["breadth"]["amount_delta_pct"], 40)
        self.assertEqual(p["events"][C]["days"], 2)
        self.assertEqual(p["breadth"]["leader_count"], 3)
        self.assertEqual(len(wide.dashboard()["history"]), 1)

    def test_only_summary_and_separate_permissions(self):
        t = at("09:30")
        w = self.tick(t)
        s = {
            "stamp": t.isoformat(),
            "source": "test",
            "quotes": {A: w["quotes"][A]},
            "wide": w,
            "accounts": {
                "DeepSeek": {"equity": INITIAL, "cash": INITIAL, "positions": {}}
            },
            "books": {"DeepSeek": {"available": {}}},
        }
        s["pulse"] = sentiment.observe(s, [A], {})
        body, allowed = ai.payload("DeepSeek", s, tools=True)
        content = body["messages"][1]["content"]
        self.assertEqual(json.loads(content)["全A观察"]["有效"], 3)
        self.assertNotIn(C, content)
        self.assertEqual(allowed, {A})
        fn = {"name": "get_stock_rank", "arguments": '{"scope":"all"}'}
        self.assertEqual(
            market_tools.execute(fn, s, allowed)["result"]["rows"][0][0], C
        )
        book = {
            "name": "get_stock_orderbook",
            "arguments": json.dumps({"scope": "all", "code": C}),
        }
        self.assertIn("error", market_tools.execute(book, s, allowed))
        order = {
            "symbol": C,
            "side": "SELL",
            "quantity": 100,
            "reason": "测试",
            "intent": "减仓",
        }
        reply = {"summary": "测试", "orders": [order], "watch": []}
        with self.assertRaisesRegex(ValueError, "代码"):
            ai.parse(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(reply)},
                        }
                    ]
                },
                allowed,
            )
        for dt in [-1, 76]:
            s["stamp"] = (t + timedelta(seconds=dt)).isoformat()
            self.assertIn("error", market_tools.execute(fn, s, allowed))
            body, _ = ai.payload("DeepSeek", s, tools=True)
            self.assertNotIn("全A观察", body["messages"][1]["content"])

    def test_minute_decision_with_read_only_observation(self):
        ledger.initialize("live")
        candles.initialize()
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": {}})
        t = at("09:31")
        w = self.tick(t)
        decision = t + timedelta(seconds=6)
        s = live.capture(decision, {A: w["quotes"][A]}, members=[A])
        s["wide"] = wide.latest(decision)
        call = {
            "id": "rank",
            "type": "function",
            "function": {
                "name": "get_stock_rank",
                "arguments": json.dumps({"scope": "all", "limit": 1}),
            },
        }
        reply = {
            "choices": [
                {
                    "message": {"role": "assistant", "tool_calls": [call]},
                    "finish_reason": "tool_calls",
                }
            ]
        }
        final = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"summary": "观察", "watch": [], "orders": []}
                        )
                    },
                    "finish_reason": "stop",
                }
            ]
        }
        with (
            patch.object(ledger, "now", return_value=decision),
            patch.object(
                ai, "complete", side_effect=[(reply, None), (final, None)]
            ) as complete,
        ):
            ref = asyncio.run(ai.ask("DeepSeek", "mock", s, decision, minute=True))
        self.assertEqual(complete.call_count, 2)
        output = json.loads(complete.call_args.args[2]["messages"][-1]["content"])
        self.assertEqual(output["result"]["rows"][0][0], C)
        with ledger.database("live") as db:
            row = db.execute(
                "SELECT status,usage FROM ai_answers WHERE ref=?", (ref,)
            ).fetchone()
            self.assertEqual(row[0], "观望")
            usage = json.loads(row[1])
            self.assertEqual(usage["wide_market"]["截止"], t.isoformat())
            self.assertEqual(usage["market_queries"][0]["scope"], wide.SCOPE)
            self.assertFalse(ai.pending(db, ref[:16] + "+08:00"))
            self.assertNotIn("wide", live.last_snapshot(db))
