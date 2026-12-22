import asyncio
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_fast as ft

from arena import ai, ledger, live, review, strategy
from arena import holding_plans as hp

C, M, at = ft.C, ft.M, ft.at
RULES = {
    "review_at": ft.DAY + " 10:00",
    "verify": {"price_gte": 1020, "volume_ratio_gte": 1.5},
    "invalidate": {"price_lte": 970},
}
PLAN = ft.BUY["strategy"] | RULES
UPDATE = {"symbol": C, "reason": "量能转弱，提前复核", "strategy": PLAN}


def revise(update=UPDATE, **fields):
    answer = ft.reply()
    msg = answer["choices"][0]["message"]
    msg["content"] = ledger.encode(
        json.loads(msg["content"]) | {"plan_updates": [update]} | fields
    )
    return answer


def view(stamp):
    with ledger.database("live") as db:
        frozen = live.last_snapshot(db, cutoff=stamp) or {}
        return hp.dashboard(db, frozen, stamp)


class HoldingPlans(unittest.TestCase):
    def setUp(self):
        self.f = ft.FastTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_partial_entry_revision_cutoff_and_immutable_restart(self):
        self.f.buy()
        self.assertEqual(view(at("09:30:24").isoformat()), [])
        stamp = at("09:30:25").isoformat()
        entry = view(stamp)[0]
        self.assertEqual(
            (entry["qty"], entry["available"], entry["status"]), (300, 0, "文字待复核")
        )
        before = self.f.minute(at("09:32:08"), 6000)
        self.assertEqual(self.f.send(before, revise())[0], "提出计划调整")
        self.assertEqual(
            view(at("09:32:12").isoformat())[0]["current"], entry["current"]
        )
        after = self.f.quick(at("09:32:15"), 6200)
        self.assertEqual(after["fast"]["pending"], {})
        self.assertEqual(after["fast"]["rules"], {})
        self.assertEqual(after["accounts"], before["accounts"])
        self.assertEqual(len(self.f.events()), 1)
        self.f.worker = self.f.restart()
        self.f.quick(at("09:32:20"), 6300)
        revised = view(at("09:32:21").isoformat())[0]
        self.assertEqual([e["kind"] for e in revised["history"]], ["建仓", "调整计划"])
        self.assertEqual(revised["current"]["strategy"], PLAN)
        self.assertEqual(view(stamp)[0], entry)
        with ledger.database("live", True) as db:
            for op in (
                "delete from plan_changes",
                "update plan_changes set body='{}'",
                "insert or replace into plan_changes select * from plan_changes",
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(op)

    def test_duplicate_unknown_and_conflicting_changes(self):
        s = self.f.minute(at("09:30:12"))
        with self.assertRaises(ai.ExitError):
            ai.parse(revise(), {C}, s)
        s["accounts"][M]["positions"][C] = {"qty": 100, "cost": 100000}
        for answer in (
            revise(plan_updates=[UPDATE, UPDATE]),
            revise(orders=[ft.BUY]),
            revise(UPDATE | {"symbol": "000001"}),
        ):
            with self.assertRaises(ai.ExitError):
                ai.parse(answer, {C}, s)
        with self.assertRaises(ai.ExitError):
            ai.parse(revise(), set(), s)
        s["fast"]["pending"][C] = ft.BUY
        with self.assertRaises(ai.ExitError):
            ai.parse(revise(), {C}, s)

    def test_typed_thresholds_and_review_deadlines(self):
        s = self.f.minute(at("09:30:12"))
        for bad in (
            {"verify": {}},
            {"verify": {"price_gte": 10.5}},
            {"verify": {"price_lte": -1}},
            {"invalidate": {"price_lte": 950, "price_gte": 900}},
            {"verify": {"volume_ratio_gte": "2.0"}},
            {"verify": {"buy": True}},
            {"review_at": ft.DAY + " 09:29"},
            {"review_at": "2026-02-29 13:00"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ai.parse(ft.reply([ft.BUY | {"strategy": PLAN | bad}]), {C}, s)
        plan = ai.parse(ft.reply([ft.BUY | {"strategy": PLAN}]), {C}, s)
        self.assertEqual(plan["orders"][0]["strategy"], PLAN)

    def test_price_volume_time_and_missing_data_never_create_orders(self):
        s = self.f.minute(at("09:30:12"))
        self.f.send(s, ft.reply([ft.BUY | {"strategy": PLAN}]))
        self.f.quick(at("09:30:20"), 5000)
        self.f.quick(at("09:30:25"), 5500)
        s = self.f.minute(at("09:32:08"), 6000, 1020)
        cycle = view(s["stamp"])[0]
        self.assertEqual(cycle["status"], "数据不足")
        s["factors"] = {C: [1, 0, 0, 150, 0, 0]}
        self.assertTrue(hp.assess(cycle, s, s["stamp"])["verified"])
        s["factors"][C][3] = 149
        self.assertFalse(hp.assess(cycle, s, s["stamp"])["verified"])
        s["factors"][C][0] = 3
        self.assertIsNone(hp.assess(cycle, s, s["stamp"])["verified"])
        s["quotes"][C]["time"] = at("09:32:09").isoformat()
        self.assertIsNone(hp.assess(cycle, s, s["stamp"])["price"])
        s = self.f.minute(at("10:00:08"), 7000, 965)
        note = hp.reminders(s)[C]
        self.assertTrue(note["到期"] and note["失效"])
        self.assertEqual(s["books"][M]["available"].get(C, 0), 0)
        with patch.object(ai, "complete", return_value=(ft.reply(), None)) as model:
            asyncio.run(ai.ask(M, "mock", s, at("10:00:08")))
            body = model.call_args.args[2]
            self.assertEqual(
                json.loads(body["messages"][1]["content"])["持仓计划提示"][C], note
            )
            self.assertEqual(model.call_count, 1)
        self.f.quick(at("10:00:15"), 7500, 965)
        self.assertEqual(len(self.f.events()), 1)
        nxt = self.f.minute(at("09:30:12", ft.NEXT), 1000, 1000)
        self.assertEqual(hp.reminders(nxt)[C]["状态"], "到期待复核")
        self.assertFalse(nxt["fast"]["rules"])

    def test_reduction_exit_reentry_and_tool_scope(self):
        self.f.buy()
        self.f.worker.calendar["2026-12-18"] = True
        for hm, order, qty in [
            ("09:30", ft.BUY | {"intent": "加仓", "quantity": 100}, 100),
            ("09:32", ft.SELL, 100),
            ("09:34", ft.SELL | {"quantity": 300}, 300),
            ("09:36", ft.BUY | {"reason": "二次建仓"}, 200),
        ]:
            day = ft.NEXT if hm in ("09:30", "09:32") else "2026-12-18"
            s = self.f.minute(at(hm + ":08", day), 1000 + int(hm[-2:]) * 1000)
            vol = s["quotes"][C]["volume"]
            self.f.send(s, ft.reply([order]))
            self.f.quick(at(hm + ":15", day), vol + 100)
            self.f.quick(at(hm + ":20", day), vol + 100 + qty)
        s = self.f.minute(at("09:38:08", "2026-12-18"), 39000)
        old, new = view(s["stamp"])
        self.assertEqual(
            [x["kind"] for x in old["history"]], ["建仓", "加仓", "减仓", "清仓"]
        )
        self.assertEqual((old["qty"], old["status"], new["qty"]), (0, "已清仓", 200))
        fn = {"name": "get_trading_plan", "arguments": ledger.encode({"symbol": C})}
        result = strategy.execute(fn, s, {C})["result"]
        self.assertEqual(result["first_buy"]["reason"], "二次建仓")
        self.assertEqual(result["cycle"]["id"], new["id"])
        self.assertEqual(len(result["execution"]), 1)

    def test_rejected_sell_and_unfilled_order_do_not_start_cycles(self):
        s = self.f.minute(at("09:30:12"))
        self.f.send(s, ft.reply([ft.SELL]))
        self.f.quick(at("09:30:20"), 1200)
        self.f.quick(at("09:30:25"), 1300)
        self.assertIn("error", self.f.events()[0])
        s = self.f.minute(at("09:32:08"), 1500)
        self.f.send(s, ft.reply([ft.BUY]))
        self.f.quick(at("09:32:14"), 1800)
        self.assertEqual(view(at("09:32:16").isoformat()), [])

    def test_late_revisions_do_not_overwrite_or_authorize(self):
        self.f.buy()
        s = self.f.minute(at("09:32:08"), 6000)
        self.f.send(s, revise())
        self.f.quick(at("09:32:15"), 6200)
        old = s | {
            "stamp": at("09:32:09").isoformat(),
            "market_stamp": s["stamp"],
            "event": self.f.event(s)["event"],
        }
        self.f.send(old, revise(UPDATE | {"reason": "过期修订"}), seconds=20)
        self.f.quick(at("09:32:35"), 7000)
        row = view(at("09:32:35").isoformat())[0]
        self.assertEqual(row["current"]["reason"], UPDATE["reason"])
        self.assertIsNone(row["authorized"])
        s = self.f.minute(at("09:34:08"), 7800)
        self.assertEqual(hp.reminders(s)[C]["最新计划"], PLAN)
        self.f.send(s, revise())
        self.f.quick(at("09:35:30"), 8300)
        self.assertEqual(len(view(at("09:35:30").isoformat())[0]["history"]), 2)

    def test_branch_isolation_and_rules_separate(self):
        self.f.protect()
        t = at("09:30:21", ft.NEXT).isoformat()
        self.assertEqual(view(t)[0]["authorized"]["stop"], 980)
        self.assertIsNone(view(at("14:57:00", ft.NEXT).isoformat())[0]["authorized"])
        (ledger.DATA / "6d").mkdir()
        with ledger.branch(True):
            ledger.initialize("live")
            self.assertEqual(view(t), [])
        self.assertEqual(view(t)[0]["qty"], 300)

    def test_revise_with_protection_and_daily_review(self):
        self.f.protect()
        change = UPDATE | {"strategy": PLAN | {"review_at": ft.NEXT + " 13:40"}}
        snapshot = self.f.minute(at("09:32:08", ft.NEXT), 2000)
        self.assertEqual(self.f.send(snapshot, revise(change))[0], "提出计划调整")
        self.f.quick(at("09:32:15", ft.NEXT), 2100)
        t = at("09:32:16", ft.NEXT).isoformat()
        row = view(t)[0]
        self.assertEqual(row["authorized"]["stop"], 980)
        self.assertEqual(row["current"]["strategy"]["invalidate"]["price_lte"], 970)
        self.assertFalse(row["due"])
        prior = {"positions": {}}

        def review_data(day):
            return json.loads(
                review.request_body(day, {}, prior, [], [])["messages"][1]["content"]
            )

        self.assertNotIn(UPDATE["reason"], str(review_data(ft.DAY)))
        self.assertIn(UPDATE["reason"], str(review_data(ft.NEXT)))

    def test_long_revision_preserves_original_but_limits_reminder(self):
        self.f.buy()
        s = self.f.minute(at("09:32:08"), 6000)
        reason = "观察最新量价，暂不调整仓位。" * 14
        with self.assertRaises(ValueError):
            ai.parse(revise(UPDATE | {"reason": "  "}), {C}, s)
        with self.assertRaises(ValueError):
            ai.parse(ft.reply([ft.BUY | {"reason": reason}]), {C}, s)
        self.assertEqual(
            self.f.send(s, revise(UPDATE | {"reason": reason}))[0], "提出计划调整"
        )
        self.f.quick(at("09:32:15"), 6200)
        fresh = self.f.minute(at("09:34:08"), 6700)
        self.assertEqual(view(fresh["stamp"])[0]["current"]["reason"], reason)
        self.assertEqual(hp.reminders(fresh)[C]["修订原因"], reason[:119] + "…")
        self.assertFalse(fresh["fast"]["rules"])

    def test_revision_deviation_reaches_history_and_next_decision_only(self):
        self.f.buy()
        s = self.f.minute(at("09:32:08"), 6000)
        note = "突破原区间，重新评估"
        for fields in ({"deviation": "长" * 61}, {"deviation": " "}, {"execute": True}):
            with self.assertRaises(ValueError):
                ai.parse(revise(UPDATE | fields), {C}, s)
        self.assertEqual(
            self.f.send(s, revise(UPDATE | {"deviation": note}))[0], "提出计划调整"
        )
        self.f.quick(at("09:32:15"), 6200)
        self.assertNotIn(C, hp.reminders(s))
        fresh = self.f.minute(at("09:34:08"), 6700)
        self.assertEqual(view(fresh["stamp"])[0]["current"]["deviation"], note)
        self.assertEqual(hp.reminders(fresh)[C]["偏离原因"], note)
        self.assertEqual(len(self.f.events()), 1)
        self.assertFalse(fresh["fast"]["rules"])

    def test_longer_revision_text_preserved_without_relaxing_order_validation(self):
        self.f.buy()
        s = self.f.minute(at("09:32:08"), 6000)
        text = "突破后等待量能确认" * 7
        revised = PLAN | {"take_profit": text}
        parsed = ai.parse(revise(UPDATE | {"strategy": revised}), {C}, s)
        self.assertEqual(parsed["plan_updates"][0]["strategy"]["take_profit"], text)
        with self.assertRaises(ValueError):
            ai.parse(ft.reply([ft.BUY | {"strategy": revised}]), {C}, s)
        with self.assertRaises(ValueError):
            ai.parse(
                revise(UPDATE | {"strategy": PLAN | {"stop_loss": "长" * 97}}), {C}, s
            )

    def test_unhealthy_quote_cannot_accept_revision(self):
        self.f.buy()
        s = self.f.minute(at("09:32:08"), 6000)
        self.f.send(s, revise())
        self.f.quick(at("09:32:15"), 6200, lag=16)
        self.f.quick(at("09:32:20"), 6300)
        self.assertEqual(len(view(at("09:32:21").isoformat())[0]["history"]), 1)

    def test_revision_arriving_after_exit_is_not_applied(self):
        self.f.protect()
        s = self.f.minute(at("09:32:08", ft.NEXT), 2000)
        self.f.quick(at("09:32:10", ft.NEXT), 2500, 975)
        self.f.quick(at("09:32:15", ft.NEXT), 2700, 970)
        change = UPDATE | {"strategy": PLAN | {"review_at": ft.NEXT + " 13:40"}}
        self.f.send(s, revise(change), seconds=14)
        self.f.quick(at("09:32:25", ft.NEXT), 2900, 970)
        row = view(at("09:32:26", ft.NEXT).isoformat())[0]
        self.assertEqual([x["kind"] for x in row["history"]], ["建仓", "减仓"])
        self.assertEqual(row["qty"], 200)
