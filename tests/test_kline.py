import asyncio
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from arena import ai, candles, fast, kline, ledger, live, live_feed, signals, technical
from arena.candles import Bar

CODE = "000001"
DAY = "2026-12-16"
AT = datetime.fromisoformat(DAY + "T10:40:12+08:00")


def call(symbol=CODE, **params):
    return {
        "type": "function",
        "id": "id-1",
        "function": {
            "name": "get_kline",
            "arguments": json.dumps({"symbol": symbol, **params}),
        },
    }


def response(request=None, plan=None):
    message = {
        "role": "assistant",
        "content": json.dumps(plan or {"summary": "观察", "watch": [], "orders": []}),
    }
    if request:
        message = {
            "role": "assistant",
            "content": None,
            "reasoning_content": "private-test",
            "tool_calls": [request],
        }
    return httpx.Response(
        200,
        request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]),
        json={
            "usage": {
                "prompt_tokens": 1500,
                "completion_tokens": 100,
                "prompt_cache_hit_tokens": 200,
            },
            "choices": [
                {
                    "finish_reason": "tool_calls" if request else "stop",
                    "message": message,
                }
            ],
        },
    )


class KlineTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(ledger, "DATA", Path(folder.name)))
        self.now = self.enterContext(patch.object(ledger, "now", return_value=AT))
        self.enterContext(patch.object(ai.credentials, "get", return_value="mock"))
        self.post = self.enterContext(patch.object(httpx.AsyncClient, "post"))
        ledger.initialize("live")
        candles.initialize()
        self.minute = [
            Bar(
                DAY + " " + candles.clock(i), 1000, 1000 + i, 999, 1000 + i, 100, 100000
            )
            for i in range(1, 71)
        ]
        candles.store(CODE, 1, self.minute, AT)
        daily = [
            Bar(
                str((AT - timedelta(days=i)).date()) + " 15:00",
                1000,
                1000,
                1000,
                1000,
                200,
                200000,
            )
            for i in range(145, 0, -1)
        ]
        candles.store(CODE, 240, daily, AT)
        quotes = {
            c: live_feed.quote(c, "测试", 10, 10, 100, AT) for c in (CODE, "600036")
        }
        live.close_day({"day": "2026-12-15", "level": 6000, "quotes": quotes})
        self.snapshot = live.capture(AT, quotes)

    def ask(self, **options):
        return asyncio.run(ai.ask("DeepSeek", "mock", self.snapshot, AT, **options))

    def test_0942_model_units(self):
        raw = [0, 209, None, 78, 95, 1980]
        self.assertEqual(
            kline.quote_features(raw), [0, "5m+2.09%", None, "0.78x缩量", 0.95, 19.8]
        )
        self.assertEqual(kline.quote_features(raw, compact=True)[3], "0.78x")
        self.assertEqual(kline.model_factors(raw), [0, 2.09, None, 0.78, 0.95, 19.8])
        self.assertEqual(
            kline.quote_features([1, None, None, None, None, None]),
            [1, None, None, None, None, None],
        )
        self.assertEqual(raw, [0, 209, None, 78, 95, 1980])

    def test_0954_account_mark_and_opening_time(self):
        account = self.snapshot["accounts"]["DeepSeek"]
        account["positions"][CODE] = {"qty": 500, "cost": 1435514}
        self.snapshot["quotes"][CODE].update(close=2877, prev=2930)
        body, _ = ai.payload("DeepSeek", self.snapshot, tools=True)
        mark = json.loads(body["messages"][1]["content"])["持仓核算"][CODE]
        self.assertIn("最新28.77元", mark)
        self.assertIn("含费均价28.7103元", mark)
        self.assertIn("浮盈29.86元(+0.21%)", mark)
        self.assertIn("较昨收-1.81%", mark)
        data = kline.get_kline(CODE, "1m", 1, at=AT)
        self.assertEqual(data["今日首分钟"]["end"], DAY + " 09:31")
        self.assertEqual(data["今日首分钟"]["change_pct"], 0.1)
        self.assertEqual(data["series"]["1m"]["rows"][0][0], DAY + " 10:40")
        self.assertIsNone(
            kline.get_kline(CODE, "1m", 1, at=AT - timedelta(seconds=1))["今日首分钟"]
        )

    def test_position_weights_and_limits_survive_tool_calls(self):
        code = "688729"
        a = self.snapshot["accounts"]["DeepSeek"]
        a["cash"] = 8564486
        a["positions"] = {code: {"qty": 500, "cost": 1435514}}
        q = self.snapshot["quotes"].pop(CODE)
        self.snapshot["quotes"][code] = q
        for price, weight in [(2885, "14.41%"), (2876, "14.38%"), (2928, "14.60%")]:
            q.update(close=price, prev=2930)
            a["equity"] = a["cash"] + price * 500
            for context in [None, ([code], {})]:
                body, _ = ai.payload("DeepSeek", self.snapshot, context, tools=True)
                data = json.loads(body["messages"][1]["content"])
                self.assertIn("总仓位" + weight, data["账户核算"])
                mark = data["持仓核算"][code]
                self.assertIn("仓位" + weight, mark)
                self.assertIn("最多可买0股，可卖0股，禁止加仓，禁止卖出", mark)
                self.assertEqual(next(r[5] for r in data["quotes"] if r[0] == code), 0)
                if price == 2885:
                    self.assertIn("剩余空间0.59%净值，市值14425.00元", mark)
                for follow in [
                    ai.final_request(body, []),
                    ai.continuation(body, {}, [], False),
                ]:
                    sent = json.loads(follow["messages"][1]["content"])
                    self.assertEqual(sent["持仓核算"][code], mark)
                    self.assertIn("仓位", follow["messages"][0]["content"])

    def test_full_history_metrics_and_pages(self):
        result = kline.get_kline(CODE, limit=0, at=AT)
        self.assertEqual(tuple(result["series"]), kline.PERIODS)
        self.assertEqual(len(result["series"]["day"]["rows"]), 145)
        rows = result["series"]["1m"]["rows"]
        self.assertEqual(len(rows), 70)
        latest = dict(zip(result["columns"], rows[-1], strict=True))
        self.assertEqual(latest["ma60"], 1040.5)
        self.assertEqual(latest["vwap"], 1000)
        self.assertEqual(latest["vs_day_ma20_pct"], 7)
        self.assertEqual(latest["volume5m_ratio"], 1)
        self.assertEqual(latest["rsi14"], 100)
        self.assertTrue(all(x is not None for x in rows[-1]))
        first = kline.get_kline(CODE, "1m", 10, at=AT)["series"]["1m"]
        second = kline.get_kline(CODE, "1m", 10, first["next_offset"], at=AT)["series"][
            "1m"
        ]
        self.assertEqual(second["rows"] + first["rows"], rows[-20:])
        with patch.object(kline, "MAX_ROWS", 30):
            limited = kline.get_kline(CODE, "all", 0, at=AT)
            self.assertEqual(
                sum(len(s["rows"]) for s in limited["series"].values()), 30
            )
            self.assertTrue(limited["series"]["day"]["next_offset"])
        empty = kline.get_kline("600036", at=AT)
        self.assertTrue(all(not s["rows"] for s in empty["series"].values()))

    def test_cutoff_unchanged_after_late_data_and_future_close(self):
        before = kline.get_kline(CODE, limit=0, at=AT)
        candles.store(CODE, 1, [self.minute[-1]._replace(end=DAY + " 10:41")], AT)
        candles.store(CODE, 240, [self.minute[-1]._replace(end=DAY + " 15:00")], AT)
        candles.store(
            CODE,
            240,
            [self.minute[-1]._replace(end="2025-01-03 15:00")],
            AT + timedelta(seconds=1),
        )
        self.assertEqual(before, kline.get_kline(CODE, limit=0, at=AT))

    def test_auction_vwap_and_rolling_volume(self):
        rows = [
            Bar(DAY + " " + hm, 1000, 1000, 1000, 1000, 100, 100000)
            for hm in candles.SLOTS
        ]
        self.assertEqual(technical.summary(rows, [], 240), [0, 0, 0, 60, 0, None])
        self.assertIsNone(technical.summary(rows[:-2] + rows[-1:], [], 240)[4])

    def test_read_scope(self):
        invalid = [
            call("600036"),
            call(limit=-1),
            call(limit=True),
            call(period="unknown"),
            call(at="2099-01-01"),
            call(offset=-2),
            call(symbol="000001;"),
            {"function": {"name": "delete", "arguments": "{}"}},
        ]
        with patch.object(kline, "get_kline") as get:
            for req in invalid:
                self.assertIn("error", kline.execute(req, {CODE}, AT))
            get.assert_not_called()

    def assert_high_thinking(self):
        self.assertTrue(self.post.called)
        for request in self.post.call_args_list:
            body = request.kwargs["json"]
            self.assertNotIn("max_tokens", body)
            self.assertEqual(body["thinking"], {"type": "enabled"})
            self.assertEqual(body["reasoning_effort"], "high")

    def test_real_protocol_single_final_order_and_usage(self):
        order = {
            "symbol": CODE,
            "side": "BUY",
            "quantity": 100,
            "intent": "建仓",
            "reason": "测试计划",
            "strategy": {
                "horizon": "三日",
                "take_profit": "量缩",
                "stop_loss": "破位",
                "intraday": "不做T",
            },
        }
        self.post.side_effect = [
            response(call(period="all", limit=0)),
            response(plan={"summary": "继续观察", "watch": [], "orders": [order]}),
        ]
        self.ask()
        self.ask()
        self.assertEqual(self.post.call_count, 2)
        self.assert_high_thinking()
        first, second = [r.kwargs["json"] for r in self.post.call_args_list]
        self.assertEqual(first["tools"][0]["function"]["name"], "get_kline")
        self.assertEqual(second["messages"][-2]["reasoning_content"], "private-test")
        tool = second["messages"][-1]
        self.assertEqual(tool["tool_call_id"], "id-1")
        self.assertEqual(len(json.loads(tool["content"])["series"]), 7)
        with ledger.database("live") as db:
            log, _, history = ai.report(db, DAY)
            self.assertEqual(len(history), 1)
            self.assertEqual(len(ai.pending(db, AT.isoformat(timespec="minutes"))), 1)
            self.assertEqual(log["daily_costs"][DAY]["calls"], 2)
            self.assertEqual(log["daily_costs"][DAY]["prompt_tokens"], 3000)
            self.assertGreater(log["daily_costs"][DAY]["cost_units"], 0)
            stored = str([tuple(r) for r in db.execute("SELECT * FROM ai_answers")])
            self.assertNotIn("private-test", stored)
            self.assertIn("kline_queries", stored)
            for row in db.execute("SELECT usage FROM ai_answers"):
                usage = json.loads(row[0])
                self.assertEqual(usage["thinking"], "enabled")
                self.assertEqual(usage["reasoning_effort"], "high")

    def test_change_symbol_when_quote_has_no_visible_bars(self):
        self.post.side_effect = [
            response(call(period="day")),
            response(call("600036")),
            response(call()),
        ]
        self.ask(minute=True)
        self.assertEqual(self.post.call_count, 3)
        final = self.post.call_args.kwargs["json"]
        self.assertNotIn("tools", final)
        self.assert_high_thinking()
        data = json.loads(final["messages"][-1]["content"])
        self.assertEqual([r["symbol"] for r in data["kline_data"]], [CODE])
        self.assertEqual(data["tool_failures"][0]["symbols"], ["600036"])
        self.assertIn("无可见", data["tool_failures"][0]["error"])
        self.assertNotIn("private-test", json.dumps(final))
        with ledger.database("live") as db:
            self.assertEqual(ai.report(db, DAY)[2], [])

    def test_batch_dedup_and_final_evidence(self):
        candles.store("600036", 1, self.minute, AT)
        multiple = response(call()).json()
        multiple["choices"][0]["message"]["tool_calls"].extend(
            [
                call("600036") | {"id": "second"},
                call(period="5m", offset=0, limit=20) | {"id": "repeat"},
            ]
        )
        self.post.side_effect = [
            httpx.Response(
                200,
                request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]),
                json=multiple,
            ),
            response(call("600036")),
            response(),
        ]
        with patch.object(kline, "get_kline", wraps=kline.get_kline) as read:
            self.ask()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.post.call_count, 3)
        msgs = self.post.call_args_list[1].kwargs["json"]["messages"][-3:]
        self.assertEqual(
            [m["tool_call_id"] for m in msgs], ["id-1", "second", "repeat"]
        )
        self.assertEqual(json.loads(msgs[0]["content"])["request"]["period"], "5m")
        self.assertEqual(
            json.loads(msgs[2]["content"])["reused_from"], {"turn": 1, "index": 1}
        )
        final = self.post.call_args.kwargs["json"]
        evidence = json.loads(final["messages"][-1]["content"])["kline_data"]
        self.assertEqual([r["symbol"] for r in evidence], [CODE, "600036"])
        self.assertNotIn("private-test", json.dumps(final))

    def test_two_stocks_and_parallel_rejections_keep_original_cutoff(self):
        candles.store("600036", 1, self.minute, AT)
        multiple = response(call("600036")).json()
        multiple["choices"][0]["message"]["tool_calls"].append(
            call("600999") | {"id": "extra"}
        )
        self.post.side_effect = [
            response(call()),
            httpx.Response(
                200,
                request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]),
                json=multiple,
            ),
            response(),
        ]
        self.ask()
        data = json.loads(self.post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual([r["symbol"] for r in data["kline_data"]], [CODE, "600036"])
        issue = data["tool_failures"][0]
        self.assertEqual(
            (issue["turn"], issue["index"], issue["symbols"], issue["asof"]),
            (2, 2, ["600999"], AT.isoformat()),
        )
        self.assertIn("范围", issue["error"])
        self.assertEqual(self.post.call_count, 3)

    def test_outside_pool_is_unavailable_in_final_answer(self):
        self.post.side_effect = [response(call()), response(call("600999")), response()]
        self.ask()
        data = json.loads(self.post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual(len(data["kline_data"]), 1)
        self.assertIn("范围", data["tool_failures"][0]["error"])
        self.assertEqual(data["tool_failures"][0]["symbols"], ["600999"])

    def test_realtime_page_is_bounded_research_retains_all_rows(self):
        page = kline.execute(call(period="day", limit=0), {CODE}, AT)["series"]["day"]
        self.assertEqual(len(page["rows"]), 140)
        self.assertEqual(page["next_offset"], 140)
        earlier = kline.execute(call(period="day", limit=0, offset=140), {CODE}, AT)[
            "series"
        ]["day"]
        self.assertEqual(len(earlier["rows"]), 5)
        self.assertEqual(
            len(
                kline.get_kline(CODE, period="day", limit=0, at=AT)["series"]["day"][
                    "rows"
                ]
            ),
            145,
        )

    def test_nominal_cost_cannot_block_followup(self):
        ai.reserve("DeepSeek", AT, probe=True, fen=2000)
        self.post.side_effect = [response(call()), response()]
        self.ask()
        self.assertEqual(self.post.call_count, 2)
        self.assert_high_thinking()
        with ledger.database("live") as db:
            status, _, history = ai.report(db, DAY)
            self.assertIn("观望", [r["status"] for r in status["log"]])
            self.assertEqual(history, [])
            self.assertEqual(status["daily_costs"][DAY]["prompt_tokens"], 3000)

    def test_followup_timeout_unmetered_and_no_order(self):
        self.post.side_effect = [response(call()), httpx.ReadTimeout("timeout")]
        self.ask()
        with ledger.database("live") as db:
            status, _, history = ai.report(db, DAY)
            self.assertEqual(status["daily_costs"][DAY]["unmetered"], 1)
            self.assertGreater(status["daily_costs"][DAY]["cost_units"], 0)
            self.assertEqual(history, [])

    def test_event_tool_can_continue_after_100_seconds_without_moving_cutoff(self):
        self.snapshot.update(
            fast=fast.initial(),
            market_stamp=AT.isoformat(),
            event=signals.signal(
                AT.isoformat(), "价格唤醒", 2, [CODE], "price_above", 1000, CODE
            ),
        )

        async def complete(model, key, body, timeout, usage, stamp):
            self.assertIsNone(timeout)
            if "turn" not in usage:
                data = json.loads(body["messages"][1]["content"])
                self.assertEqual([r[0] for r in data["quotes"]], [CODE])
                self.now.return_value = AT + timedelta(seconds=160)
                return response(call()).json(), None
            self.assertEqual(usage["phase"], "事件·K 线续答")
            return response().json(), None

        with patch.object(ai, "complete", side_effect=complete) as mock:
            self.ask()
            self.assertEqual(mock.call_count, 2)
        with ledger.database("live") as db:
            report, _, _ = ai.report(db, DAY)
        first = report["log"][-1]
        self.assertEqual(first["status"], "观望")
        self.assertEqual(first["usage"]["kline_queries"][0]["asof"], AT.isoformat())

    def test_decision_and_tool_share_100_seconds(self):
        self.now.return_value = AT.replace(second=13, microsecond=250000)

        async def complete(model, key, body, timeout, usage, stamp):
            if "turn" not in usage:
                self.assertAlmostEqual(timeout, 98.75)
                self.now.return_value = AT.replace(second=40, microsecond=500000)
                return response(call()).json(), None
            self.assertAlmostEqual(timeout, 71.5)
            return response().json(), None

        with patch.object(ai, "complete", side_effect=complete) as mock:
            self.ask()
            self.assertEqual(mock.call_count, 2)
        self.assertLess(ai.decision_seconds(AT, AT + timedelta(seconds=101)), 0)

    def test_tool_cannot_extend_active_window(self):
        self.post.side_effect = [response(call())]
        self.now.return_value = AT + timedelta(seconds=101)
        self.ask()
        self.assertEqual(self.post.call_count, 1)
        with ledger.database("live") as db:
            status, _, history = ai.report(db, DAY)
            self.assertIn("跨分钟", status["log"][0]["status"])
            self.assertEqual(history, [])

    def test_probe_isolated_and_capped(self):
        self.post.side_effect = [response(call(limit=2)), response()]
        self.ask(probe=True, tool_probe=True)
        self.assert_high_thinking()
        self.assertEqual(self.post.call_args.kwargs["json"]["tool_choice"], "none")
        with ledger.database("live") as db:
            status, watch, history = ai.report(db, DAY)
            self.assertEqual(
                status["daily_costs"][DAY]["phases"]["接口测试"]["calls"], 2
            )
            self.assertEqual(history, [])
            self.assertEqual(watch["DeepSeek"], [])
            self.assertIsNone(ai.watch_plan(db, AT).get("summary"))

    def test_truncated_thinking_gets_only_one_clean_request(self):
        bad = response().json()
        bad["choices"][0] = {
            "finish_reason": "length",
            "message": {"reasoning_content": "private-test", "content": "partial"},
        }
        self.post.side_effect = [
            httpx.Response(
                200, request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]), json=bad
            ),
            response(),
        ]
        self.ask(minute=True)
        first, last = [c.kwargs["json"] for c in self.post.call_args_list]
        self.assert_high_thinking()
        self.assertNotIn("tools", last)
        self.assertEqual(
            json.loads(first["messages"][1]["content"]),
            json.loads(last["messages"][1]["content"]),
        )
        self.assertNotIn("private-test", json.dumps(last))
        with ledger.database("live") as db:
            status, _, history = ai.report(db, DAY)
            self.assertEqual(status["daily_costs"][DAY]["calls"], 2)
            self.assertEqual(history, [])
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM ai_answers WHERE status='观望'"
                ).fetchone()[0],
                1,
            )

    def test_tool_non_json_recovers_using_original_evidence(self):
        bad = response().json()
        bad["choices"][0]["message"]["content"] = "not-json"
        self.post.side_effect = [
            response(call()),
            httpx.Response(
                200, request=httpx.Request("POST", ai.ENDPOINT["DeepSeek"]), json=bad
            ),
            response(),
        ]
        self.ask(minute=True)
        last = self.post.call_args.kwargs["json"]
        self.assertEqual(self.post.call_count, 3)
        self.assertNotIn("tools", last)
        self.assertNotIn("not-json", json.dumps(last))
        self.assertEqual(
            json.loads(last["messages"][1]["content"])["kline_data"][0]["asof"],
            AT.isoformat(),
        )
        with ledger.database("live") as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM ai_answers WHERE plan IS NOT NULL"
                ).fetchone()[0],
                1,
            )

    def test_field_error_never_becomes_an_order(self):
        self.post.side_effect = [
            response(
                plan={"summary": "测试", "watch": [], "orders": [{"symbol": CODE}]}
            )
        ]
        self.ask()
        self.assertEqual(self.post.call_count, 1)
        with ledger.database("live") as db:
            status, _, history = ai.report(db, DAY)
            self.assertIn("orders.0", status["log"][0]["status"])
            self.assertFalse(history)
