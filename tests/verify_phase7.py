"""Optional read-only verification against local, archived 2026-12-21 records."""

import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arena import corrections, fast, ledger, live, receipts


class HistoricalEvidence(unittest.TestCase):
    def replay(self, group, clock):
        src = ledger.DATA / group / "live.db"
        ref = "2026-12-21T" + clock + "+08:00_event_DeepSeek"
        with sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True) as old:
            old.row_factory = sqlite3.Row
            call = old.execute("SELECT * FROM ai_calls WHERE ref=?", (ref,)).fetchone()
            answer = old.execute(
                "SELECT * FROM ai_answers WHERE ref=?", (ref,)
            ).fetchone()
            plan = json.loads(answer["plan"])
            row = old.execute(
                "SELECT * FROM fast_ticks WHERE seen>=? AND json_extract(state,'$.control.sequence')>=(SELECT rowid FROM ai_answers WHERE ref=?) ORDER BY seen LIMIT 1",
                (answer["received"], ref),
            ).fetchone()
            after = json.loads(row["state"])
            stamp = row["seen"]
            before = old.execute(
                "SELECT max(seen) FROM fast_ticks WHERE seen<?", (stamp,)
            ).fetchone()[0]
            s = live.last_snapshot(old, cutoff=before)
            at_decision = live.last_snapshot(old, cutoff=call["requested"])
        old.close()
        at_decision.update(stamp=call["requested"], event=plan["event"])
        verified = corrections.assess(plan, at_decision, set(plan["event"]["symbols"]))
        with TemporaryDirectory() as tmp, patch.object(ledger, "DATA", Path(tmp)):
            ledger.initialize("live")
            with ledger.database("live", True) as db:
                db.execute("INSERT INTO ai_calls VALUES(?,?,?,?,?,?)", tuple(call))
                db.execute("INSERT INTO ai_answers VALUES(?,?,?,?,?)", tuple(answer))
                s["fast"]["sequence"] = 0
                s["fast"]["seen"] = stamp
                rows = list(fast.commands(db, s["fast"], stamp))
                fast.consume(db, s, rows, [], stamp, after["quotes"], True, ())
                self.assertFalse(list(fast.commands(db, s["fast"], stamp)))
                self.assertEqual(s["fast"]["rules"], after["control"]["rules"])
                self.assertEqual(s["fast"]["wakes"], after["control"]["wakes"])
                return receipts.read(db, stamp)[ref], verified

    def test_0949_unprotected(self):
        rows, verified = self.replay("6d", "09:49:05.318836")
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertEqual(
                (r["symbol"], r["kind"], r["status"]),
                ("002379", "wake_conditions", "已跳过"),
            )
            self.assertEqual(r["facts"]["available"], 0)
            self.assertIsNone(r["facts"]["authorization"])
        self.assertTrue(any(v["kind"] == "protection" and v["error"] for v in verified))

    def test_existing_rules_unchanged(self):
        for branch, clock in [("6d", "09:48:08.886292"), ("", "09:51:08.984272")]:
            with self.subTest(branch=branch):
                rows, _ = self.replay(branch, clock)
                self.assertEqual(len(rows), 3)
                for r in rows:
                    self.assertEqual((r["kind"], r["status"]), ("exits", "已跳过"))
                    self.assertIn("持仓已变化", r["reason"])
                    self.assertNotEqual(r["ref"], r["facts"]["authorization"]["ref"])
