import asyncio
import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arena import ai, candles, ledger, main
from arena import feedback as f
from arena import strategy as st

A = "000063"
B = "002001"
FRI = "2026-12-18"
MON = "2026-12-21"


def t(day=FRI, hm="10:00"):
    return day + "T" + hm + ":00.000000+08:00"


def sample(day, i, pct):
    return {
        "id": str(i),
        "day": day,
        "intent": "建仓",
        "feedback": {
            "30m": {"seen": t(day), "direction_pct": pct, "end": day + " 10:30"}
        },
    }


class StrategyTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(tmp.name)))
        self.clock = self.enterContext(
            patch.object(
                ledger, "now", return_value=datetime.fromisoformat(t(hm="19:00"))
            )
        )
        ledger.initialize("live")
        candles.initialize()
        st.initialize()
        self.topic = {"intent": "建仓", "window": "30m"}
        self.train = [
            sample(day, i, 1) for i, day in enumerate(["2026-12-17", FRI, FRI])
        ]
        self.s = {
            "stamp": t(hm="19:00"),
            "quotes": {A: {}},
            "pulse": {"breadth": {"phase": "分歧"}, "groups": {A: "通信"}},
        }

    def query(self, name, **args):
        return st.execute({"name": name, "arguments": json.dumps(args)}, self.s, {A})

    def fixture(self):
        e = {
            "model": "DeepSeek",
            "symbol": A,
            "intent": "建仓",
            "side": "BUY",
            "quantity": 100,
            "price": 1000,
            "commission": 500,
            "transfer": 1,
            "stamp": 0,
            "reason": "理由",
            "day": FRI,
            "decided": t(hm="10:01"),
        }
        plan = {
            "orders": [
                {
                    "symbol": A,
                    "side": "BUY",
                    "intent": "建仓",
                    "strategy": {"horizon": "3日"},
                    "quantity": 100,
                    "reason": "理由",
                }
            ],
            "summary": "测试",
        }
        with ledger.database("live", True) as db:
            for day, eq, level, when in [
                ("2026-12-17", 100000, 100, "18:00"),
                (FRI, 102000, 101, "18:10"),
            ]:
                db.execute(
                    "insert into days values(?,?,?)",
                    (
                        day,
                        ledger.encode({"level": level, "settled_at": t(day, when)}),
                        ledger.encode({"DeepSeek": {"equity": eq}}),
                    ),
                )
            snap = {"stamp": t(), "pulse": self.s["pulse"]}
            db.execute(
                "insert into ticks values(?,?,?)",
                (FRI + "T10:00+08:00", ledger.encode(snap), "[]"),
            )
            db.execute(
                "insert into fast_ticks values(?,?,?)",
                (t(hm="10:02"), "{}", ledger.encode([e])),
            )
            db.execute(
                "insert into fast_ticks values(?,?,?)",
                (
                    t(hm="10:03"),
                    "{}",
                    ledger.encode([e | {"symbol": B, "price": None, "error": "拒绝"}]),
                ),
            )
            for prefix in ["", "test_"]:
                ref = prefix + FRI + "T10:00+08:00_DeepSeek"
                db.execute(
                    "insert into ai_calls values(?,?,?,?,?,?)",
                    (ref, FRI, "DeepSeek", "mock", t(), 1),
                )
                db.execute(
                    "insert into ai_answers values(?,?,?,?,?)",
                    (
                        ref,
                        e["decided"],
                        "完成",
                        '{"cost_units":50000000}',
                        ledger.encode(plan),
                    ),
                )
        candles.store(
            A,
            1,
            [candles.Bar(FRI + " 10:32", 1000, 1020, 1000, 1020, 200, None)],
            datetime.fromisoformat(t(hm="10:36")),
        )

    def test_calendar(self):
        days = [FRI, MON, "2026-12-22", "2026-12-23"]
        self.assertEqual(f.horizon(t(hm="11:15"), days, "30m"), FRI + " 13:15")
        self.assertEqual(f.horizon(t(hm="14:29"), days, "30m"), FRI + " 15:00")
        self.assertEqual(f.horizon(t(hm="14:45"), days, "30m"), MON + " 09:45")
        self.assertEqual(f.horizon(t(), days, "3d"), days[3] + " 15:00")
        self.assertIsNone(f.horizon(t(), days, "20d"))

    def test_time_boundaries_and_replay(self):
        self.fixture()
        self.assertFalse(f.snapshot(t())["plans"])
        self.assertFalse(f.snapshot(t(hm="10:01"))["records"])
        first = f.snapshot(t(hm="10:03"))
        self.assertEqual(first["records"][0]["feedback"]["30m"]["state"], "待观察")
        self.assertNotIn("feedback", first["records"][1])
        self.assertEqual(
            f.snapshot(t(hm="10:35"))["records"][0]["feedback"]["30m"]["state"],
            "缺行情",
        )
        self.assertEqual(
            f.snapshot(t(hm="10:36"))["records"][0]["feedback"]["30m"]["direction_pct"],
            2,
        )
        self.assertNotIn("gain_pct", f.snapshot(t(hm="18:09"))["performance"])
        with patch.object(main, "group_worker") as worker:
            worker.return_value.layered = False
            dashboard = main.strategy_analysis()
        self.assertEqual(dashboard["cycles"][0]["qty"], 100)
        self.assertEqual(len(dashboard["plans"]), 1)
        p = dashboard["performance"]
        self.assertEqual(
            (
                p["api_yuan"],
                p["calls"],
                p["gain_pct"],
                p["excess_pct"],
                p["fees"],
                p["fills"],
            ),
            (0.5, 1, 2, 1, 501, 1),
        )
        self.assertEqual(first, f.snapshot(t(hm="10:03")))

    def test_measure_sell_no_substitute(self):
        self.fixture()
        trade = {"side": "SELL", "symbol": A, "price": 1000, "seen": t(hm="10:02")}
        with ledger.database("candles") as db:
            self.assertEqual(
                f.measure(db, trade, [FRI], t(hm="14:00"), "30m")["direction_pct"], -2
            )
            trade["seen"] = t(hm="10:01")
            self.assertEqual(
                f.measure(db, trade, [FRI], t(hm="14:00"), "30m")["state"], "缺行情"
            )

    def test_fifo_isolated_partial(self):
        buy = {
            "intent": "做T买入",
            "side": "BUY",
            "symbol": A,
            "day": FRI,
            "qty": 200,
            "price": 1000,
            "fees": 500,
        }
        sell = buy | {
            "intent": "做T卖出",
            "side": "SELL",
            "qty": 100,
            "price": 1020,
            "fees": 600,
        }
        self.assertEqual(
            f.t_profit([buy, sell]), {"paired": 100, "net": 1150, "unpaired": 100}
        )
        self.assertEqual(f.t_profit([sell, buy])["net"], 1150)
        self.assertIsNone(
            f.t_profit(
                [
                    buy,
                    sell | {"symbol": B},
                    sell | {"day": MON},
                    sell | {"intent": "减仓"},
                ]
            )["net"]
        )

    def test_candidate_evidence_and_validation(self):
        self.assertFalse(st.propose(self.train[:2], self.topic, t(), "test")["saved"])
        self.assertTrue(
            st.propose(self.train, self.topic, t(hm="19:00"), "test")["saved"]
        )
        self.assertFalse(
            st.propose(self.train, self.topic, t(hm="19:00"), "test")["saved"]
        )
        self.assertEqual(st.lessons(t()), [])
        self.assertEqual(st.hints(self.s), [])
        future = t("2026-12-23", "19:00")
        self.clock.return_value = datetime.fromisoformat(future)
        new = [
            sample(day, 10 + i, pct)
            for i, (day, pct) in enumerate(
                [
                    (MON, 1),
                    (MON, 1),
                    ("2026-12-22", -1),
                    ("2026-12-22", 1),
                    ("2026-12-23", 1),
                ]
            )
        ]
        st.validate(self.train + new[:4], future)
        self.assertFalse(st.lessons(future, verified=True))
        st.validate(self.train + new, future)
        self.assertFalse(st.hints(self.s))
        verified = st.lessons(future, verified=True)[0]
        self.assertEqual(verified["validation"]["n"], 5)
        self.assertEqual(verified["train"]["samples"][0]["id"], "0")
        self.assertTrue(st.hints({"stamp": future}))
        self.assertEqual(
            st.propose(self.train + new, self.topic, future, "test")["version"], 2
        )
        with ledger.database("strategy", True) as db:
            for stmt in [
                "delete from lessons",
                "update lessons set body='{}'",
                "insert or replace into lessons select * from lessons",
            ]:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(stmt)

    def test_failed_validation_excluded_and_weekend(self):
        st.propose(self.train, self.topic, t(hm="19:00"), "test")
        at = t("2026-12-23", "19:00")
        self.clock.return_value = datetime.fromisoformat(at)
        st.validate(
            [
                sample(day, i, -1)
                for i, day in enumerate(
                    [MON, MON, "2026-12-22", "2026-12-23", "2026-12-23"]
                )
            ],
            at,
        )
        self.assertFalse(st.lessons(at)[0]["validation"]["passed"])
        self.assertFalse(st.hints({"stamp": at}))
        with patch.object(f, "snapshot") as snap:
            st.maintain(datetime.fromisoformat(t("2026-12-19")))
            snap.assert_not_called()

    def test_tool_scope_and_results(self):
        self.fixture()
        self.assertIn("error", self.query("get_trading_plan", symbol=B))
        self.assertIn("error", self.query("get_strategy_performance", at="2099-04-12"))
        self.assertIn(
            "error", self.query("save_strategy_memory", **self.topic, reason="external")
        )
        self.assertEqual(
            self.query("get_trading_plan", symbol=A)["result"]["first_buy"]["strategy"][
                "horizon"
            ],
            "3日",
        )
        self.assertEqual(
            len(self.query("get_similar_trades", symbol=A, intent="建仓")["result"]), 1
        )
        self.assertEqual(
            self.query("get_similar_trades", symbol=A, intent="止损")["result"], []
        )
        self.assertEqual(
            self.query("get_decision_feedback")["result"][0]["feedback"]["1d"]["state"],
            "待观察",
        )
        self.assertFalse(
            self.query("save_strategy_memory", **self.topic)["result"]["saved"]
        )

    def test_once_per_review_and_no_future_candidates(self):
        self.fixture()
        self.assertFalse(st.propose(self.train, self.topic, t(), "test")["saved"])
        with ledger.database("live", True) as db:
            db.execute(
                "insert into reviews values(?,?,?,?,?)",
                (FRI, t(hm="18:15"), "{}", None, "test"),
            )
        records = [x | {"qty": 100} for x in self.train]
        with patch.object(f, "snapshot", return_value={"records": records}) as snapshot:
            st.maintain(ledger.now())
            st.maintain(ledger.now())
            snapshot.assert_called_once()
        self.assertEqual(len(st.lessons(t(hm="19:00"))), 1)
        self.assertFalse(st.hints(self.s))

    def test_model_dispatch(self):
        self.fixture()
        name = "get_strategy_performance"
        body = {
            "tools": [st.schema(name)],
            "model": "mock",
            "messages": [
                {"role": "system", "content": ""},
                {"role": "user", "content": "{}"},
            ],
        }
        call = {"id": "1", "function": {"name": name, "arguments": "{}"}}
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
                    self.s,
                )
            )
            self.assertEqual(mock.call_args.args[-1], "策略续答")
        self.assertEqual(usage["strategy_queries"][0]["name"], name)
        self.assertNotIn("result", usage["strategy_queries"][0])
        self.assertIn(
            "strategy_data",
            ai.final_request(body, [self.query(name)])["messages"][1]["content"],
        )
