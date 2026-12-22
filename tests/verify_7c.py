"""Read-only 7C regression on 22 December. Uses no credentials or model calls."""

import asyncio
import json
import sqlite3
import unittest
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime
from statistics import median
from unittest.mock import patch

from arena import (
    ai,
    evaluation,
    holding_plans,
    kline,
    ledger,
    memory,
    quality,
    tool_batch,
    tool_output,
)

DAY = "2026-12-22"
SIZE = tool_output.size
CORE = {
    "get_kline",
    "get_stock_orderbook",
    "get_money_flow",
    "get_portfolio_risk",
    "get_market_sentiment",
    "get_index_kline",
    "get_trading_plan",
    "validate_order",
}


def texts(value):
    if isinstance(value, str) and len(value) >= 10:
        yield value
    elif isinstance(value, (dict, list)):
        for part in value.values() if isinstance(value, dict) else value:
            yield from texts(part)


def stripped(value):
    """Estimate schema savings without removing parameters or constraints."""
    if isinstance(value, dict):
        return {k: stripped(v) for k, v in value.items() if k != "title"}
    if isinstance(value, list):
        return [stripped(v) for v in value]
    return value


@contextmanager
def readonly(mode, write=False):
    assert not write
    db = sqlite3.connect(ledger.path(mode).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


def batches(usage):
    # The original usage JSON inserts query categories in order of first use.
    # With at most two turns, flattening them reconstructs the two primary calls.
    turns = []
    for category, queries in usage.items():
        if not category.endswith("_queries"):
            continue
        for q in queries:
            if category == "kline_queries":
                fn = "get_kline"
                args = {k: q[k] for k in ("symbol", "period", "limit", "offset")}
            else:
                fn = q["name"]
                args = q["args"] if "args" in q else {"symbol": q["symbols"][0]}
            turns.append([(fn, args)])
    for omitted in usage.get("tool_failures", []):
        assert omitted["index"] > 1
        name = omitted["name"]
        codes = omitted["symbols"]
        # The old log omitted parameters. These are scenarios, not recovered facts.
        args = {}
        if name == "get_index_kline":
            args = {"code": "sh000300", "period": "5"}
        elif codes:
            args = {"code" if name == "get_stock_orderbook" else "symbol": codes[0]}
        turn = turns[omitted["turn"] - 1]
        assert omitted["index"] == len(turn) + 1
        turn.append((name, args))
    return turns


def reply(items):
    calls = [
        {
            "id": f"job-{i}",
            "type": "function",
            "function": {"name": name, "arguments": kline.encode(args)},
        }
        for i, (name, args) in enumerate(items)
    ]
    return {
        "choices": [
            {
                "finish_reason": "tool_calls" if calls else "stop",
                "message": {
                    "role": "assistant",
                    "content": None if calls else "{}",
                    "tool_calls": calls,
                },
            }
        ]
    }


def shorter_kline(payload):
    """Offline only. Estimate leaving older rows at OHLCV resolution."""
    messages = json.loads(payload)["messages"]
    if messages[-1]["role"] == "tool":
        items = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    else:
        items = json.loads(messages[-1]["content"]).get("kline_data", [])
    savings = 0
    for item in items:
        if not any(len(p["rows"]) > 5 for p in item.get("series", {}).values()):
            continue
        before = SIZE(item)
        item["指标范围"] = "各周期最近5根，更早仅前6列，完整指标可另查"
        for part in item["series"].values():
            rows = part["rows"]
            part["rows"] = [r[:6] for r in rows[:-5]] + rows[-5:]
        savings += max(0, before - SIZE(item))
    return savings


def prepare(s):
    at = datetime.fromisoformat(s["stamp"])
    history = memory.restore("DeepSeek", s)
    ctx = None
    if s.get("event") or at.minute % 10:
        ctx = ai.minute_context(s, at, history)
        if s.get("event"):
            ctx = (s["event"]["symbols"], ctx[1])
    body, allowed = ai.payload(
        "DeepSeek", s, ctx, history, ai.previous_note(s["stamp"]), tools=True
    )
    holding_plans.inject(body, s)
    memory.inject(body, s["stamp"])
    return body, allowed


class Verify7C(unittest.TestCase):
    def test_frozen_readonly_requests(self):
        with (
            ledger.branch(True),
            patch.object(ledger, "database", readonly),
            patch.object(ai, "reserve", side_effect=AssertionError),
            patch.object(ai, "complete", side_effect=AssertionError),
        ):
            asyncio.run(self.replay())

    async def replay(self):
        with readonly("live") as db:
            samples = [
                (r, json.loads(u))
                for r, u in db.execute(
                    """SELECT c.ref,a.usage FROM ai_calls c JOIN ai_answers a USING(ref)
                   WHERE c.day=? AND json_extract(a.usage,'$.phase7_version') IS NOT NULL
                   AND json_type(a.usage,'$.tool_batches') IS NULL ORDER BY c.requested""",
                    (DAY,),
                )
            ]
        self.assertEqual(len(samples), 128)
        totals = Counter()
        failures = Counter()
        inputs = defaultdict(list)
        ms = []
        serial = []
        missed = Counter()
        sizes = []
        decision_sizes = []
        raw_sizes = []
        observed = {n for _, usage in samples for t in batches(usage) for n, _ in t}
        observed.update(("validate_order", "estimate_trade_cost"))
        for ref, usage in samples:
            s = evaluation.freeze(ref)
            at = datetime.fromisoformat(s["stamp"])
            body, allowed = prepare(s)
            self.assertEqual(len(allowed), usage["quote_count"], ref)
            system, user = body["messages"]
            data = json.loads(user["content"])
            schemas = body["tools"]
            core = [t for t in schemas if t["function"]["name"] in CORE]
            frequent = [t for t in schemas if t["function"]["name"] in observed]
            blocks = [
                set(texts(data.get(k)))
                for k in ("持仓计划提示", "memory", "previous_review", "分层记忆")
            ]
            duplicate = sum(
                len(v.encode()) * (count - 1)
                for v, count in Counter(v for block in blocks for v in block).items()
            )
            inputs[usage["phase"]].append(
                [
                    SIZE(body),
                    len(system["content"].encode()),
                    SIZE(schemas),
                    SIZE(data["quotes"]),
                    SIZE(data["分层记忆"]),
                    SIZE(data["memory"]),
                    SIZE(data.get("持仓计划提示", {})),
                    SIZE(stripped(schemas)),
                    SIZE(core),
                    SIZE(frequent),
                    duplicate,
                ]
            )
            turns = batches(usage)
            if usage["phase"] != "全池选股":
                missed.update(n for t in turns for n, _ in t if n not in CORE)
            if not turns:
                continue
            self.assertFalse(
                any(n == "save_strategy_memory" for t in turns for n, _ in t)
            )
            result = {}
            # Separately verify historical reads, so a guessed query can never
            # satisfy an original request through the decision cache.
            original = tool_batch.Batch(
                {t["function"]["name"] for t in schemas}, s, allowed, at
            )
            for turn, t in enumerate(turns, 1):
                row = reply(t[:1])["choices"][0]["message"]["tool_calls"]
                verified = await original.run(row, turn, {})
                self.assertFalse(original.failures, ref)
                totals["original_only_bytes"] += len(verified[0]["content"].encode())

            async def send(key, next_body, turn, *args, turns=turns, **kwargs):
                if turn == 1:
                    tools = [m for m in next_body["messages"] if m["role"] == "tool"]
                    self.assertEqual(
                        [m["tool_call_id"] for m in tools],
                        [f"job-{i}" for i in range(len(turns[0]))],
                    )
                else:
                    self.assertNotIn("tools", next_body)
                return reply(turns[turn] if turn < len(turns) else []), None

            # Alternate order to avoid always giving the second pass a warm cache.
            for width in (1, 4) if len(decision_sizes) % 2 else (4, 1):
                run = {}
                payloads = []

                async def capture(
                    key, next_body, turn, *args, send=send, payloads=payloads, **kwargs
                ):
                    payloads.append(kline.encode(next_body))
                    return await send(key, next_body, turn)

                with patch.object(tool_batch, "WIDTH", width):
                    _, error = await ai.consult(
                        "",
                        body,
                        reply(turns[0]),
                        allowed,
                        at,
                        at,
                        run,
                        False,
                        s,
                        send_followup=capture,
                    )
                self.assertIsNone(error)
                if width == 4:
                    result = run
                    parallel_payloads = payloads
                else:
                    baseline = run
                    serial_payloads = payloads
            self.assertEqual(serial_payloads, parallel_payloads, ref)
            totals["possible_kline_savings"] += shorter_kline(parallel_payloads[-1])
            self.assertEqual(
                [b["items"] for b in result["tool_batches"]],
                [b["items"] for b in baseline["tool_batches"]],
            )
            serial.extend(b["elapsed_ms"] for b in baseline["tool_batches"])
            decision_sizes.append(
                sum(i["bytes"] for b in result["tool_batches"] for i in b["items"])
            )
            self.assertEqual(len(result["tool_batches"]), len(turns))
            for b, t in zip(result["tool_batches"], turns):
                ms.append(b["elapsed_ms"])
                self.assertEqual(len(b["items"]), len(t))
                sizes.append(sum(i["bytes"] for i in b["items"]))
                raw_sizes.append(sum(i.get("raw_bytes", 0) for i in b["items"]))
                for item in b["items"]:
                    tag = "original" if item["index"] == 1 else "scenario"
                    totals[tag] += 1
                    totals[tag + "_failure"] += item.get("failed", False)
                    totals[tag + "_cache"] += item["cached"]
                    totals["raw"] += item.get("raw_bytes", 0)
                    totals["packed"] += item["bytes"]
                    totals["compact"] += item.get("compact", False)
                    if not item["cached"]:
                        totals["unique_bytes"] += item["bytes"]
                totals["max_packed"] = max(
                    totals["max_packed"], sum(x["bytes"] for x in b["items"])
                )
            for failure in result.get("tool_failures", []):
                failures[
                    (failure["index"] == 1, failure["name"], failure["error"])
                ] += 1
        print(
            "128 decisions",
            dict(totals),
            "failures",
            dict(failures),
            "batch ms",
            quality.distribution(ms),
        )
        print(
            "serial ms",
            quality.distribution(serial),
            "batch bytes raw, returned",
            quality.distribution(raw_sizes),
            quality.distribution(sizes),
            "per decision with tools",
            quality.distribution(decision_sizes),
        )
        print("missing from core (focus only)", dict(missed))
        print(
            "median bytes: request, system, tool schemas, quotes, layers, trades, plan review, schemas without titles, core, observed + validation & fee, repeated memory strings"
        )
        for phase, values in inputs.items():
            print(phase, len(values), *[round(median(col)) for col in zip(*values)])
        self.assertEqual((totals["original"], totals["scenario"]), (117, 115))
        self.assertEqual(totals["original_failure"], 0)
        self.assertEqual(totals["scenario_failure"], 0)
        self.assertLessEqual(max(sizes), tool_output.ROUND_BYTES)
