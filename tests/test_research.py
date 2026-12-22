import asyncio
import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from arena import ai, ledger
from arena import research as r
from arena import research_feed as feed

A, B = "000063", "600036"


class Research(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(temp.name)))
        self.clock = self.enterContext(patch.object(ledger, "now"))
        self.at("18T10:00")
        r.initialize()

    def at(self, when):
        self.clock.return_value = datetime.fromisoformat(
            "2026-12-" + when + ":00+08:00"
        )
        return ledger.now().isoformat(timespec="microseconds")

    def query(self, name, **args):
        s = {
            "stamp": ledger.now().isoformat(),
            "quotes": {c: {"close": 122, "prev": 114} for c in (A, B)},
        }
        return r.execute(
            {"name": name, "arguments": json.dumps(args or {"symbol": A})}, s, {A, B}
        )

    def save(self, kind, key, when=None, c=A, **data):
        r.record(
            c,
            kind,
            [
                feed.fact(
                    key,
                    "source",
                    "https://example.com",
                    data,
                    when,
                    data.get("updated"),
                )
            ],
        )

    def test_disclosure_and_local_receipt(self):
        self.save("announcement", "1", "2026-12-18T15:01:00+08:00", title="减持")
        self.save("announcement", "2", "2026-12-18", title="预告")
        self.assertIn("error", self.query("get_announcements"))
        self.at("18T16:00")
        self.assertEqual(len(self.query("get_announcements")["result"]), 1)
        self.at("19T00:00")
        self.assertEqual(len(self.query("get_announcements")["result"]), 2)
        self.save("profile", "profile", name="A")
        self.at("18T16:00")
        self.assertIn("error", self.query("get_stock_profile"))

    def test_versions_and_immutable(self):
        period = "2026-09-30"
        self.save("report", period, "2026-10-26", period=period, roe=8)
        self.at("18T10:01")
        self.save("report", period, "2026-10-26", period=period, roe=8)
        self.at("18T11:01")
        self.save(
            "report", period, "2026-10-26", period=period, roe=9, updated="2026-12-18"
        )
        self.assertEqual(self.query("get_fundamentals")["result"]["report"]["roe"], 8)
        self.at("19T09:00")
        self.assertEqual(self.query("get_fundamentals")["result"]["report"]["roe"], 9)
        with ledger.database("research", True) as db:
            self.assertEqual(db.execute("select count(*) from facts").fetchone()[0], 2)
            for statement in ["delete from facts", "update facts set body='{}'"]:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)

    def test_comparable_and_scope(self):
        for c, p in [(A, "2026-09-30"), (A, "2026-06-30"), (B, "2026-06-30")]:
            self.save("report", p, "2026-11-01", c, period=p)
        for c, d in [(A, "17"), (B, "18")]:
            self.save("valuation", "valuation", f"2026-12-{d}T09:50:00+08:00", c, pe=7)
        out = self.query("compare_stocks", symbols=[A, B])["result"]
        self.assertEqual(out["period"], "2026-06-30")
        self.assertIsNone(out["rows"][0]["valuation"])
        self.assertEqual(out["rows"][1]["close_fen"], 122)
        for bad in [[A, A], [A], [A, "999999"], "000063"]:
            self.assertIn("error", self.query("compare_stocks", symbols=bad))
        self.assertIn("error", self.query("get_news", symbol=A, asof="2099-01-01"))

    def test_flow_change_only_uses_visible_same_day_samples(self):
        self.save("flow", "flow", net=12)
        self.at("21T10:00")
        self.save("flow", "flow", net=20)
        self.assertNotIn("previous_seen", self.query("get_money_flow")["result"])
        self.at("21T10:01")
        self.save("flow", "flow", net=9)
        self.at("21T10:02")
        self.save("flow", "flow", net=80)
        self.at("21T10:01")
        data = self.query("get_money_flow")["result"]
        self.assertEqual(data["net_change_yuan"], -11)
        self.assertTrue(data["previous_seen"].startswith("2026-12-21T10:00"))

    def test_flow_expiry_and_news(self):
        self.save("flow", "flow", net=0)
        self.assertEqual(self.query("get_money_flow")["result"]["net"], 0)
        self.at("18T10:04")
        self.assertIn("error", self.query("get_money_flow"))
        self.save("news", "1", title="样例 新闻")
        self.save("news", "2", title="样例新闻")
        self.assertEqual(len(self.query("get_news")["result"]), 1)
        with httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(503))
        ) as client:
            feed.refresh(feed.Sources(client), "news", [A])
        data = r.inspect_codes([A], self.at("18T10:05"), {})
        self.assertTrue(data["checks"]["news"]["error"])
        self.assertEqual(len(data["news"]), 1)

    def test_flow_filters_local_members(self):
        def handler(req):
            self.assertEqual(req.url.params["bankuai"], "hs_a")
            return httpx.Response(
                200,
                json=[
                    {"symbol": "sz" + A, "r0_net": "0.00"},
                    {"symbol": "sh" + B, "r0_net": "-72"},
                ],
            )

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            feed.refresh(feed.Sources(client), "flow", [A])
        self.assertEqual(self.query("get_money_flow")["result"]["net"], 0)
        self.assertIn("error", self.query("get_money_flow", symbol=B))

    def test_html_and_links(self):
        html = '<div class="datelist">2026-12-18 09:22 <a href="https://finance.sina.com.cn/news">减持公告</a><br>2026-12-18 09:29 <a href="javascript:void(0)">x</a></div>'
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=html.encode("gb18030"))
            )
        ) as client:
            items = feed.Sources(client).news(A)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["data"]["category"], "减持")

    def test_protocol(self):
        self.save("profile", "profile", name="A")
        s = {"stamp": ledger.now().isoformat(), "quotes": {A: {}}}
        name = "get_stock_profile"
        body = {
            "tools": [r.schema(name)],
            "model": "mock",
            "messages": [
                {"role": "system", "content": r.PROMPT},
                {"role": "user", "content": "{}"},
            ],
        }
        call = {
            "id": "1",
            "function": {"name": name, "arguments": json.dumps({"symbol": A})},
        }
        reply = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [call]},
                }
            ]
        }
        final = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        usage = {}
        with patch.object(ai, "followup", return_value=(final, None)) as mock:
            asyncio.run(
                ai.consult(
                    "mock",
                    body,
                    reply,
                    {A},
                    ledger.now(),
                    ledger.now(),
                    usage,
                    False,
                    s,
                )
            )
            self.assertIn("source", mock.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(usage["research_queries"][0]["symbols"], [A])
        self.assertNotIn("result", usage["research_queries"][0])
        self.assertIn(
            "research_data",
            ai.final_request(body, [self.query(name)])["messages"][1]["content"],
        )
