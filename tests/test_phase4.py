import asyncio
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from unittest.mock import patch

from arena import (
    actions,
    ai,
    candles,
    execution,
    ledger,
    live,
    live_feed,
    memory,
    portfolio,
    review,
)
from arena.engine import INITIAL, fees, snapshot_prices

CODE = "600036"
M = "DeepSeek"
D = "2026-12-16"
NEXT = "2026-12-17"
LATER = "2026-12-18"


def at(hm, day=D):
    return datetime.fromisoformat(day + "T" + hm + ":12+08:00")


def quote(t, vol=1000, c=CODE, price=1000):
    q = live_feed.quote(c, c, price / 100, 10, vol, t)
    q["book"] = {"bids": [[price - 2, 1000]], "asks": [[price + 1, 1000]]}
    return q


def order(side="BUY", qty=1000, code=CODE):
    return {"side": side, "quantity": qty, "symbol": code}


class Matching(unittest.TestCase):
    def setUp(self):
        self.a = {"cash": INITIAL, "positions": {}, "equity": INITIAL}
        self.q = quote(at("09:31"))
        self.prices = snapshot_prices({CODE: self.q})

    def test_preflight_fees_and_partial_sale(self):
        before = deepcopy(self.a)
        valid = execution.check(self.a, {}, self.prices, order())
        self.assertEqual(self.a, before)
        self.assertEqual(valid["price"], 1001)
        fill = execution.match(self.a, {}, self.prices, order(), 199)
        self.assertEqual(
            (fill["price"], fill["quantity"], fill["slippage"]), (1001, 100, 100)
        )
        basis = 100100 + sum(fees(100100, False).values())
        self.assertEqual(self.a["cash"], INITIAL - basis)
        self.assertEqual(self.a["positions"][CODE], {"qty": 100, "cost": basis})
        self.assertIn(
            "T+1", execution.check(self.a, {}, self.prices, order("SELL", 100))["error"]
        )
        sell = order("SELL", 100)
        avail = {CODE: 100}
        probe = execution.check(self.a, avail, self.prices, sell)
        self.assertEqual(avail[CODE], 100)
        actual = execution.match(self.a, avail, self.prices, sell, 100)
        self.assertEqual(actual["price"], 998)
        self.assertEqual(actual["pnl"], 99800 - sum(fees(99800, True).values()) - basis)
        self.assertEqual(probe["cash_after"], self.a["cash"])
        self.assertEqual(self.a["cash"], INITIAL + actual["pnl"])
        self.assertEqual(avail[CODE], 0)

    def test_reject_invalid_size_and_abnormal_depth(self):
        initial = deepcopy(self.a)
        for qty, volume, text in [
            (50, 500, "整手"),
            (1600, 100, "15%"),
            (100, 0, "没有新增"),
            (100, -1, "回退"),
            (100, 99, "最小"),
        ]:
            result = execution.match(self.a, {}, self.prices, order(qty=qty), volume)
            self.assertIn(text, result["error"])
        self.prices[CODE]["book"]["bids"][0][0] = 1010
        self.assertEqual(execution.capacity(self.a, {}, self.prices, CODE), (0, 0))
        self.assertIn(
            "交叉", execution.match(self.a, {}, self.prices, order(), 500)["error"]
        )
        self.assertEqual(initial, self.a)

    def test_star_and_odd_lot(self):
        c = "688001"
        prices = snapshot_prices({c: quote(at("10:00"), c=c)})
        for volume in (1, 199):
            self.assertIn(
                "error", execution.match(self.a, {}, prices, order(code=c), volume)
            )
        self.assertEqual(
            execution.match(self.a, {}, prices, order(code=c), 251)["quantity"], 251
        )
        left = {c: 251}
        self.assertEqual(
            execution.match(self.a, left, prices, order("SELL", 251, c), 201)[
                "quantity"
            ],
            201,
        )
        self.assertEqual(
            execution.match(self.a, left, prices, order("SELL", 50, c), 50)["quantity"],
            50,
        )
        self.assertFalse(self.a["positions"])

    def test_t_break_even_both_ways(self):
        for sell in (True, False):
            for qty in (100, 1000, 2500):
                result = execution.costs(self.q, order("SELL" if sell else "BUY", qty))
                target = result["做T保本成交价"]

                def proceeds(px, result=result, qty=qty, sell=sell):
                    return (
                        result["cash_change"]
                        + px * qty * (-1 if sell else 1)
                        - sum(fees(px * qty, not sell).values())
                    )

                self.assertGreaterEqual(proceeds(target), 0)
                self.assertLess(proceeds(target + (1 if sell else -1)), 0)

    def test_risk_is_observational(self):
        a = {
            "equity": 950000,
            "cash": 350000,
            "positions": {CODE: {"qty": 300}, "000001": {"qty": 300}},
        }
        r = portfolio.risk(
            a,
            {CODE: self.q, "000001": self.q},
            {CODE: "bank", "000001": "bank"},
            {"start": 1000000},
        )
        self.assertEqual(
            (r["gain_pct"], r["drawdown_pct"], len(r["alerts"])), (-5, -5, 3)
        )
        self.assertEqual(r["industries_pct"], {"bank": 63.16})
        self.assertEqual(a["cash"], 350000)


