"""Daily cost estimates for this instance. Never round individual calls to fen."""

import json

from . import ledger


def peak(stamp, calendar):
    local = stamp.astimezone(ledger.CN)
    return (
        local.weekday() < 5
        and calendar.get(str(local.date()), True)
        and (9 <= local.hour < 12 or 14 <= local.hour < 18)
    )


def cost_units(usage, high):
    """DeepSeek Flash CNY list price, in 1e-8 yuan. Completion includes thinking."""
    prompt = usage.get("prompt_tokens")
    output = usage.get("completion_tokens")
    if prompt is None or output is None:
        return None
    hit = usage.get("prompt_cache_hit_tokens", 0)
    # Off-peak per million tokens: cached 0.02, uncached 1, output 4.
    return (2 * hit + 100 * (prompt - hit) + 400 * output) * (2 if high else 1)


def metered_usage(raw, stamp):
    usage = {}
    hit = raw.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = (raw.get("prompt_tokens_details") or {}).get("cached_tokens")
    if hit is None and raw.get("prompt_cache_miss_tokens") is not None:
        hit = int(raw["prompt_tokens"]) - int(raw["prompt_cache_miss_tokens"])
    if hit is not None and 0 <= int(hit) <= int(raw["prompt_tokens"]):
        usage["prompt_cache_hit_tokens"] = int(hit)
    path = ledger.DATA / "calendar.json"
    calendar = json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}
    high = peak(stamp, calendar)
    usage["peak"] = high
    usage["cost_units"] = cost_units(
        {
            "prompt_tokens": int(raw["prompt_tokens"]),
            "completion_tokens": int(raw["completion_tokens"]),
            **usage,
        },
        high,
    )
    return usage


def totals():
    return {
        "calls": 0,
        "unmetered": 0,
        "cache_unknown": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "reasoning_tokens": 0,
        "prompt_cache_hit_tokens": 0,
        "cost_units": 0,
        "phases": {},
    }


def add(total, usage, phase):
    group = total["phases"].setdefault(
        phase, {"calls": 0, "cost_units": 0, "unmetered": 0}
    )
    total["calls"] += 1
    group["calls"] += 1
    if usage.get("cost_units") is None:
        total["unmetered"] += 1
        group["unmetered"] += 1
        return
    if "prompt_cache_hit_tokens" not in usage:
        total["cache_unknown"] += 1
    for field in (
        "prompt_tokens",
        "completion_tokens",
        "reasoning_tokens",
        "prompt_cache_hit_tokens",
        "cost_units",
    ):
        total[field] += usage.get(field, 0)
    group["cost_units"] += usage["cost_units"]
