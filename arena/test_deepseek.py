"""Billable DeepSeek check with the last close. Run via python -m arena.test_deepseek."""

import argparse
import asyncio
import json
import time

from . import ai, credentials, ledger, live_feed
from .engine import INITIAL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--minute", action="store_true", help="使用分钟决策模式测试最近的收盘行情"
    )
    parser.add_argument(
        "--kline",
        action="store_true",
        help="使用单只股票的公开行情验证 get_kline，含续答最多两次付费请求",
    )
    args = parser.parse_args()
    model = "DeepSeek"
    key = credentials.get(model)
    if not key or model not in ai.ACTIVE:
        raise SystemExit("DeepSeek 密钥未配置或调用已暂停")
    pool = live_feed.load_pool()
    if not pool or not pool.get("closed"):
        raise SystemExit("缺少收盘行情")
    snapshot = {
        "quotes": pool["closed"],
        "stamp": pool["asof"] + "T15:00:00+08:00",
        "accounts": {model: {"positions": {}, "cash": INITIAL, "equity": INITIAL}},
        "books": {model: {"available": {}}},
    }
    stamp = ledger.now()
    if args.kline:
        code = next(
            c for c, q in pool["closed"].items() if not q["halted"] and not q["st"]
        )
        snapshot["quotes"] = {code: pool["closed"][code]}
        snapshot["stamp"] = stamp.isoformat()
    start = time.monotonic()
    ref = asyncio.run(
        ai.ask(
            model,
            key,
            snapshot,
            stamp,
            probe=True,
            minute=args.minute,
            tool_probe=args.kline,
        )
    )
    if not ref:
        raise SystemExit("未发送，请检查重复调用和输入限制")
    with ledger.database("live") as db:
        row = db.execute("SELECT * FROM ai_answers WHERE ref=?", (ref,)).fetchone()
    plan = json.loads(row["plan"]) if row["plan"] else {}
    print(
        pool["asof"],
        len(snapshot["quotes"]),
        row["status"],
        round(time.monotonic() - start, 2),
        "秒",
        row["usage"],
    )
    print(
        "关注",
        len(plan.get("watch", [])),
        "模拟意向",
        len(plan.get("orders", [])),
        "无委托提交",
    )
    if args.kline:
        queries = json.loads(row["usage"]).get("kline_queries", [])
        if not queries or not queries[0].get("periods"):
            raise SystemExit("未完成 K 线工具调用")
    if not plan:
        raise SystemExit(1)


if __name__ == "__main__":
    with ledger.branch(True):
        main()
