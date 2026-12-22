"""Point-in-time portfolio summaries and bounded read-only account tools."""

import json
import sqlite3
from collections import Counter
from datetime import date

from . import execution, ledger
from .engine import snapshot_prices

DESCRIPTIONS = {
    "get_portfolio_risk": "当日盈亏、日内回撤、仓位与行业集中度，金额分，比例%",
    "validate_order": "按快照预检一笔委托，无下单，下一分钟须复核",
    "estimate_trade_cost": "费用、滑点、做T反向保本成交价，单位分",
    "get_trade_history": "本账户委托、实成股数、费用及已实现盈亏，最近10笔。day可填YYYY-MM-DD",
    "get_daily_review": "查询已完成复盘，最近3日，day可填YYYY-MM-DD",
}
MODEL = "DeepSeek"


def drawdown(equity, prior, when):
    start = prior.get("start", equity)
    peak = max(start, prior.get("peak", start))
    peak_at = prior.get("peak_at", "日初")
    if equity > peak:
        peak, peak_at = equity, when
    draw = 100 * (equity - peak) / peak
    worst = prior.get("worst_pct", 0)
    return {
        "start": start,
        "peak": peak,
        "peak_at": peak_at,
        "drawdown_pct": draw,
        "worst_pct": min(worst, draw),
        "worst_from": peak_at if draw < worst else prior.get("worst_from"),
        "worst_at": when if draw < worst else prior.get("worst_at"),
    }


def risk(account, quotes, groups, prior=None, when="收盘"):
    equity = account["equity"]
    trend = drawdown(equity, prior or {}, when)
    start = trend["start"]
    stocks = {}
    sectors = Counter()
    for c, p in account["positions"].items():
        value = p["qty"] * quotes[c]["close"]
        stocks[c] = round(100 * value / equity, 2)
        sectors[groups.get(c, "未分类")] += value
    industries = {k: round(100 * v / equity, 2) for k, v in sectors.most_common()}
    gain = round(100 * (equity / start - 1), 3)
    alerts = []
    if equity * 100 <= start * 98:
        alerts.append("日亏损达到2%")
    if equity * 100 <= trend["peak"] * 97:
        alerts.append("日内回撤达到3%")
    if any(n * 100 >= equity * 30 for k, n in sectors.items() if k != "未分类"):
        alerts.append("单行业仓位达到30%")
    return {
        **trend,
        "pnl": equity - start,
        "gain_pct": gain,
        "cash_pct": round(100 * account["cash"] / equity, 2),
        "invested_pct": round(100 * sum(sectors.values()) / equity, 2),
        "stocks_pct": stocks,
        "industries_pct": industries,
        "alerts": alerts,
    }


def schema(name):
    props = {}
    required = []
    if name in ("validate_order", "estimate_trade_cost"):
        props = {
            "symbol": {"type": "string"},
            "side": {"type": "string", "enum": ["BUY", "SELL"]},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 1000000},
        }
        required = list(props)
    if name in ("get_trade_history", "get_daily_review"):
        props["day"] = {"type": "string"}
    if name == "get_trade_history":
        props["symbol"] = {"type": "string"}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": DESCRIPTIONS[name],
            "parameters": {
                "type": "object",
                "properties": props,
                "additionalProperties": False,
                "required": required,
            },
        },
    }


