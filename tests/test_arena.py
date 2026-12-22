import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from arena import credentials, ledger, market
from arena.engine import INITIAL, fees, limits, settle, trade_capacity
from arena.main import app

CODE = "600036"


def quote(price=1000, **kw):
    return dict(
        {"prev": 1000, "open": price, "close": 1000, "halted": False, "st": False}, **kw
    )


def order(side="BUY", qty=100, code=CODE):
    return {"symbol": code, "quantity": qty, "side": side, "reason": "测试仓位"}


class Engine(unittest.TestCase):
    def setUp(self):
        self.a = {"cash": INITIAL, "equity": INITIAL, "positions": {}}

    def run_orders(self, *orders, q=None):
        return settle(self.a, {o["symbol"]: q or quote() for o in orders}, orders)

    def test_fees(self):
        self.assertEqual(
            fees(1000000, True), {"commission": 500, "transfer": 10, "stamp": 500}
        )
        self.assertEqual(
            fees(3000000, False), {"commission": 750, "transfer": 30, "stamp": 0}
        )

    def test_t1_and_basis(self):
        _a, b = self.run_orders(order(), order("SELL"))
        self.assertIn("T+1", b["error"])
        self.assertEqual(self.a["cash"], INITIAL - 100501)
        self.assertEqual(self.a["equity"], INITIAL - 501)
        _, sold, rejected = self.run_orders(order(), order("SELL"), order("SELL"))
        self.assertEqual(sold["pnl"], -1052)
        self.assertIn("T+1", rejected["error"])
        self.assertEqual(self.a["positions"][CODE], {"qty": 100, "cost": 100501})

    def test_cap_accounts_for_fees_and_old_positions(self):
        self.assertIn("15%", self.run_orders(order(qty=1500))[0]["error"])
        first, second = self.run_orders(order(qty=1400), order())
        self.assertIn("price", first)
        self.assertIn("15%", second["error"])
        self.assertEqual(self.a["positions"][CODE]["qty"], 1400)

    def test_capacity_respects_fees_lots_limits_and_cash(self):
        for code, q, expected in [
            (CODE, quote(), 1400),  # 1500 shares exceed the cap after fees
            ("688729", quote(), 1499),
            ("688729", quote(8000, prev=8000), 0),
            (CODE, quote(st=True), 0),
            (CODE, quote(halted=True), 0),
            (CODE, quote(1100), 0),
        ]:
            with self.subTest(code=code, quote=q):
                self.assertEqual(
                    trade_capacity(self.a, {}, {code: q}, code, 8), (expected, 0)
                )
        self.assertEqual(self.a, {"cash": INITIAL, "equity": INITIAL, "positions": {}})
        self.a.update(cash=100500, positions={"600000": {"qty": 10000, "cost": 9899500}})
        prices = {CODE: quote(), "600000": quote(990)}
        self.assertEqual(trade_capacity(self.a, {}, prices, CODE, 8), (0, 0))
        self.a["cash"] += 1
        self.assertEqual(trade_capacity(self.a, {}, prices, CODE, 8), (100, 0))
        self.assertEqual(trade_capacity(self.a, {}, prices, CODE, 1), (0, 0))

    def test_capacity_uses_yesterday_shares_and_does_not_mutate_book(self):
        code = "688729"
        self.run_orders(order(qty=501, code=code))
        available = {code: 201}
        def capacity(q):
            return trade_capacity(self.a, available, {code: q}, code, 8)

        self.assertEqual(capacity(quote()), (998, 201))
        self.assertEqual(capacity(quote(800))[1], 0)
        self.assertEqual(capacity(quote(1200)), (0, 201))
        self.assertEqual(capacity(quote(st=True)), (0, 0))
        self.assertEqual(capacity(quote(halted=True)), (0, 0))
        self.assertEqual(available, {code: 201})
        self.assertEqual(self.a["positions"][code]["qty"], 501)
        available[code] = 100
        self.assertEqual(capacity(quote())[1], 0)
        self.run_orders(order("SELL", 500, code))
        available[code] = 1
        self.assertEqual(capacity(quote())[1], 1)

    def test_lookahead(self):
        a, b = self.run_orders(order(qty=1400), order(), q=quote(close=900))
        self.setUp()
        c, d = self.run_orders(order(qty=1400), order(), q=quote(close=1100))
        self.assertEqual([a, b], [c, d])

    def test_rejections(self):
        for o, q, message in [
            (order(), quote(halted=True), "停牌"),
            (order(), quote(st=True), "ST"),
            (order("SELL"), quote(), "做空"),
            (order(qty=101), quote(), "整手"),
            (order(), quote(1100), "涨停"),
            (order(code="300059"), quote(1200), "涨停"),
            (order(code="688981"), quote(), "200"),
        ]:
            self.assertIn(message, self.run_orders(o, q=q)[0]["error"])
            self.assertEqual(self.a["cash"], INITIAL)
        self.a["cash"] = 100000
        self.assertIn("现金不足", self.run_orders(order())[0]["error"])

    def test_limit_directions(self):
        self.assertEqual(limits(CODE, 1005), (905, 1106))
        self.assertIn("price", self.run_orders(order(), q=quote(900))[0])
        self.assertIn("跌停", self.run_orders(order("SELL"), q=quote(900))[0]["error"])
        self.assertIn("price", self.run_orders(order("SELL"), q=quote(1100))[0])

    def test_star_odd_lots(self):
        code = "688981"
        self.run_orders(order(qty=201, code=code))
        self.run_orders(order("SELL", 200, code))
        self.assertIn("price", self.run_orders(order("SELL", 1, code))[0])
        self.assertEqual(self.a["positions"], {})

    def test_bar(self):
        bar = {
            "tradestatus": "1",
            "isST": "0",
            "open": "10.12",
            "close": "10.20",
            "preclose": "10.10",
        }
        self.assertEqual(market.from_bar(CODE, bar), quote(1012, prev=1010, close=1020))
        self.assertTrue(
            market.from_bar(CODE, bar | {"tradestatus": "0", "open": ""})["halted"]
        )
        for extra in ({"open": "15"}, {"isST": ""}):
            with self.assertRaises(ValueError):
                market.from_bar(CODE, bar | extra)


