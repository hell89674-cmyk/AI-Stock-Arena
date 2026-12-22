import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from arena import ai, candles, ledger, research, signals

C = "600036"
M = "DeepSeek"
NOW = datetime.fromisoformat("2026-12-16T10:20:12+08:00")


def snapshot(t=NOW, price=1000, median=0.0, phase="平稳"):
    codes = [C, "600000", "600001"]
    return {
        "stamp": t.isoformat(),
        "quotes": {
            c: {
                "time": t.isoformat(),
                "close": price,
                "prev": 1000,
                "st": False,
                "halted": False,
            }
            for c in codes
        },
        "accounts": {M: {"positions": {C: {}}}},
        "fast": {},
        "paused": [],
        "pulse": {
            "stamp": t.isoformat(),
            "breadth": {"median_pct": median, "phase": phase},
            "groups": dict.fromkeys(codes, "银行"),
        },
    }


class SignalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(tmp.name)))
        candles.initialize()
        self.m = signals.Monitor()

    def test_priority_distinct_events_and_expiry(self):
        e = signals.signal(NOW.isoformat(), "价格唤醒", 2, [C], "price_above", 1000, C)
        urgent = e | {
            "priority": 0,
            "kind": "持仓急跌",
            "test": "price_below",
            "peak": 1016,
        }
        self.m.offer(e)
        self.m.offer(e)
        self.m.offer(urgent)
        self.assertEqual(self.m.state()["queued"], 2)
        self.assertEqual(self.m.take(NOW), urgent)
        self.m.offer(urgent)
        self.assertEqual(self.m.state()["queued"], 1)
        self.m.finish()
        self.assertTrue(self.m.take(NOW + timedelta(seconds=76))["recheck"])

    def test_expired_wait_recheck_and_session_boundary_persist(self):
        ledger.initialize("live")
        self.m.offer(
            signals.signal(NOW.isoformat(), "价格唤醒", 2, [C], "price_above", 1000, C)
        )
        fresh = NOW + timedelta(seconds=76)
        e = self.m.take(fresh)
        self.assertTrue(e["recheck"])
        s = snapshot(fresh)
        self.assertTrue(signals.applies(e, s, s["quotes"], fresh.isoformat()))
        s["quotes"][C]["close"] = 990
        self.assertFalse(signals.applies(e, s, s["quotes"], fresh.isoformat()))
        self.m.finish("行情已解除")
        self.m.offer(
            signals.signal(fresh.isoformat(), "价格唤醒", 2, [C], "price_below", 990, C)
        )
        self.assertIsNone(self.m.take(fresh.replace(hour=13)))
        self.m.flush()
        with ledger.database("live") as db:
            rows = db.execute(
                "SELECT stage,reason FROM signal_log ORDER BY id"
            ).fetchall()
            self.assertEqual(
                [r[0] for r in rows][:5], ["生成", "排队", "过期", "开始", "结束"]
            )
            self.assertEqual(rows[-1][1], "跨交易时段")

    def test_health_warns_without_timeout_and_rejects_late_task(self):
        self.m.offer(
            signals.signal(NOW.isoformat(), "价格唤醒", 2, [C], "price_above", 1000, C)
        )
        first = self.m.take(NOW)
        self.m.check_connection((NOW + timedelta(seconds=200)).isoformat())
        self.assertTrue(self.m.state()["warning"])
        self.assertFalse(self.m.superseded(first))
        sock, loop, task = Mock(), Mock(), Mock()
        loop.is_closed.return_value = task.done.return_value = False
        self.m.transport = (sock, loop, task)
        sock.getsockopt.return_value = 0
        self.m.check_connection(NOW.isoformat())
        loop.call_soon_threadsafe.assert_not_called()
        sock.getsockopt.return_value = 10054
        self.m.check_connection(NOW.isoformat())
        self.m.check_connection(NOW.isoformat())
        loop.call_soon_threadsafe.assert_called_once_with(task.cancel)
        self.assertTrue(self.m.superseded(first))
        self.m.finish()
        self.m.offer(
            signals.signal(NOW.isoformat(), "价格唤醒", 2, [C], "price_above", 1100, C)
        )
        next_task = self.m.take(NOW)
        self.assertTrue(self.m.superseded(first))
        self.assertFalse(self.m.superseded(next_task))

    def price(self, seconds, amount, rule=None):
        t = NOW + timedelta(seconds=seconds)
        s = snapshot(t, amount)
        if rule:
            s["fast"]["wakes"] = {C: [rule]}
            s["accounts"][M]["positions"] = {}
        self.m.prices_changed(s, s["quotes"], s["stamp"])
        return t

    def test_drop_steps_keep_peak_and_coalesce_during_long_thinking(self):
        self.price(0, 1000)
        first = self.m.take(self.price(5, 985))
        self.assertEqual(first["drop_bp"], 150)
        self.price(25, 976)
        self.assertFalse(self.m.pending)
        self.price(65, 975)
        self.price(125, 950)
        self.assertTrue(self.m.superseded(first))
        self.assertEqual(self.m.state()["queued"], 1)
        self.assertEqual(first["value"], 985)
        self.m.finish()
        next_event = self.m.take(self.price(240, 950))
        self.assertTrue(next_event["updated_while_running"])
        self.assertEqual((next_event["value"], next_event["drop_bp"]), (955, 450))
        self.m.finish()
        self.price(245, 960)
        self.price(250, 950)
        self.assertFalse(self.m.pending)
        self.price(255, 1000)
        self.assertEqual(self.m.take(self.price(260, 985))["drop_bp"], 150)

    def test_recovery_cannot_revive_a_superseded_reply(self):
        self.price(0, 1000)
        first = self.m.take(self.price(5, 985))
        self.price(10, 970)
        self.price(15, 1000)
        self.assertFalse(self.m.pending)
        self.assertTrue(self.m.superseded(first))
        self.m.finish()
        fresh = self.m.take(self.price(20, 985))
        self.assertFalse(self.m.superseded(fresh))
        self.assertNotIn("updated_while_running", fresh)

    def test_sector_cooldown_is_per_industry_and_restored(self):
        ledger.initialize("live")

        def rise(industry, seconds):
            return signals.signal(
                (NOW + timedelta(seconds=seconds)).isoformat(),
                "行业拉升",
                2,
                [C],
                "sector_above",
                1,
                industry=industry,
            )

        first = rise("银行", 0)
        ai.reserve(M, NOW, event=first)
        with ledger.database("live") as db:
            self.m.restore(db, NOW + timedelta(seconds=10))
        self.m.offer(rise("银行", 119))
        self.m.offer(rise("汽车", 119))
        self.assertEqual(self.m.state()["queued"], 1)
        self.assertEqual(self.m.take(NOW + timedelta(seconds=119))["industry"], "汽车")
        self.m.finish()
        self.m.offer(rise("银行", 120))
        self.assertEqual(self.m.take(NOW + timedelta(seconds=120))["industry"], "银行")

    def test_price_wake_requires_reentry_not_rule_refresh_or_missing_tick(self):
        rule = {
            "symbol": C,
            "type": "price_below",
            "value": 990,
            "authorized": NOW.isoformat(),
        }
        first = self.m.take(self.price(5, 990, rule))
        self.m.finish()
        self.m.prices_changed(snapshot(), {}, NOW.isoformat())
        rule = rule | {"authorized": (NOW + timedelta(seconds=7)).isoformat()}
        self.price(10, 989, rule)
        self.price(350, 980, rule)
        self.assertFalse(self.m.pending)
        self.price(355, 991, rule)
        e = self.m.take(self.price(360, 990, rule))
        self.assertNotEqual(e["at"], first["at"])

    def test_phase_changes_and_industry_cooldown_are_independent(self):
        prior = snapshot()
        for i, phase in enumerate(["冰点", "修复", "冰点"], 1):
            t = NOW + timedelta(minutes=i)
            s = snapshot(t, 1000 + i * 12, phase=phase)
            self.m.minute(s, prior, [])
            self.assertEqual(self.m.take(t)["value"], phase)
            self.m.finish()
            if i == 2:
                self.assertFalse(self.m.pending)
            else:
                self.assertEqual(self.m.take(t)["industry"], "银行")
                self.m.finish()
            prior = s
        self.assertEqual(self.m.state()["sector_cooldown"], 120)
        self.assertNotIn("cooldown", self.m.state())

    def test_market_worsens_in_small_steps_and_recovers(self):
        prior = snapshot()
        for i, (pct, want) in enumerate(
            [
                (-0.8, -0.8),
                (-1.29, None),
                (-1.3, -1.3),
                (-1.2, None),
                (-1.3, None),
                (-0.1, None),
                (-0.9, -0.9),
            ],
            1,
        ):
            t = NOW + timedelta(minutes=i)
            s = snapshot(t, median=pct)
            self.m.minute(s, prior, [])
            if want is None:
                self.assertFalse(self.m.pending)
            else:
                event = self.m.take(t)
                self.assertEqual(event["value"], want)
                self.assertTrue(signals.applies(event, s, s["quotes"], s["stamp"]))
                self.m.finish()
            prior = s

    def test_custom_volume_levels_rearm_only_on_actual_recovery(self):
        for i, (ratio, want) in enumerate(
            [
                (250, 2.5),
                (349, None),
                (350, 3.5),
                (None, None),
                (350, None),
                (570, 5.5),
                (249, None),
                (251, 2.5),
            ]
        ):
            t = NOW + timedelta(minutes=i)
            s = snapshot(t)
            s["fast"]["wakes"] = {
                C: [{"symbol": C, "type": "volume_ratio_above", "value": 2.5}]
            }
            s["factors"] = {C: [1, None, None, ratio]}
            self.m.minute(s, None, [])
            if want is None:
                self.assertFalse(self.m.pending)
            else:
                event = self.m.take(t)
                self.assertEqual(event["value"], want)
                self.assertTrue(signals.applies(event, s, s["quotes"], s["stamp"]))
                self.m.finish()

    def test_breakout_waits_for_price_retracement_even_if_range_moves(self):
        bars = [
            candles.Bar(
                (NOW - timedelta(minutes=n)).strftime("%Y-%m-%d %H:%M"),
                1000,
                1000,
                999,
                1000,
                100,
                None,
            )
            for n in range(1, 16)
        ]
        candles.store(C, 1, bars, NOW)
        for i, (price, want) in enumerate(
            [(1005, 1005), (1008, None), (1020, None), (1000, None), (1030, 1026)]
        ):
            t = NOW + timedelta(minutes=i)
            self.m.minute(snapshot(t, price), None, [])
            if want is not None:
                self.assertEqual(self.m.take(t)["value"], want)
                self.m.finish()
            else:
                self.assertFalse(self.m.pending)
            candles.store(
                C,
                1,
                [
                    candles.Bar(
                        t.strftime("%Y-%m-%d %H:%M"),
                        price,
                        price,
                        price,
                        price,
                        100,
                        None,
                    )
                ],
                t,
            )

    def test_all_new_announcement_ids_once_including_after_restart(self):
        research.initialize()
        ledger.initialize("live")
        items = [
            {
                "id": str(n),
                "source": "测试",
                "url": "local",
                "published": NOW.isoformat(),
                "data": {"title": "同标题", "category": "风险"},
            }
            for n in [1, 2]
        ]
        with ledger.database("research", True) as db:
            research.write(db, C, "announcement", items, NOW.isoformat(), None)
        self.m.minute(snapshot(), None, [])
        self.assertEqual(self.m.state()["queued"], 2)
        for n in [1, 2]:
            t = NOW + timedelta(seconds=n)
            event = self.m.take(t)
            self.assertEqual(event["item"], str(n))
            ai.reserve(M, t, event=event)
            self.m.finish()
        self.m = signals.Monitor()
        with ledger.database("live") as db:
            self.m.restore(db, NOW + timedelta(seconds=20))
        self.m.minute(snapshot(NOW + timedelta(minutes=1)), None, [])
        self.assertFalse(self.m.pending)

    def test_rolling_peak_and_price_reversal(self):
        s = snapshot()
        self.m.prices_changed(s, s["quotes"], s["stamp"])
        later = NOW + timedelta(seconds=60)
        down = snapshot(later, 985)
        self.m.prices_changed(down, down["quotes"], down["stamp"])
        e = self.m.take(later)
        self.assertEqual(e["kind"], "持仓急跌")
        self.assertTrue(signals.applies(e, down, down["quotes"], down["stamp"]))
        down["quotes"][C]["close"] = 986
        self.assertFalse(signals.applies(e, down, down["quotes"], down["stamp"]))

    def test_breadth_phase_sector_and_volume_recheck(self):
        prior = snapshot(NOW - timedelta(minutes=1))
        s = snapshot(price=1012, median=-0.9, phase="退潮")
        s["factors"] = {C: [1, None, None, 310]}
        self.m.minute(s, prior, [])
        events = list(self.m.pending.values())
        self.assertEqual(
            {e["kind"] for e in events},
            {"全池急跌", "情绪切换", "行业拉升", "异常放量"},
        )
        for e in events:
            self.assertTrue(signals.applies(e, s, s["quotes"], s["stamp"]))
            released = snapshot()
            self.assertFalse(
                signals.applies(e, released, released["quotes"], s["stamp"])
            )
        self.assertEqual(self.m.take(NOW)["kind"], "全池急跌")

    def test_only_visible_completed_bars_and_current_factors(self):
        s = snapshot(price=1005)
        s["factors"] = {C: [2, None, None, 500]}
        bars = [
            candles.Bar(
                (NOW - timedelta(minutes=n)).strftime("%Y-%m-%d %H:%M"),
                1000,
                1000,
                999,
                1000,
                100,
                None,
            )
            for n in range(1, 16)
        ]
        candles.store(C, 1, bars[:-1], NOW - timedelta(seconds=5))
        candles.store(C, 1, bars[-1:], NOW + timedelta(seconds=1))
        self.m.minute(s, None, [])
        self.assertFalse(self.m.pending)
        s = snapshot(NOW + timedelta(seconds=2), price=1005)
        self.m.minute(s, None, [])
        self.assertEqual(self.m.take(NOW + timedelta(seconds=2))["kind"], "区间突破")

    def test_only_visible_disclosures_at_reopening(self):
        research.initialize()
        t = NOW.replace(hour=13, minute=0)
        items = [
            {
                "id": str(n),
                "source": "测试",
                "url": "local",
                "published": (t + timedelta(minutes=n)).isoformat(),
                "data": {"title": str(n), "category": "减持"},
            }
            for n in [-20, 5]
        ]
        with ledger.database("research", True) as db:
            research.write(
                db,
                C,
                "announcement",
                items,
                (t - timedelta(minutes=15)).isoformat(),
                None,
            )
        self.m.minute(snapshot(t), None, [])
        e = self.m.take(t)
        self.assertEqual(e["value"], "-20")
        late = snapshot(t + timedelta(minutes=31))
        self.assertFalse(signals.applies(e, late, late["quotes"], late["stamp"]))

    def test_only_on_session_no_leap_over_lunch(self):
        prior = snapshot(NOW.replace(hour=11, minute=29))
        t = NOW.replace(hour=13, minute=0)
        self.m.minute(snapshot(t, 1020, -2, "退潮"), prior, [])
        self.assertFalse(self.m.pending)
        e = signals.signal(prior["stamp"], "价格唤醒", 2, [C], "price_above", 1000, C)
        self.m.offer(e)
        self.assertIsNone(self.m.take(t))
        self.assertFalse(
            signals.applies(e, snapshot(t), snapshot(t)["quotes"], t.isoformat())
        )
