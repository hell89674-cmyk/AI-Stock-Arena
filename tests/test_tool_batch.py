import json
import threading
import unittest
from datetime import datetime
from unittest.mock import patch

from arena import (
    kline,
    ledger,
    market_tools,
    quality,
    strategy,
    tool_batch,
    tool_output,
)

READ = "get_stock_orderbook"
WRITE = "save_strategy_memory"
AT = datetime.fromisoformat("2026-12-22T10:00:00+08:00")


def call(i, name=READ, **args):
    return {"id": str(i), "function": {"name": name, "arguments": kline.encode(args)}}


def batch():
    return tool_batch.Batch({READ, WRITE}, {"stamp": AT.isoformat()}, set(), AT)


def success(fn, *_):
    return {"name": fn["name"], "args": json.loads(fn["arguments"]), "result": None}


class ToolBatch(unittest.IsolatedAsyncioTestCase):
    async def test_four_workers_context_and_order(self):
        barrier = threading.Barrier(4, timeout=4)
        workers = set()

        def read(fn, *args):
            workers.add(threading.get_ident())
            barrier.wait()
            return success(fn) | {"branch": ledger.path("live").parent.name}

        calls = [call(i, code=str(i)) for i in range(8)]
        with ledger.branch(True), patch.object(market_tools, "execute", read):
            out = await batch().run(calls, 1, {})
        self.assertEqual(len(workers), 4)
        self.assertEqual([r["tool_call_id"] for r in out], [str(i) for i in range(8)])
        self.assertEqual(
            [
                (
                    json.loads(r["content"])["branch"],
                    json.loads(r["content"])["args"]["code"],
                )
                for r in out
            ],
            [("6d", str(i)) for i in range(8)],
        )
        with (
            ledger.branch(False),
            patch.object(
                market_tools,
                "execute",
                lambda fn, *_: (
                    success(fn) | {"branch": ledger.path("live").parent.name}
                ),
            ),
        ):
            out = await batch().run(calls[:1], 1, {})
        self.assertNotEqual(json.loads(out[0]["content"])["branch"], "6d")

    async def test_memory_write_barrier_and_cache_scope(self):
        log = []

        def execute(fn, *_):
            log.append(json.loads(fn["arguments"])["code"])
            return success(fn)

        b = batch()
        usage = {}
        with (
            patch.object(market_tools, "execute", execute),
            patch.object(strategy, "execute", execute),
        ):
            first = await b.run(
                [
                    call(1, a=1, code="before"),
                    call(2, WRITE, code="write"),
                    call(3, code="after"),
                    call(4, code="before", a=1),
                ],
                1,
                usage,
            )
            second = await b.run([call(5, WRITE, code="write")], 2, usage)
            await batch().run([call(6, code="after")], 1, {})
        self.assertEqual(log, ["before", "write", "after", "after"])
        self.assertEqual(len(b.evidence), 3)
        self.assertEqual(
            json.loads(first[3]["content"])["reused_from"], {"turn": 1, "index": 1}
        )
        self.assertEqual(
            json.loads(second[0]["content"])["reused_from"], {"turn": 1, "index": 2}
        )
        self.assertEqual(len(usage["strategy_queries"]), 1)

    async def test_failure_is_local_and_legacy_counts_separate(self):
        def execute(fn, *_):
            if json.loads(fn["arguments"])["code"] == "bad":
                raise ValueError("private")
            return success(fn)

        usage = {"phase7_version": 1}
        b = batch()
        with (
            patch.object(market_tools, "execute", execute),
            self.assertLogs("uvicorn.error", level="WARNING"),
        ):
            out = await b.run(
                [
                    call(1, code="ok"),
                    call(2, code="bad"),
                    call(3, "unregistered"),
                    call(4, code="ok"),
                    {"id": "5", "function": None},
                ],
                1,
                usage,
            )
        self.assertEqual(len(b.evidence), 1)
        self.assertEqual([f["index"] for f in b.failures], [2, 3, 5])
        self.assertNotIn("private", str(out))
        row = {
            "ref": "1",
            "time": AT.isoformat(),
            "received": None,
            "probe": False,
            "usage": usage,
        }
        old = row | {
            "ref": "2",
            "usage": {"phase7_version": 1, "tool_failures": [{"index": 2}]},
        }
        stats = quality.summarize([row, old], AT.date().isoformat())
        self.assertEqual(
            [
                stats[k]
                for k in ("tool_attempts", "failed", "cache_hits", "unprocessed")
            ],
            [4, 3, 1, 1],
        )

    async def test_invalid_ids_never_start_writes(self):
        with (
            patch.object(strategy, "execute") as execute,
            self.assertRaises(ValueError),
        ):
            await batch().run([call(1, WRITE), call(1)], 1, {})
        execute.assert_not_called()

    async def test_oversize_error_stays_failed_on_reuse(self):
        with patch.object(
            strategy, "execute", return_value={"name": WRITE, "result": "x" * 30000}
        ):
            out = await batch().run([call(1, WRITE), call(2, WRITE)], 1, {})
        self.assertTrue(all("error" in json.loads(r["content"]) for r in out))


