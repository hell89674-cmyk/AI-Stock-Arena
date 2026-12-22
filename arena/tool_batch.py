"""One decision, one cache. Only independent reads share the four query workers."""

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from time import perf_counter

from . import kline, market_tools, portfolio, research, strategy
from .tool_output import pack

WIDTH = 4
READERS = ThreadPoolExecutor(max_workers=WIDTH, thread_name_prefix="arena-read")
WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="arena-memory")
WRITE = "save_strategy_memory"


def owner(name):
    for module, category in (
        (strategy, "strategy"),
        (research, "research"),
        (portfolio, "account"),
        (market_tools, "market"),
    ):
        if name in module.DESCRIPTIONS:
            return module, category
    return None, "kline"


def parse_args(fn):
    try:
        args = json.loads(fn.get("arguments", ""))
        if isinstance(args, dict):
            return args
    except (TypeError, ValueError):
        pass
    return None


def issue(fn, turn, index, cutoff, message):
    args = parse_args(fn) or {}
    symbols = []
    for field in ("symbol", "symbols", "code", "codes"):
        value = args.get(field)
        for code in value if isinstance(value, list) else [value]:
            if isinstance(code, str) and len(code) == 6 and code.isdigit():
                symbols.append(code)
    return {
        "name": str(fn.get("name", ""))[:48],
        "turn": turn,
        "index": index,
        "symbols": symbols[:4],
        "asof": cutoff.isoformat(),
        "error": message,
    }


class Batch:
    def __init__(self, registered, snapshot, allowed, cutoff, probe=False):
        self.registered = registered
        self.snapshot = snapshot
        self.allowed = frozenset(allowed)
        self.cutoff = cutoff
        self.probe = probe
        self.cache = {}
        self.origins = {}
        self.evidence = []
        self.failures = []

    def execute(self, fn):
        name = fn.get("name")
        try:
            if (
                not isinstance(name, str)
                or name not in self.registered
                or (self.probe and name != "get_kline")
            ):
                return {"error": "本轮未提供该工具"}
            module, _ = owner(name)
            if name == "get_kline":
                result = kline.execute(
                    {"function": fn}, self.allowed, self.cutoff, self.probe
                )
            elif module:
                result = module.execute(fn, self.snapshot, self.allowed)
            else:
                return {"error": "未知工具"}
            kline.encode(
                result
            ).encode()  # Serialization failures belong to this call only.
            return result
        except Exception as exc:  # noqa: BLE001 - isolate each tool at the worker boundary
            logging.getLogger("uvicorn.error").warning(
                "Tool %s failed (%s)", name, type(exc).__name__
            )
            return {"error": "本地工具执行失败"}

    async def group(self, items, writer=False):
        loop = asyncio.get_running_loop()
        pool = WRITER if writer else READERS
        tasks = [
            loop.run_in_executor(pool, copy_context().run, self.execute, fn)
            for _, fn in items
        ]
        for (key, _), value in zip(items, await asyncio.gather(*tasks)):
            self.cache[key] = value

    async def run(self, calls, turn, usage):
        start = perf_counter()
        ids = [c.get("id") if isinstance(c, dict) else None for c in calls]
        if (
            not 1 <= len(calls) <= 8
            or not all(isinstance(x, str) and x for x in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("工具调用编号无效")
        keys = []
        pending = {}
        functions = [
            c["function"] if isinstance(c.get("function"), dict) else {} for c in calls
        ]
        for i, fn in enumerate(functions):
            args = parse_args(fn)
            if fn.get("name") == "get_kline" and not self.probe and args is not None:
                try:
                    args = kline.Query.model_validate(args).model_dump()
                except ValueError:
                    args = None
            # A malformed request is isolated, never a cache key for a valid one.
            key = (
                (fn["name"], json.dumps(args, sort_keys=True))
                if args is not None and isinstance(fn.get("name"), str)
                else (turn, i)
            )
            keys.append(key)
            if key not in self.cache:
                pending.setdefault(key, fn)
        reads = []
        for key, fn in pending.items():
            write = fn.get("name") == WRITE
            if reads and (write or len(reads) == WIDTH):
                await self.group(reads)
                reads = []
            if write:
                await self.group([(key, fn)], writer=True)
            else:
                reads.append((key, fn))
        if reads:
            await self.group(reads)
        fresh = {key: self.cache[key] for key in pending}
        packed = pack(fresh)
        batch = {"turn": turn, "items": [], "elapsed_ms": 0}
        results = []
        for i, (key, fn) in enumerate(zip(keys, functions), 1):
            name = str(fn.get("name", ""))[:48]
            raw = self.cache[key]
            duplicate = key not in pending
            info = {"index": i, "name": name, "cached": duplicate}
            if not duplicate:
                del pending[key]
                data = packed[key]
                self.cache[key] = data
                self.origins[key] = {"turn": turn, "index": i}
                info["raw_bytes"] = len(kline.encode(raw).encode())
                if "symbol" in data and name == "get_kline":
                    usage.setdefault("kline_queries", []).append(kline.audit(data))
                elif "name" in data:
                    _, category = owner(name)
                    record = {k: v for k, v in data.items() if k != "result"}
                    if name == "validate_order" and "result" in data:
                        record["check"] = data["result"].get("error", "通过")
                    usage.setdefault(category + "_queries", []).append(record)
                if "error" not in data:
                    # Keep only validated inputs for deterministic local replay.
                    info["args"] = raw.get("request") or parse_args(fn)
                    self.evidence.append(data)
            else:
                info["reused_from"] = self.origins[key]
                data = (
                    {"error": raw["error"]}
                    if "error" in raw
                    else {
                        "reused": True,
                        "name": name,
                        "reused_from": self.origins[key],
                    }
                )
            if "error" in data:
                data = issue(fn, turn, i, self.cutoff, data["error"])
                self.failures.append(data)
                usage["tool_failures"] = self.failures
                info["failed"] = True
            content = kline.encode(data)
            info["bytes"] = len(content.encode())
            if not duplicate and "error" not in data:
                info["compact"] = info["bytes"] < info["raw_bytes"]
            batch["items"].append(info)
            results.append(
                {"role": "tool", "tool_call_id": ids[i - 1], "content": content}
            )
        batch["elapsed_ms"] = round((perf_counter() - start) * 1000, 2)
        usage.setdefault("tool_batches", []).append(batch)
        return results
