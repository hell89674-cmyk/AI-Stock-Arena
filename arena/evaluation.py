"""Phase 7F. Standalone matched trials, never reserve a request or submit a plan."""

import argparse
import asyncio
import json
import random
import statistics
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from . import (
    ai,
    corrections,
    credentials,
    holding_plans,
    kline,
    ledger,
    live,
    live_feed,
    memory,
    wide,
)

MODEL = "DeepSeek"


def freeze(ref):
    """Rebuild the original decision cutoff, including the event's own scope."""
    with ledger.database("live") as db:
        row = db.execute(
            """SELECT requested,payload FROM ai_calls LEFT JOIN event_triggers USING(ref)
              WHERE ref=? AND account='DeepSeek' AND ref GLOB '????-??-??T*'""",
            (ref,),
        ).fetchone()
        if not row:
            raise ValueError("须指定已登记的 6D 正式决策编号")
        stamp = row["requested"]
        at = datetime.fromisoformat(stamp)
        event = json.loads(row["payload"]) if row["payload"] else None
        if event:
            s = live.last_snapshot(db, stamp[:10], cutoff=stamp)
            if not s or event["at"] > stamp:
                raise ValueError("缺少当时可见的事件快照")
            s.update(event=event, market_stamp=s["stamp"], stamp=stamp)
        else:
            tick = db.execute(
                "SELECT snapshot FROM ticks WHERE slot=?",
                (at.isoformat(timespec="minutes"),),
            ).fetchone()
            if not tick:
                raise ValueError("缺少当时的分钟快照")
            s = live_feed.normalize_snapshot(json.loads(tick[0]))
            if s["stamp"] != stamp:
                raise ValueError("请求时点与行情快照不一致")
    if not event and ledger.path("wide").exists():
        obs = wide.latest(at)
        if obs:
            s["wide"] = obs
    return s


def prepare(s, mode, code=None):
    at = datetime.fromisoformat(s["stamp"])
    history = memory.restore(MODEL, s)
    ctx = None
    if s.get("event") or at.minute % 10:
        ctx = ai.minute_context(s, at, history)
        if s.get("event"):
            ctx = (s["event"]["symbols"], ctx[1])
    base, allowed = ai.payload(
        MODEL, s, ctx, history, ai.previous_note(s["stamp"]), tools=True
    )
    if "fast" in s:
        holding_plans.inject(base, s)
    if mode == "fixed":
        evidence = []
        if code:
            if code not in allowed:
                raise ValueError("固定证据越出本轮范围")
            evidence.append(kline.get_kline(code, period="1m", limit=20, at=at))
        base = ai.final_request(base, evidence)
    elif mode == "tools":
        base["tools"] = [
            tool
            for tool in base.get("tools", [])
            if tool["function"]["name"] != "save_strategy_memory"
        ]
        if not base["tools"]:
            raise ValueError("本轮无可用工具")
    else:
        raise ValueError("未知实验类型")
    layered = deepcopy(base)
    memory.inject(layered, s["stamp"])
    base["messages"][0]["content"] += memory.CHECK_PROMPT
    return {"base": base, "layered": layered}, allowed


async def trial(body, s, allowed, key, layered, complete=None):
    """Follow the real two-round tool policy without access to the order path."""
    complete = complete or ai.complete
    start = time.monotonic()
    cutoff = datetime.fromisoformat(s["stamp"])
    usage = {}
    calls = []

    async def request(payload, meter):
        calls.append(meter)
        return await complete(MODEL, key, payload, 100, meter, ledger.now())

    async def more(key, payload, *args, **kwargs):
        return await request(payload, {})

    plan = None
    error = None
    try:
        async with asyncio.timeout(ai.ACTIVE_SECONDS if not s.get("event") else None):
            answer, error = await request(body, usage)
            if not error and body.get("tools"):
                answer, error = await ai.consult(
                    key,
                    body,
                    answer,
                    allowed,
                    cutoff,
                    cutoff,
                    usage,
                    False,
                    s,
                    send_followup=more,
                )
            if not error:
                plan = ai.parse(answer, allowed, s, layered=True)
    except (ValueError, KeyError, IndexError, TypeError, TimeoutError) as exc:
        error = type(exc).__name__
    checks = corrections.assess(plan, s, allowed) if plan and "fast" in s else []
    return {
        "plan": plan,
        "error": error,
        "calls": len(calls),
        "elapsed": round(time.monotonic() - start, 3),
        "input_tokens": sum(m.get("prompt_tokens", 0) for m in calls),
        "cost_units": sum(m.get("cost_units") or 0 for m in calls),
        "unmetered": sum(m.get("cost_units") is None for m in calls),
        "failures": usage.get("tool_failures", []),
        "checks": checks,
        "queries": {k: v for k, v in usage.items() if k.endswith("_queries")},
    }


def totals(rows):
    n = len(rows)
    checks = [c for r in rows for c in r["checks"]]
    return dict(
        n=n,
        valid=sum(bool(r["plan"]) for r in rows),
        checked=len(checks),
        errors=sum(c["error"] for c in checks),
        tool_failures=sum(len(r["failures"]) for r in rows),
        median_seconds=statistics.median(r["elapsed"] for r in rows) if n else None,
        **{
            k: sum(r[k] for r in rows)
            for k in ("calls", "cost_units", "input_tokens", "unmetered")
        },
    )


def write(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


async def evaluate(
    ref, mode, folder, *, code=None, repeats=1, paid=False, complete=None
):
    if repeats < 1:
        raise ValueError("重复次数至少为 1")
    with ledger.branch(True):
        s = freeze(ref)
        pair, allowed = prepare(s, mode, code)
        folder.mkdir(parents=True, exist_ok=False)
        write(
            folder / "inputs.json",
            {
                "ref": ref,
                "mode": mode,
                "asof": s["stamp"],
                "symbols": sorted(allowed),
                "repeats": repeats,
                "requests": pair,
            },
        )
        if not paid and not complete:
            return {"status": "仅生成配对输入", "calls": 0, "symbols": len(allowed)}
        key = "mock" if complete else credentials.get(MODEL)
        if not key:
            raise ValueError("未配置模型密钥")
        groups = {k: [] for k in pair}
        blind = []
        for i in range(repeats):
            order = list(pair)
            random.SystemRandom().shuffle(order)
            for label, arm in zip("XY", order):
                row = await trial(
                    pair[arm], s, allowed, key, arm == "layered", complete
                )
                ident = str(i + 1) + label
                # Write metering immediately, even when the other arm later fails.
                write(folder / (ident + ".json"), row | {"arm": arm})
                groups[arm].append(row)
                plan = row["plan"] or {}
                blind.append(
                    {
                        "id": ident,
                        "scenario": ref,
                        "summary": plan.get("summary"),
                        "orders": plan.get("orders"),
                        "watch": plan.get("watch"),
                        "exits": plan.get("exits"),
                        "error": row["error"],
                    }
                )
        write(folder / "blind.json", blind)
        report = {arm: totals(rows) for arm, rows in groups.items()}
        write(folder / "metrics.json", report)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ref")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--mode", choices=["fixed", "tools"], default="fixed")
    parser.add_argument("--code", help="固定证据模式下附带的股票代码")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument(
        "--paid",
        action="store_true",
        help="显式执行付费对照，每对最多6次调用，不产生委托",
    )
    print(ledger.encode(asyncio.run(evaluate(**vars(parser.parse_args())))))
