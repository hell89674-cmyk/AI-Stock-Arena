import asyncio
import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from arena import candles, kline, ledger, main, technical

DAY = "2026-12-17"
PRIOR = "2026-12-16"
CAL = {PRIOR: True, DAY: True}
BJ = "920992"
POOL = "000001"


def at(hm):
    return datetime.fromisoformat(DAY + "T" + hm + ":12+08:00")


def raw(day, close="10"):
    return {
        "day": day,
        "open": "10",
        "close": close,
        "high": "11",
        "low": "9",
        "volume": "200",
    }


def response(rows):
    return httpx.Response(
        200,
        request=httpx.Request("GET", candles.URL),
        text="=(" + json.dumps(rows) + ");",
    )


class ChartCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        self.clock = self.enterContext(
            patch.object(ledger, "now", return_value=at("10:32"))
        )
        self.get = self.enterContext(patch.object(httpx.AsyncClient, "get"))
        self.enterContext(
            patch.object(
                main.universe,
                "load",
                return_value={"codes": [POOL, BJ, "000002", "600006"]},
            )
        )
        candles.initialize()
        self.worker = SimpleNamespace(calendar=CAL, pool={"names": {POOL: "平安银行"}})
        state = SimpleNamespace(worker=self.worker, charts=candles.ChartCache())
        self.addAsyncCleanup(state.charts.client.aclose)
        self.request = SimpleNamespace(app=SimpleNamespace(state=state))

    async def test_native_bars_cutoff_and_shared_fetch(self):
        self.get.return_value = response(
            [
                raw(DAY + " 09:35"),
                raw(DAY + " 10:30"),
                raw(DAY + " 10:31"),
                raw(DAY + " 10:35"),
            ]
        )
        a, b = await asyncio.gather(
            *(main.bars(self.request, BJ, "5") for _ in range(2))
        )
        self.assertEqual(a, b)
        self.get.assert_awaited_once()
        self.assertEqual(self.get.call_args.kwargs["params"]["symbol"], "bj" + BJ)
        self.assertEqual(
            [r["end"] for r in a["bars"]], [DAY + " 09:35", DAY + " 10:30"]
        )
        self.assertIsNone(a["notice"])
        self.assertTrue(a["observation"])
        self.assertEqual(technical.chart(BJ, "5", at("10:31"), native=True)["bars"], [])
        self.assertEqual(technical.chart(BJ, "5", at("10:32"))["bars"], [])
        self.clock.return_value = at("10:36")
        self.get.return_value = response(
            [raw(DAY + " 10:30", "11"), raw(DAY + " 10:35")]
        )
        chart = await main.bars(self.request, BJ, "5")
        self.assertEqual(chart["bars"][-2]["close"], 1000)
        self.assertEqual(chart["bars"][-1]["end"], DAY + " 10:35")
        self.assertEqual(self.get.call_args.kwargs["params"]["datalen"], 12)

    async def test_all_scales_and_venues(self):
        for symbol, exchange in [("000002", "sz"), ("600006", "sh"), (BJ, "bj")]:
            for period in ("1", "5", "15", "30", "60"):
                self.get.return_value = response([raw(DAY + " 10:30")])
                result = await main.bars(self.request, symbol, period)
                params = self.get.call_args.kwargs["params"]
                self.assertEqual(
                    (params["symbol"], params["scale"]),
                    (exchange + symbol, int(period)),
                )
                self.assertEqual(result["bars"][-1]["volume"], 200)

    async def test_daily_and_week_reuse_history(self):
        self.get.return_value = response(
            [raw(i) for i in ["2026-12-07", "2026-12-11", PRIOR, DAY]]
        )
        day = await main.bars(self.request, BJ, "day")
        week = await main.bars(self.request, BJ, "week")
        self.assertEqual(day["bars"][-1]["end"], PRIOR + " 15:00")
        self.assertEqual([b["end"] for b in week["bars"]], ["2026-12-11 15:00"])
        self.get.assert_awaited_once()
        self.assertEqual(self.get.call_args.kwargs["params"]["scale"], 240)
        target = DAY + " 15:00"
        self.assertEqual(
            candles.daily_jobs([BJ, "000002"], target, at("16:00")),
            [(BJ, 240, 3), ("000002", 240, 600)],
        )
        self.clock.return_value = at("16:00")
        self.get.return_value = response([raw(DAY)])
        await main.bars(self.request, BJ, "day")
        self.assertEqual(candles.daily_jobs([BJ], target, at("16:00")), [])

    async def test_outage_keeps_cache_and_backs_off(self):
        candles.store(
            BJ,
            1,
            [candles.Bar(DAY + " 10:30", 1000, 1100, 900, 1000, 200, None)],
            at("10:31"),
        )
        self.get.side_effect = httpx.ReadTimeout("timeout")
        for _ in range(2):
            result = await main.bars(self.request, BJ, "1")
            self.assertTrue(result["notice"])
            self.assertEqual(result["bars"][-1]["end"], DAY + " 10:30")
        self.get.assert_awaited_once()
        self.clock.return_value = at("10:33")
        self.get.side_effect = None
        self.get.return_value = response([raw(DAY + " 10:33")])
        self.assertIsNone((await main.bars(self.request, BJ, "1"))["notice"])

    async def test_no_new_trading_or_model_access(self):
        for code in ("999999", "sz000002"):
            with self.assertRaises(ValueError):
                await main.bars(self.request, code, "day")
        for code in (POOL, "sh000300"):
            await main.bars(self.request, code, "day")
        self.get.assert_not_called()
        self.get.return_value = response([raw(PRIOR)])
        await main.bars(self.request, BJ, "day")
        call = {
            "function": {"name": "get_kline", "arguments": json.dumps({"symbol": BJ})}
        }
        self.assertIn("error", kline.execute(call, {POOL}, at("10:32")))
        self.assertEqual(list(self.worker.pool["names"]), [POOL])

    async def test_overnight_refresh_uses_only_missing_non_pool_daily_bars(self):
        self.clock.return_value = at("16:00")
        self.worker.stop = asyncio.Event()
        candles.store(
            BJ,
            240,
            [candles.Bar(DAY + " 15:00", 1000, 1100, 900, 1000, 200, None)],
            at("15:15"),
        )

        async def once(client, jobs, stop, overnight):
            stop.set()
            self.assertTrue(overnight)
            self.assertEqual(jobs, [("000002", 240, 600), ("600006", 240, 600)])

        with (
            patch.object(candles, "sync", side_effect=once) as sync,
            patch.object(asyncio, "sleep"),
        ):
            await candles.collect_daily(self.worker)
            sync.assert_awaited_once()
            self.assertEqual(
                sync.await_args.args[1], [("000002", 240, 600), ("600006", 240, 600)]
            )

    def test_target_end(self):
        for hm, scale, end in [
            ("09:30", 1, PRIOR + " 15:00"),
            ("10:29", 60, PRIOR + " 15:00"),
            ("12:30", 5, DAY + " 11:30"),
            ("13:20", 30, DAY + " 11:30"),
            ("14:59", 1, DAY + " 14:57"),
            ("14:59", 240, PRIOR + " 15:00"),
            ("15:00", 240, DAY + " 15:00"),
        ]:
            self.assertEqual(candles.target_end(CAL, at(hm), scale), end)