class Api(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch("arena.live.Worker.start"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(tmp.name)))
        self.clock = self.enterContext(
            patch.object(
                ledger, "now", return_value=datetime(2026, 12, 15, 18, tzinfo=ledger.CN)
            )
        )
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )
        self.decision = {
            "model": "GPT",
            "decided_at": "2026-09-10T17:00:00+08:00",
            "orders": [order(code="600000")],
        }

    async def test_live_endpoints_use_only_layered_account(self):
        self.assertTrue(app.state.worker.layered)
        self.assertEqual(app.state.worker.arms(), (app.state.worker,))
        for path in ("/api/live", "/api/live?group=6d"):
            live = (await self.client.get(path)).json()["live"]
            self.assertEqual(live["group"], "6d")
            self.assertIsNone(live["experiment"])
        self.assertEqual(
            (await self.client.get("/api/live/comparison")).json(), {"enabled": False}
        )
        for path in ("/api/live", "/api/live/strategy"):
            self.assertEqual((await self.client.get(path + "?group=6c")).status_code, 410)
        self.assertEqual((await self.client.get("/api/live/sentiment")).status_code, 200)
        self.assertEqual((await self.client.get("/api/live/strategy")).status_code, 200)
        for name in ("live.db", "strategy.db"):
            self.assertTrue((ledger.DATA / "6d" / name).is_file())
            self.assertFalse((ledger.DATA / name).exists())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    async def test_official_key_settings(self):
        with patch.dict(
            os.environ, ARENA_OPENAI_API_KEY="", OPENAI_API_KEY="generic-key"
        ):
            url = "http://127.0.0.1:8000/api/live/keys/GPT"
            headers = {"Origin": "http://127.0.0.1:8000", "X-Arena": "settings"}
            key = "sk-fake-credential-for-unit-test"
            self.assertFalse(credentials.get("GPT"))
            for origin in ["https://example.com", "http://localhost:8000"]:
                res = await self.client.post(
                    url, headers=headers | {"Origin": origin}, json={"key": key}
                )
                self.assertEqual(res.status_code, 403)
            res = await self.client.post(url, headers=headers, json={"key": "bad"})
            self.assertEqual(res.status_code, 400)
            res = await self.client.post(url, headers=headers, json={"key": key})
            self.assertEqual(res.status_code, 200)
            self.assertNotIn(key, res.text)
            self.assertNotIn(key.encode(), credentials.path("GPT").read_bytes())
            self.assertEqual(credentials.get("GPT"), key)
            res = await self.client.get("/api/live")
            self.assertTrue(res.json()["live"]["ai"]["providers"]["GPT"]["configured"])
            self.assertNotIn(key, res.text)
            res = await self.client.post(url, headers=headers, json={"key": ""})
            self.assertEqual(res.status_code, 200)
            self.assertFalse(credentials.get("GPT"))

    async def test_demo(self):
        url = "/api/demo"
        before = (await self.client.get(url)).json()
        self.assertEqual(len(before["days"]), 91)
        for status in [201, 400]:
            self.assertEqual(
                (
                    await self.client.post(url + "/decisions", json=self.decision)
                ).status_code,
                status,
            )
        for status in [200, 400]:
            self.assertEqual(
                (
                    await self.client.post(
                        url + "/advance", json={"last_day": "2026-09-10"}
                    )
                ).status_code,
                status,
            )
        ledger.initialize("demo")
        after = (await self.client.get(url)).json()
        self.assertEqual(before["days"], after["days"][:-1])
        a = after["days"][-1]["accounts"]
        self.assertEqual(a["GPT"]["positions"]["600000"]["qty"], 100)
        self.assertNotIn("600000", a["DeepSeek"]["positions"])
        self.assertEqual(after["history"][0]["day"], "2026-09-11")
        self.assertEqual((await self.client.get("/api/public")).json()["days"], [])

    async def test_invalid(self):
        for changes in (
            {"model": "Other"},
            {"decided_at": "2026-09-10T17:00:00"},
            {"decided_at": "2026-12-16T17:00:00+08:00"},
            {"decided_at": "2026-09-09T17:00:00+08:00"},
            {"orders": [order(code="999999")]},
            {"orders": [order() | {"price": 1}]},
            {"orders": [order(qty=-1)]},
            {"orders": [order() | {"reason": " "}]},
        ):
            r = await self.client.post(
                "/api/demo/decisions", json=self.decision | changes
            )
            self.assertIn(r.status_code, [400, 422])

    async def test_locks(self):
        with ledger.database("demo", True) as db:
            db.execute("PRAGMA recursive_triggers=OFF")
            for table, col in [
                ("days", "day"),
                ("decisions", "model"),
                ("results", "day"),
            ]:
                for sql in [
                    f"UPDATE {table} SET {col}={col}",
                    f"DELETE FROM {table}",
                    f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} LIMIT 1",
                ]:
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(sql)

    async def test_batch_order(self):
        url = "/api/demo"
        for minute, side in enumerate(["BUY", "SELL"]):
            decision = self.decision | {
                "decided_at": f"2026-09-10T16:0{minute}:00+08:00",
                "orders": [order(side, code="600000")],
            }
            self.assertEqual(
                (await self.client.post(url + "/decisions", json=decision)).status_code,
                201,
            )
        await self.client.post(url + "/advance", json={"last_day": "2026-09-10"})
        history = (await self.client.get(url)).json()["history"]
        self.assertIn("T+1", history[0]["error"])
        self.assertIn("price", history[1])

    async def test_public_cutoff_and_rollback(self):
        url = "/api/public"

        async def advance(day):
            return await self.client.post(url + "/advance", json={"last_day": day})

        def fake(day):
            return {"day": day, "level": 6800, "quotes": {"600000": quote()}}

        with patch.object(
            market, "public_market", return_value=fake("2026-09-10")
        ) as provider:
            self.assertEqual((await advance(None)).status_code, 200)
            self.clock.return_value = datetime(2026, 9, 11, 9, 15, tzinfo=ledger.CN)
            self.assertEqual(
                (
                    await self.client.post(url + "/decisions", json=self.decision)
                ).status_code,
                201,
            )
            provider.return_value = fake("2026-09-11")
            self.assertEqual((await advance("2026-09-10")).status_code, 400)
            self.clock.return_value = datetime(2026, 9, 14, 18, tzinfo=ledger.CN)
            self.assertEqual((await advance("2026-09-10")).status_code, 200)
            self.assertIsNone((await self.client.get(url)).json()["history"][0]["day"])
            provider.side_effect = RuntimeError("no data")
            self.assertEqual((await advance("2026-09-11")).status_code, 400)
            provider.side_effect = None
            provider.return_value = fake("2026-09-14")
            self.assertEqual((await advance("2026-09-11")).status_code, 200)
            self.assertEqual(
                (await self.client.get(url)).json()["history"][0]["day"], "2026-09-14"
            )