class Output(unittest.TestCase):
    def test_daily_omits_only_intraday_fields_and_book_keeps_levels(self):
        rows = [[*range(20), *([None] * 5)]]
        book = {"bids": [[99, 50], [98, 90]], "asks": [[100, 0], [101, 1]]}
        data = tool_output.pack(
            {
                "daily": {"columns": kline.COLUMNS, "series": {"day": {"rows": rows}}},
                "book": {"name": "get_stock_orderbook", "result": book},
            }
        )
        self.assertEqual(data["daily"]["columns"], kline.COLUMNS[:20])
        self.assertEqual(data["daily"]["series"]["day"]["rows"], [list(range(20))])
        self.assertEqual(len(rows[0]), 25)
        self.assertEqual(
            data["book"]["result"]["五档最大挂单"], {"bids": [98, 90], "asks": [101, 1]}
        )
        self.assertEqual(data["book"]["result"]["bids"], book["bids"])

    def test_fair_pages_preserve_offset_and_latest(self):
        rows = [[i, "v" * 40] for i in range(80)]

        def data(offset):
            return {
                "request": {"offset": offset},
                "series": {
                    "5m": {"total": 80 + offset, "rows": rows, "next_offset": None}
                },
            }

        source = {"a": data(5), "b": data(2)}
        with patch.object(tool_output, "ROUND_BYTES", 1200):
            out = tool_output.pack(source)
            reverse = tool_output.pack(dict(reversed(source.items())))
        self.assertLessEqual(sum(map(tool_output.size, out.values())), 1200)
        for key, offset in (("a", 5), ("b", 2)):
            page = out[key]["series"]["5m"]
            count = len(page["rows"])
            self.assertGreater(count, 0)
            self.assertLess(count, 80)
            self.assertEqual(page["rows"], rows[-count:])
            self.assertEqual(page["next_offset"], offset + count)
            self.assertLessEqual(
                abs(count - len(reverse[key]["series"]["5m"]["rows"])), 1
            )
        self.assertEqual(len(source["a"]["series"]["5m"]["rows"]), 80)

    def test_short_results_preserve_risk_and_time_order(self):
        news = [{"title": str(i)} for i in range(3)] + [{"category": "处罚"}]
        packed = tool_output.pack(
            {
                "a": {"name": "get_announcements", "result": news},
                "t": {"name": "get_trade_history", "result": list(range(9, 0, -1))},
                "i": {
                    "name": "get_index_kline",
                    "result": {"bars": [{"end": "t", "high": 12}]},
                },
            }
        )
        self.assertEqual(packed["a"]["result"][0], news[-1])
        self.assertEqual(packed["a"]["omitted"], 1)
        self.assertEqual(packed["t"]["result"], [9, 8, 7, 6, 5])
        self.assertEqual(
            packed["i"]["result"], {"columns": ["end", "high"], "bars": [["t", 12]]}
        )