class ForwardOnly(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        ledger.initialize("live")
        candles.initialize()
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": {}})

    def tick(self, t, vol=1000):
        return live.capture(t, {CODE: quote(t, vol)}, members=[CODE])

    def place(self, t, side="BUY", qty=1000, model=M, probe=False):
        ref = ai.reserve(model, t, probe=probe)
        plan = {
            "orders": [order(side, qty) | {"reason": "测试"}],
            "watch": [],
            "summary": "模拟",
        }
        with ledger.database("live", True) as db:
            db.execute(
                "INSERT INTO ai_answers VALUES(?,?,?,?,?)",
                (
                    ref,
                    (t + timedelta(seconds=3)).isoformat(),
                    "已决策",
                    "{}",
                    ledger.encode(plan),
                ),
            )

    def tool(self, s, name, **kwargs):
        return portfolio.execute(
            {"name": name, "arguments": json.dumps(kwargs)}, s, {CODE}
        )

    def buy(self):
        t = at("09:30")
        self.tick(t)
        self.place(t)
        return self.tick(at("09:31"), 1100)

    def test_quantity_matches_ledger_memory_and_review(self):
        s = self.buy()
        self.assertEqual(memory.restore(M, s)[CODE]["buys"][0][1], 100)
        with ledger.database("live") as db:
            event = json.loads(
                db.execute(
                    "SELECT events FROM ticks ORDER BY slot DESC LIMIT 1"
                ).fetchone()[0]
            )[0]
        self.assertEqual(
            (event["requested"], event["filled_qty"], event["cancelled"]),
            (1000, 100, 900),
        )
        self.assertEqual(s["accounts"][M]["positions"][CODE]["qty"], 100)
        self.assertFalse(self.tick(at("09:31"), 1200))
        self.tick(at("09:32"), 10000)
        live.close_day({"day": D, "level": 6001, "quotes": {CODE: quote(at("15:00"))}})
        with ledger.database("live") as db:
            stats, _, details, _ = review.collect(db, D)
        self.assertEqual(stats["partial"], 1)
        self.assertEqual(stats["pnl"], -stats["fees"] - stats["slippage"])
        self.assertEqual(details[0]["quantity"], 100)

    def test_history_cutoff_and_permissions(self):
        t = at("09:30")
        s = self.tick(t)
        self.place(t)
        self.place(t, model="GPT")
        self.place(t, probe=True)
        after = self.tick(at("09:31"), 1100)
        self.assertFalse(self.tool(s, "get_trade_history")["result"])
        first = self.tool(
            s | {"stamp": (t + timedelta(seconds=4)).isoformat()}, "get_trade_history"
        )["result"]
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["status"], "待撮合")
        matched = self.tool(after, "get_trade_history", day=D, symbol=CODE)["result"]
        self.assertEqual(len(matched), 1)
        self.assertEqual((matched[0]["filled"], matched[0]["cancelled"]), (100, 900))
        self.assertIn("error", self.tool(s, "get_trade_history", model="GPT"))
        self.assertIn("error", self.tool(s, "get_daily_review", day=NEXT))
        self.assertIn("error", self.tool(s, "validate_order", **order(code="920001")))
        self.assertIn("error", self.tool(s, "validate_order", **order(qty=True)))
        self.assertFalse(
            self.tool(after, "validate_order", **order("SELL", 100))["result"]["valid"]
        )
        self.assertEqual(
            self.tool(s, "estimate_trade_cost", **order())["result"]["price"], 1001
        )
        self.assertEqual(self.tool(s, "get_portfolio_risk")["result"]["cash_pct"], 100)
        with ledger.database("live", True) as db:
            db.execute(
                "INSERT INTO reviews VALUES(?,?,?,?,?)",
                (
                    "2026-12-15",
                    at("09:31").isoformat(),
                    "{}",
                    '{"summary":"复盘"}',
                    "复盘完成",
                ),
            )
        self.assertEqual(self.tool(s, "get_daily_review")["result"], [])
        self.assertEqual(len(self.tool(after, "get_daily_review")["result"]), 1)

    def test_missed_settlement_uses_original_positions(self):
        held = self.buy()
        t = at("09:30", NEXT)
        self.tick(t)
        self.place(t, "SELL", 100)
        flat = self.tick(at("09:31", NEXT), 1100)
        self.assertFalse(flat["accounts"][M]["positions"])
        w = live.Worker(Lock())
        w.pool = {"updated": D, "asof": D}
        w.calendar = {D: True, NEXT: True}
        daily = {
            "day": D,
            "level": 6010,
            "quotes": {CODE: quote(at("15:00"), price=1010)},
        }
        with (
            patch.object(live.market, "public_market", return_value=daily) as get,
            patch.object(review, "pending"),
        ):
            w.maintenance(at("11:00", NEXT))
            w.maintenance(at("11:01", NEXT))
        get.assert_called_once()
        self.assertEqual(get.call_args.args[2], {CODE})
        with ledger.database("live") as db:
            closed = json.loads(ledger.latest(db)["accounts"])[M]
            self.assertEqual(closed["equity"], held["accounts"][M]["cash"] + 101000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM days").fetchone()[0], 2)
            state = live.state(db, w)
            self.assertEqual(state["days"][-1]["benchmark_day"], D)
            self.assertFalse(state["days"][-1]["accounts"][M]["positions"])

    def cache(self, seen, ratio="0.3"):
        row = {
            "dividPlanDate": "2026-12-10",
            "dividRegistDate": D,
            "dividOperateDate": NEXT,
            "dividCashPsBeforeTax": "0.045",
            "dividStocksPs": "0.1",
            "dividReserveToStockPs": ratio,
            "dividPayDate": LATER,
            "dividStockMarketDate": LATER,
        }
        with (
            patch.object(actions, "download", return_value={CODE: row}),
            patch.object(ledger, "now", return_value=seen),
        ):
            actions.refresh([CODE], D)

    def test_actions_cash_shares_and_restart(self):
        before = self.buy()["accounts"][M]
        self.cache(at("19:00"))
        s = self.tick(at("09:30", NEXT))
        a = s["accounts"][M]
        self.assertEqual(
            a["positions"][CODE],
            {"qty": 140, "cost": before["positions"][CODE]["cost"]},
        )
        self.assertEqual((a["cash"], a["receivable"]), (before["cash"], 450))
        self.assertEqual(a["equity"], a["cash"] + 140000 + 450)
        self.assertEqual(s["books"][M]["available"][CODE], 100)
        self.assertFalse(
            self.tool(s, "validate_order", **order("SELL", 140))["result"]["valid"]
        )
        ledger.initialize("live")
        self.assertEqual(self.tick(at("09:31", NEXT))["accounts"][M], a)
        released = self.tick(at("09:30", LATER))
        b = released["accounts"][M]
        self.assertEqual((b["cash"], b["receivable"]), (before["cash"] + 450, 0))
        self.assertEqual(released["books"][M]["available"][CODE], 140)
        self.assertEqual(self.tick(at("09:31", LATER))["accounts"][M], b)

    def test_future_actions_and_fractional_shares(self):
        before = self.buy()["accounts"][M]
        self.cache(at("11:00", NEXT))
        s = self.tick(at("09:30", NEXT))
        self.assertEqual(s["accounts"][M]["positions"], before["positions"])
        self.assertIn("未核验", s["actions"][M][0])
        self.cache(at("19:00"), "0.001")
        a = {M: deepcopy(before)}
        notes = actions.apply(a, D, s["stamp"], {}, {})
        self.assertIn("待核对", notes[M][0])
        self.assertEqual(a[M]["positions"], before["positions"])

    def test_tool_round_does_not_submit(self):
        t = at("09:31")
        s = self.tick(t)
        initial = deepcopy(s)
        call = {
            "id": "pre",
            "type": "function",
            "function": {"name": "validate_order", "arguments": ledger.encode(order())},
        }
        first = {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [call]},
                }
            ]
        }
        final = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"summary":"观察","watch":[],"orders":[]}'},
                }
            ]
        }
        with (
            patch.object(ledger, "now", return_value=t),
            patch.object(
                ai, "complete", side_effect=[(first, None), (final, None)]
            ) as mock,
        ):
            ref = asyncio.run(ai.ask(M, "mock", s, t, minute=True))
        self.assertTrue(
            json.loads(mock.call_args.args[2]["messages"][-1]["content"])["result"][
                "valid"
            ]
        )
        self.assertEqual(initial, s)
        with ledger.database("live") as db:
            usage = json.loads(
                db.execute(
                    "SELECT usage FROM ai_answers WHERE ref=?", (ref,)
                ).fetchone()[0]
            )
            self.assertEqual(usage["account_queries"][0]["name"], "validate_order")
            self.assertFalse(ai.pending(db, t.isoformat(timespec="minutes")))

    def test_volume_rollback_stops_matching_and_new_orders(self):
        t = at("09:30")
        self.tick(t, 1500)
        self.place(t)
        snap = self.tick(at("09:31"), 1200)
        self.assertEqual(snap["paused"], [CODE])
        self.assertFalse(ai.payload(M, snap, tools=True)[1])
        self.assertFalse(snap["accounts"][M]["positions"])
        trade = self.tool(snap, "get_trade_history")["result"][0]
        self.assertIn("回退", trade["error"])
        self.assertEqual(trade["filled"], 0)
        normal = self.tick(at("09:32"), 2000)
        self.assertEqual(ai.payload(M, normal, tools=True)[1], {CODE})

    def test_zero_liquidity_cancelled_without_fees(self):
        t = at("09:30")
        self.tick(t)
        self.place(t)
        snapshot = self.tick(at("09:31"), 1050)
        trade = self.tool(snapshot, "get_trade_history")["result"][0]
        self.assertEqual(
            (trade["requested"], trade["filled"], trade["cancelled"]), (1000, 0, 1000)
        )
        self.assertNotIn("commission", trade)
        self.assertEqual(snapshot["accounts"][M]["cash"], INITIAL)

    def test_legacy_drawdown_read_only(self):
        worker = live.Worker(Lock())
        with ledger.database("live", True) as db:
            accounts = json.loads(ledger.latest(db)["accounts"])
            for when, value in [
                ("10:00", 10500000),
                ("10:20", 9800000),
                ("11:00", 10100000),
            ]:
                accounts[M]["equity"] = accounts[M]["cash"] = value
                s = live.begin_day(accounts)
                s["stamp"] = at(when).isoformat()
                db.execute(
                    "INSERT INTO ticks VALUES(?,?,?)",
                    (at(when).isoformat(timespec="minutes"), ledger.encode(s), "[]"),
                )
            db.execute(
                "INSERT INTO days VALUES(?,?,?)",
                (
                    D,
                    ledger.encode({"quotes": {}, "day": D, "level": 6123}),
                    ledger.encode(accounts),
                ),
            )
        with ledger.database("live") as db:
            for _ in range(2):
                day = live.state(db, worker)["days"][-1]
                self.assertEqual(day["risk_samples"], 3)
                r = day["risk"][M]
                self.assertEqual((r["worst_from"], r["worst_at"]), ("10:00", "10:20"))
                self.assertAlmostEqual(r["worst_pct"], -100 * 7 / 105)
            self.assertNotIn("risk", json.loads(ledger.latest(db)["market"]))
            self.assertNotIn("risk", live.last_snapshot(db))
