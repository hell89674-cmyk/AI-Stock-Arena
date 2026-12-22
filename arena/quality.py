"""Summarize observed requests. Trading returns remain in the account report."""

from collections import Counter
from datetime import datetime
from math import ceil
from statistics import median


def distribution(values):
    if not values:
        return None
    values = sorted(values)
    return {
        "median": median(values),
        "p95": values[ceil(len(values) * 0.95) - 1],
        "max": values[-1],
    }


def summarize(log, day):
    calls = {r["ref"]: r for r in log if r["time"][:10] == day and not r["probe"]}
    primary = [
        r
        for r in calls.values()
        if r["ref"][0].isdigit() and r["usage"].get("phase7_version")
    ]
    times = []
    tokens = []
    skipped = Counter()
    actions = observed = held = rows = sent = 0
    attempts = failed = unprocessed = units = unmetered = 0
    batches = reused = reduced = before = after = 0
    for r in primary:
        usage = r["usage"]
        if r["received"]:
            times.append(
                round(
                    (
                        datetime.fromisoformat(r["received"])
                        - datetime.fromisoformat(r["time"])
                    ).total_seconds(),
                    3,
                )
            )
        if usage.get("pool_coverage"):
            rows += usage["quote_count"]
            sent += len(usage["technical_codes"])
        if "tool_batches" in usage:
            for batch in usage["tool_batches"]:
                batches += 1
                for item in batch["items"]:
                    if item["cached"]:
                        reused += 1
                    else:
                        attempts += 1
                        failed += int(item.get("failed", False))
                        reduced += int(item.get("compact", False))
                        before += item["raw_bytes"]
                        after += item["bytes"]
        else:
            # Legacy calls logged secondary tools as unprocessed, not failed.
            attempts += sum(
                len(usage.get(k + "_queries", []))
                for k in ("kline", "strategy", "account", "research", "market")
            )
            for issue in usage.get("tool_failures", []):
                if issue["index"] > 1:
                    unprocessed += 1
                else:
                    failed += 1
                    if issue["error"] == "本轮未提供该工具":
                        attempts += 1
        round_calls = [r] + [
            calls[p + r["ref"]] for p in ("kline1_", "kline2_") if p + r["ref"] in calls
        ]
        metrics = [c["usage"] for c in round_calls]
        if all("prompt_tokens" in m for m in metrics):
            tokens.append(sum(m["prompt_tokens"] for m in metrics))
        for m in metrics:
            if m.get("cost_units") is None:
                unmetered += 1
            else:
                units += m["cost_units"]
        # Count a proposal once even if an authorization is later superseded.
        first = {}
        for receipt in r.get("receipts", []):
            first.setdefault((receipt["kind"], receipt["ordinal"]), receipt)
        for (kind, _), entry in first.items():
            if kind == "hold":
                held += 1
            elif kind != "condition":
                actions += 1
                if entry["status"] != "待处理":
                    observed += 1
                if entry["status"] in ("未成交", "已跳过", "已过期"):
                    skipped[entry["reason"]] += 1
    return {
        "rounds": len(primary),
        "holds": held,
        "actions": actions,
        "processed": observed,
        "skipped": sum(skipped.values()),
        "reasons": dict(skipped),
        "latency": distribution(times),
        "tokens": distribution(tokens),
        "quotes": rows,
        "sent": sent,
        "tool_attempts": attempts,
        "failed": failed,
        "unprocessed": unprocessed,
        "batch_count": batches,
        "cache_hits": reused,
        "compacted": reduced,
        "raw_bytes": before,
        "result_bytes": after,
        "cost_units": units,
        "unmetered": unmetered,
    }
