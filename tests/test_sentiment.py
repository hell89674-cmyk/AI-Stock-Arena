import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from arena import (
    ai,
    candles,
    ledger,
    live,
    live_feed,
    market_tools,
    portfolio,
    sentiment,
)
from arena.engine import INITIAL

DAY = "2026-12-16"
A, B, C = "600036", "000001", "300059"


def at(hm):
    return datetime.fromisoformat(DAY + "T" + hm + ":13+08:00")


def quote(c, p, t, vol=1000):
    return live_feed.quote(c, c, p, 10, vol, t)


class Pulse(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        ledger.initialize("live")
        candles.initialize()
        self.industry = {
            "source": "test",
            "effective": DAY,
            "seen": at("09:29").isoformat(),
            "groups": {A: "银行", B: "银行", C: "金融"},
        }
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": {}})

    def tick(self, hm="09:30", p=10.5, codes=(A, B, C), halted=False):
        t = at(hm)
        qs = {
            A: quote(A, p, t),
            B: quote(B, 10, t),
            C: quote(C, 9, t, 0 if halted else 1000),
        }
        return live.capture(t, qs, members=codes, industry=self.industry)

    def tool(self, s, name, **args):
        return market_tools.execute(
            {"name": name, "arguments": json.dumps(args)}, s, {A, B}
        )

    def test_breadth_and_membership(self):
        self.assertIsNone(sentiment.dashboard())
        s = self.tick(codes=(A, B, C, "000002"), halted=True)
        m = s["pulse"]
        b = m["breadth"]
        self.assertEqual((b["valid"], b["halted"], b["missing"]), (2, 1, 1))
        self.assertEqual(sum(b["bins"]), b["up"] + b["flat"] + b["down"])
        self.assertEqual(b["up_pct"], 50)
        self.assertEqual(b["median_pct"], 2.5)
        self.assertEqual(b["bins"][9], 1)
        report = sentiment.dashboard()
        self.assertEqual(report["breadth"], b)
        self.assertNotIn("accounts", report)
        self.assertEqual(report["sectors"][0]["change"], 2.5)
        self.assertEqual(report["missing"], ["000002"])
        self.assertIsNone(sentiment.observe(s, [], {})["breadth"]["up_pct"])
        self.assertEqual(self.tool(s, "get_market_breadth")["result"]["up"], 1)
        self.assertIn("error", self.tool(s, "get_stock_rank", metric="amount"))
        self.assertIn("error", self.tool(s, "get_stock_rank", limit=200))
        self.assertEqual(
            self.tool(s, "get_stock_rank", ascending=True)["result"]["rows"][0][0], B
        )

    def test_limit_events_and_time_isolation(self):
        first = self.tick(p=11)
        opened = self.tick("09:31")
        self.assertEqual(opened["pulse"]["breadth"]["broken"], 1)
        back = self.tick("09:33", 11)
        self.assertEqual(back["pulse"]["breadth"]["resealed"], 1)
        self.assertEqual(
            self.tool(back, "get_broken_limit_pool")["result"][0]["first"], "09:30"
        )
        self.assertEqual(
            self.tool(first, "get_limit_up_pool")["result"][0]["state"], "涨停"
        )
        self.assertEqual(len(self.tool(first, "get_sentiment_history")["result"]), 1)
        self.assertEqual(
            [p["time"] for p in sentiment.dashboard()["history"]],
            ["09:30", "09:31", "09:33"],
        )
        self.assertNotIn("up_delta_pp", back["pulse"]["breadth"])
        self.tick("09:34", codes=(A, C))
        self.assertEqual(len(sentiment.dashboard()["history"]), 1)

    def test_aggregate_previous_and_classification_cutoff(self):
        self.industry["seen"] = at("09:45").isoformat()
        first = self.tick()
        self.assertEqual(first["pulse"]["groups"], {})
        self.assertIn("error", self.tool(first, "get_sector_strength"))
        s = self.tick("09:45", p=9.9)
        self.assertEqual(s["pulse"]["breadth"]["delta15_pp"], -33.33)
        self.assertEqual(self.tool(s, "get_sector_sentiment")["result"]["mapped"], 3)
        self.assertNotIn("accounts", str(self.tool(s, "get_sector_strength")))

    def test_index_and_depth_are_read_only(self):
        s = self.tick()
        bar = candles.Bar(DAY + " 09:31", 10000, 10000, 10000, 10000, 1, None)
        candles.store("sh000300", 1, [bar], at("09:32"))
        self.assertIn(
            "error", self.tool(s, "get_index_kline", code="sh000300", period="1")
        )
        s = self.tick("09:32")
        self.assertEqual(
            self.tool(s, "get_index_kline", code="sh000300", period="1")["result"][
                "bars"
            ][0]["close"],
            10000,
        )
        self.assertIn("error", self.tool(s, "get_index_kline", code=A))
        fields = ["0"] * 51
        fields[9:11] = ["10.49", "6"]
        fields[19:21] = ["10.50", "12"]
        fields[33:36] = ["10.6", "9.4", "10.5/100/105000"]
        fields[49] = "1.21"
        live_feed.enrich(s["quotes"][A], fields)
        self.assertEqual(
            self.tool(s, "get_stock_orderbook", code=A)["result"]["spread"], 1
        )
        self.assertEqual(s["quotes"][A]["amplitude"], 12)
        self.assertIn("error", self.tool(s, "get_stock_orderbook", code=C))
        self.assertEqual(
            self.tool(s, "get_stock_rank", metric="amount")["result"]["coverage"], 1
        )
        self.assertEqual(s["accounts"]["DeepSeek"]["cash"], INITIAL)

    def test_cross_day_continuity_and_turnover(self):
        members = [A, B]
        for t, amount in [
            (at("09:30"), 10000),
            (at("15:00"), 40000),
            (at("09:30").replace(day=17), 12500),
        ]:
            qs = {A: quote(A, 11, t), B: quote(B, 10, t)}
            for q in qs.values():
                q["amount_yuan"] = amount
            s = live.capture(
                t,
                qs,
                members=members,
                industry=self.industry,
                prior_day=DAY if t.day == 17 else None,
            )
        b = s["pulse"]["breadth"]
        self.assertEqual(b["amount_delta_pct"], 25)
        self.assertEqual(b["leader_count"], 2)
        self.assertEqual(s["pulse"]["events"][A]["days"], 2)
        self.assertEqual(len(sentiment.dashboard()["history"]), 1)
        self.assertEqual(self.tool(s, "get_market_sentiment")["result"]["回封"], 0)

    def test_full_universe_and_tool_size(self):
        t = at("10:00")
        codes = [str(600000 + i) for i in range(300)]
        qs = {c: quote(c, 10, t) for c in codes}
        qs[A]["book"] = {"bids": [[1000, 100]], "asks": [[1001, 80]], "spread": 1}
        s = live.capture(t, qs, members=codes, industry=self.industry)
        for ctx in [None, ([A], {})]:
            body, allowed = ai.payload("DeepSeek", s, ctx, tools=True)
            names = {f["function"]["name"] for f in body["tools"]}
            self.assertEqual(
                names,
                (
                    set(market_tools.DESCRIPTIONS)
                    | set(portfolio.DESCRIPTIONS)
                    | set(ai.research.DESCRIPTIONS)
                    | set(ai.strategy.DESCRIPTIONS)
                    | {"get_kline"}
                )
                if ctx
                else {
                    "get_kline",
                    "get_stock_orderbook",
                    "compare_stocks",
                    "get_announcements",
                    "get_sector_strength",
                    "get_market_sentiment",
                    "get_portfolio_risk",
                    "validate_order",
                },
            )
            self.assertEqual(len(allowed), 1 if ctx else 300)
            self.assertEqual(
                len(json.loads(body["messages"][1]["content"])["quotes"]), len(allowed)
            )
            size = sum(len(m["content"].encode()) for m in body["messages"]) + len(
                ai.kline.encode(body["tools"]).encode()
            )
            self.assertLessEqual(
                size + (512 if ctx else 2048), ai.MINUTE_INPUT if ctx else ai.MAX_INPUT
            )
        self.assertEqual(
            self.tool(s, "get_stock_rank", scope="quotes")["result"]["coverage"], 1
        )
        self.assertIn("error", self.tool(s, "get_market_breadth", asof="2099-01-01"))

    def test_minute_query_and_audit(self):
        s = self.tick()
        body, allowed = ai.payload("DeepSeek", s, ([A, B], {}), tools=True)
        self.assertEqual(allowed, {A, B})
        self.assertEqual(
            json.loads(body["messages"][1]["content"])["市场观察"]["样本"], 3
        )
        self.assertIn(
            "get_market_breadth", [t["function"]["name"] for t in body["tools"]]
        )
        call = {
            "id": "x",
            "type": "function",
            "function": {"name": "get_market_breadth", "arguments": "{}"},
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
                    "message": {"content": '{"summary":"观望","orders":[],"watch":[]}'},
                    "finish_reason": "stop",
                }
            ]
        }
        with (
            patch.object(ledger, "now", return_value=at("09:30")),
            patch.object(
                ai, "complete", side_effect=[(reply, None), (final, None)]
            ) as post,
        ):
            asyncio.run(ai.ask("DeepSeek", "mock", s, at("09:30"), minute=True))
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.args[2]["reasoning_effort"], "high")
        with ledger.database("live") as db:
            row = db.execute(
                "SELECT status,usage FROM ai_answers WHERE ref LIKE '2026-%'"
            ).fetchone()
            self.assertEqual(row[0], "观望")
            self.assertEqual(
                json.loads(row[1])["market_queries"][0]["name"], "get_market_breadth"
            )
            self.assertFalse(ai.pending(db, s["stamp"][:16] + "+08:00"))
