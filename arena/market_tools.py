"""Bounded read-only tools using exactly the decision snapshot."""

import json
import sqlite3
from datetime import datetime

from . import candles, ledger, sentiment, technical, wide

DESCRIPTIONS = {
    "get_market_sentiment": "情绪分、涨跌、涨停与昨日强股表现",
    "get_market_breadth": "股票池涨跌分布",
    "get_stock_rank": "成分股排名，涨跌幅/成交额/量比/振幅/股数",
    "get_index_kline": "价格指数K线，收盘价等为分点",
    "get_sector_strength": "行业等权涨跌与15分钟排名变化",
    "get_sentiment_history": "近30个快照的上涨占比等",
    "get_limit_up_pool": "分钟观察涨停与回封",
    "get_broken_limit_pool": "观察过开板的股票，含回封",
    "get_sector_sentiment": "行业分化、涨停及开板",
    "get_stock_orderbook": "单股五档快照，价格分，挂单量原始单位",
}
METRICS = ["change", "amount", "ratio", "amplitude", "volume"]
PERIODS = ["1", "5", "15", "30", "60", "day", "week"]


def schema(name, include_wide=False):
    props = {}
    if name == "get_stock_rank":
        props = {
            "metric": {"type": "string", "enum": METRICS},
            "ascending": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "scope": {"type": "string", "enum": ["pool", "quotes"]},
        }
    if name == "get_index_kline":
        props = {
            "code": {"type": "string", "enum": list(candles.INDICES)},
            "period": {"type": "string", "enum": PERIODS},
        }
    if name == "get_stock_orderbook":
        props = {"code": {"type": "string"}}
    if include_wide and name not in ("get_index_kline", "get_stock_orderbook"):
        props["scope"] = {
            "type": "string",
            "enum": ["pool", "all"] + (["quotes"] if name == "get_stock_rank" else []),
        }
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": DESCRIPTIONS[name],
            "parameters": {
                "type": "object",
                "properties": props,
                "additionalProperties": False,
                "required": ["code"] if "code" in props else [],
            },
        },
    }


def tools(s):
    return [
        schema(name, bool(s.get("wide")))
        for name in DESCRIPTIONS
        if (not name.startswith("get_sector") or s["pulse"]["groups"])
        and (
            name != "get_stock_orderbook"
            or any(q.get("book") for q in s["quotes"].values())
        )
    ]


def query(name, args, s, allowed):
    m = s["pulse"]
    b = m["breadth"]
    if name == "get_market_breadth":
        return {"bands": sentiment.LABELS, **b}
    if name == "get_market_sentiment":
        return {
            **sentiment.summary(m),
            "回封": b["resealed"],
            "昨日涨幅前十今日平均%": b["leader_pct"],
            "昨日强股样本": b["leader_count"],
            "较昨日同期成交额变化%": b.get("amount_delta_pct"),
        }
    if name == "get_sentiment_history":
        if "segment" in s:
            with ledger.database("wide") as db:
                return wide.history(db, s)[-30:]
        with ledger.database("live") as db:
            _, history = sentiment.session_data(db, m["stamp"])
        return history[-30:]
    if name == "get_index_kline":
        code = args["code"]
        out = technical.chart(
            code, args.get("period", "5"), datetime.fromisoformat(m["stamp"])
        )
        if not out["bars"]:
            return None
        return {
            "index": candles.INDICES[code],
            "type": "价格指数",
            "source": out["source"],
            "period": out["period"],
            "bars": out["bars"][-20:],
        }
    if name == "get_stock_orderbook":
        c = args["code"]
        if c not in allowed or c not in m["codes"]:
            raise ValueError
        q = s["quotes"][c]
        return {"code": c, "time": q["time"], **q["book"]} if q.get("book") else None
    rows = sentiment.stocks(s)
    if name in ("get_sector_strength", "get_sector_sentiment"):
        groups = sentiment.sectors(rows, m)
        if not groups:
            return None
        return {
            "classification": m["industry"],
            "mapped": sum(x["count"] for x in groups),
            "groups": groups if len(groups) <= 40 else groups[:15] + groups[-15:],
            "total_groups": len(groups),
        }
    if name == "get_stock_rank":
        metric = args.get("metric", "change")
        rows = [
            r
            for r in rows
            if r[metric] is not None
            and (args.get("scope") != "quotes" or r["code"] in allowed)
        ]
        if not rows:
            return None
        rows.sort(key=lambda r: r[metric], reverse=not args.get("ascending"))
        return {
            "metric": metric,
            "coverage": len(rows),
            "units": "涨跌及振幅为%，成交额元，成交量股",
            "rows": [
                [r["code"], r["name"], r[metric]] for r in rows[: args.get("limit", 10)]
            ],
        }
    opened = name == "get_broken_limit_pool"
    records = [
        {"code": c, **v}
        for c, v in m["events"].items()
        if (v["opened"] if opened else v["state"] in ("涨停", "回封"))
    ]

    if len(records) > 40:
        return {
            "total": len(records),
            "top40": sorted(records, key=lambda r: -r["days"])[:40],
        }
    return records


def execute(fn, s, allowed):
    name = fn["name"]
    m = s["pulse"]
    audit = {
        "name": name,
        "asof": m["stamp"],
        "scope": "沪深300",
        "source": s["source"],
    }
    try:
        args = json.loads(fn["arguments"])
        spec = schema(name, bool(s.get("wide")))["function"]["parameters"]
        if not isinstance(args, dict) or not set(spec["required"]) <= args.keys():
            raise ValueError
        for key, value in args.items():
            field = spec["properties"][key]
            if (
                type(value)
                is not {"string": str, "integer": int, "boolean": bool}[field["type"]]
            ):
                raise ValueError
            if ("enum" in field and value not in field["enum"]) or (
                key == "limit" and not 1 <= value <= 20
            ):
                raise ValueError
        if args.get("scope") == "all":
            view = s["wide"]
            if not wide.usable(view, datetime.fromisoformat(s["stamp"])):
                raise ValueError
            s = view
            audit.update(scope=wide.SCOPE, asof=s["stamp"], source=s["source"])
        result = query(name, args, s, allowed)
        if name == "get_index_kline":
            audit["source"] = candles.SOURCE
        audit["args"] = args
        if result is None:
            return audit | {"error": "该时点无有效数据"}
        return audit | {"result": result}
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        return audit | {"error": "参数、范围或本地数据不可用"}