def history(db, stamp, day, symbol):
    from .ai import orders

    filters = [
        "c.account=?",
        "c.ref LIKE c.day || 'T%'",
        "a.received<=?",
        "a.plan IS NOT NULL",
        "json_array_length(a.plan,'$.orders')>0",
    ]
    params = [MODEL, stamp]
    if day:
        filters.append("c.day=?")
        params.append(day)
    if symbol:
        filters.append(
            "EXISTS(SELECT 1 FROM json_each(a.plan,'$.orders') WHERE json_extract(value,'$.symbol')=?)"
        )
        params.append(symbol)
    rows = db.execute(
        """SELECT c.account,c.model,a.received,a.plan FROM ai_calls c JOIN ai_answers a USING(ref) WHERE """
        + " AND ".join(filters)
        + " ORDER BY a.received DESC LIMIT 10",
        params,
    )
    records = {
        (o["decided"], o["symbol"]): o
        for row in rows
        for o in orders(row)
        if not symbol or o["symbol"] == symbol
    }
    for e in ledger.events(db, day=day or "", cutoff=stamp):
        if e["model"] == MODEL and (not symbol or e["symbol"] == symbol):
            records[e["decided"], e["symbol"]] = e
    quick = db.execute(
        "SELECT state FROM fast_ticks WHERE seen<=? ORDER BY seen DESC LIMIT 1",
        (stamp,),
    ).fetchone()
    if quick:
        for e in json.loads(quick[0])["control"]["pending"].values():
            if (
                (not day or e["decided"][:10] == day)
                and (not symbol or e["symbol"] == symbol)
                and e["model"] == MODEL
            ):
                records.setdefault((e["decided"], e["symbol"]), e)
    results = []
    for _, e in sorted(records.items(), reverse=True)[:10]:
        if not e.get("day"):
            expired = (
                e["expires"] <= stamp
                if "expires" in e
                else e["eligible"][:16] < stamp[:16]
            )
            e = e | {"status": "已失效" if expired else "待撮合"}
        results.append(
            {
                k: e[k]
                for k in (
                    "decided",
                    "symbol",
                    "side",
                    "intent",
                    "reason",
                    "origin",
                    "trigger_price",
                    "filled_at",
                    "price",
                    "commission",
                    "transfer",
                    "stamp",
                    "pnl",
                    "error",
                    "cancelled",
                    "slippage",
                    "status",
                )
                if k in e
            }
            | {
                "requested": e.get("requested", e["quantity"]),
                "filled": e["quantity"] if e.get("price") else 0,
            }
        )
    return results


def query(name, args, s, allowed):
    if name == "get_portfolio_risk":
        return s["risk"][MODEL]
    if name in ("validate_order", "estimate_trade_cost"):
        c = args["symbol"]
        if c not in allowed or c in s.get("paused", []):
            raise ValueError
        a = s["accounts"][MODEL]
        available = s["books"][MODEL]["available"]
        probe = execution.check(a, available, snapshot_prices(s["quotes"]), args)
        if name == "validate_order":
            return {"valid": "error" not in probe, **probe}
        return execution.costs(s["quotes"][c], args) | {
            "预检": probe.get("error", "通过")
        }
    stamp = s["stamp"]
    day = args.get("day")
    if day is not None and (
        date.fromisoformat(day).isoformat() != day or day > stamp[:10]
    ):
        raise ValueError
    with ledger.database("live") as db:
        if name == "get_trade_history":
            return history(db, stamp, day, args.get("symbol"))
        rows = db.execute(
            """SELECT day,created,analysis FROM reviews WHERE day<=? AND created<=?
            AND analysis IS NOT NULL AND (? IS NULL OR day=?) ORDER BY day DESC LIMIT 3""",
            (stamp[:10], stamp, day, day),
        )
        return [
            {"day": r[0], "created": r[1], "analysis": json.loads(r[2])} for r in rows
        ]


def execute(fn, s, allowed):
    name = fn["name"]
    audit = {"name": name, "scope": MODEL, "asof": s["stamp"], "source": "模拟账本"}
    try:
        spec = schema(name)["function"]["parameters"]
        args = json.loads(fn["arguments"])
        if (
            not isinstance(args, dict)
            or not set(spec["required"]) <= args.keys() <= spec["properties"].keys()
        ):
            raise ValueError
        for k, v in args.items():
            if k == "quantity":
                if type(v) is not int or not 1 <= v <= 1000000:
                    raise ValueError
            elif (
                type(v) is not str
                or (k == "side" and v not in ("BUY", "SELL"))
                or (k == "symbol" and not (len(v) == 6 and v.isdigit()))
            ):
                raise ValueError
        audit["args"] = args
        return audit | {"result": query(name, args, s, allowed)}
    except (KeyError, ValueError, TypeError, sqlite3.Error):
        return audit | {"error": "账户工具参数、权限或数据不可用"}
