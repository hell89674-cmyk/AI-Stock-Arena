import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from arena import ledger, quant
from arena.engine import INITIAL

CODE = "600036"


def market_day(day="2026-11-03"):
    return {
        "day": day,
        "level": 6000,
        "quotes": {
            CODE: {
                "prev": 1000,
                "close": 1000,
                "open": 1000,
                "halted": False,
                "st": False,
            }
        },
        "bars": {CODE: [[1000, 1000, 10000] for _ in range(48)]},
    }


def account():
    return {
        "cash": INITIAL - 500000,
        "equity": INITIAL,
        "positions": {CODE: {"qty": 500, "cost": 500000}},
    }


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.day = market_day()
        self.bars = self.day["bars"][CODE]
        self.a = account()

    def play(self, model="GPT"):
        return quant.run_session(self.a, model, self.day["quotes"], self.day["bars"])

    def test_t_and_fees(self):
        self.bars[2][1] = 990
        self.bars[4][0] = 989
        events = self.play()
        self.assertEqual([e[0] for e in events], ["09:45", "10:00"])
        self.assertEqual(events[0][2][0]["filled_at"], "09:50")
        self.assertEqual(events[0][2][0]["price"], 989)
        self.assertEqual(events[-1][2][0]["pair_net"], 4400 - 1000 - 8 - 200)
        self.assertEqual(self.a["equity"] - INITIAL, events[-1][2][0]["pair_net"])
        self.assertEqual(self.a["positions"][CODE]["qty"], 500)

    def test_reverse_t_after_lunch(self):
        self.bars[23][1] = 1010
        self.bars[25][0] = 1011
        events = self.play("DeepSeek")
        self.assertEqual([r[1][0]["side"] for r in events], ["SELL", "BUY"])
        self.assertEqual(events[0][0], "11:30")
        self.assertEqual(events[0][2][0]["filled_at"], "13:05")
        self.assertEqual(self.a["equity"] - INITIAL, events[-1][2][0]["pair_net"])

    def test_initial_purchase_not_sellable(self):
        self.a = {"cash": INITIAL, "positions": {}}
        self.bars[5][1] = 1030
        events = self.play("DeepSeek")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1][0]["side"], "BUY")

    def test_future_data_cannot_affect_signal(self):
        self.bars[2][1] = 990
        first = self.play()[0]
        self.day["quotes"][CODE]["close"] = 900
        self.bars[5][1] = 904
        self.a = account()
        self.assertEqual(first, self.play()[0])

    def test_rejected_open_has_no_pair(self):
        self.bars[2][1] = 1010
        self.bars[4][0] = 900
        result = self.play("DeepSeek")
        self.assertEqual(len(result), 1)
        self.assertIn("跌停", result[0][2][0]["error"])
        self.assertEqual(self.a, account())

    def test_replay_once(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(ledger, "DATA", Path(tmp)),
            patch.object(
                ledger, "now", return_value=datetime(2026, 11, 4, 20, tzinfo=ledger.CN)
            ),
        ):
            folder = Path(tmp) / "bars"
            folder.mkdir()
            for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"):
                (folder / (day + ".json")).write_text(ledger.encode(market_day(day)))
            ledger.initialize("quant")
            with ledger.database("quant", True) as db:
                quant.replay(db, None, 5)
                state = ledger.state(db, False)
                self.assertEqual(len(state["days"]), 3)
                self.assertNotIn("bars", state["days"][0])
                self.assertEqual(len(state["history"]), 2)
                with self.assertRaises(ValueError):
                    quant.replay(db, None, 1)
