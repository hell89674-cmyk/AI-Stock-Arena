"""Append-only strategy hypotheses. Validation uses subsequent trading days only."""

import json
from datetime import datetime
from statistics import mean

from . import feedback, holding_plans, ledger

INTENTS = ("建仓", "加仓", "做T买入", "减仓", "清仓", "止盈", "止损", "做T卖出")
DESCRIPTIONS = {
    "get_trading_plan": "最近持仓周期、原计划、最新修订、复核条件与实际授权",
    "get_decision_feedback": "近3笔成交后30m及1/3/5/20d评价",
    "get_strategy_performance": "日结净收益、基准、回撤、换手、做T和意图统计",
    "get_similar_trades": "同情绪阶段、同行业、同意图的历史成交",
    "save_strategy_memory": "按意图和窗口追加候选统计，可指定本股限定行业及阶段。验证前不使用",
}
PROMPT = "策略工具金额分，api_yuan为元。direction_pct为买后涨或卖后跌的方向变化%，不复权，不等于盈亏。历史计划及经验仅供核对，禁止照搬。偏离原计划时可在订单或条件中用deviation说明原因，限60字。"


def initialize():
    with ledger.database("strategy", True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS runs(day TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS lessons(
            topic TEXT,version INTEGER,stage TEXT,created TEXT,body TEXT,
            PRIMARY KEY(topic,version,stage)) WITHOUT ROWID""")
        for op in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS lessons_no_{op} BEFORE {op} ON lessons
                BEGIN SELECT RAISE(ABORT,'append only'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS lessons_no_replace BEFORE INSERT ON lessons
            WHEN EXISTS(SELECT 1 FROM lessons WHERE topic=NEW.topic AND version=NEW.version AND stage=NEW.stage)
            BEGIN SELECT RAISE(ABORT,'append only'); END""")


def matches(row, topic):
    return all(row.get(k) == v for k, v in topic.items() if k != "window")


def sample(records, topic, at, after=""):
    out = []
    for r in records:
        if r["day"] <= after or not matches(r, topic):
            continue
        point = r.get("feedback", {}).get(topic["window"], {})
        if (
            "direction_pct" in point
            and point["seen"] <= at
            and point["end"] <= at[:16].replace("T", " ")
        ):
            out.append(
                {
                    "id": r["id"],
                    "day": r["day"],
                    "seen": point["seen"],
                    "end": point["end"],
                    "pct": point["direction_pct"],
                }
            )
    return out


def summarize(rows):
    return feedback.stats([r["pct"] for r in rows]) | {
        "days": len({r["day"] for r in rows}),
        "samples": rows,
    }


def insert(db, topic, version, stage, data):
    db.execute(
        "INSERT INTO lessons VALUES(?,?,?,?,?)",
        (
            topic,
            version,
            stage,
            ledger.now().isoformat(timespec="microseconds"),
            ledger.encode(data),
        ),
    )


def propose(records, topic, at, source):
    rows = sample(records, topic, at)
    train = summarize(rows)
    if len(rows) < 3 or train["days"] < 2 or not train["mean_pct"]:
        return {"saved": False, "reason": "至少需要2个交易日、3个已评价样本且均值非零"}
    key = json.dumps(topic, sort_keys=True, ensure_ascii=False)
    with ledger.database("strategy", True) as db:
        last = db.execute(
            "SELECT version,body FROM lessons WHERE topic=? AND stage='candidate' ORDER BY version DESC LIMIT 1",
            (key,),
        ).fetchone()
        version = 1
        if last:
            version = last["version"] + 1
            if (
                len(rows) < json.loads(last["body"])["train"]["n"] + 3
                or not db.execute(
                    "SELECT 1 FROM lessons WHERE topic=? AND version=? AND stage='validation'",
                    (key, version - 1),
                ).fetchone()
            ):
                return {"saved": False, "reason": "已有待验证经验或新增样本不足3笔"}
        insert(
            db,
            key,
            version,
            "candidate",
            {"train": train, "asof": at, "source": source},
        )
    return {"saved": True, "version": version, "status": "待验证"}


def lessons(at, *, verified=False):
    if not ledger.path("strategy").exists():
        return []
    with ledger.database("strategy") as db:
        rows = db.execute(
            """SELECT c.*,v.created AS checked,v.body AS outcome FROM lessons c
          LEFT JOIN lessons v ON c.topic=v.topic AND c.version=v.version AND v.stage='validation' AND v.created<=?
          WHERE c.stage='candidate' AND c.created<=? ORDER BY c.created DESC,c.topic,c.version DESC""",
            (at, at),
        )
        result = []
        resolved = set()
        for row in rows:
            val = json.loads(row["outcome"]) if row["outcome"] else None
            if verified:
                if not val or row["topic"] in resolved:
                    continue
                resolved.add(row["topic"])
                if not val["passed"]:
                    continue
            result.append(
                json.loads(row["body"])
                | {
                    "conditions": json.loads(row["topic"]),
                    "version": row["version"],
                    "created": row["created"],
                    "checked": row["checked"],
                    "validation": val,
                }
            )
        return result


def validate(records, at):
    for case in lessons(at):
        if case["validation"]:
            continue
        topic = case["conditions"]
        rows = sample(records, topic, at, case["created"][:10])
        if len(rows) < 5 or len({x["day"] for x in rows}) < 3:
            continue
        result = summarize(rows)
        direction = 1 if case["train"]["mean_pct"] > 0 else -1
        support = mean(r["pct"] * direction > 0 for r in rows)
        result["passed"] = result["mean_pct"] * direction > 0 and support >= 0.6
        key = json.dumps(topic, sort_keys=True, ensure_ascii=False)
        with ledger.database("strategy", True) as db:
            insert(db, key, case["version"], "validation", result)


def maintain(now):
    if now.weekday() >= 5:
        return
    at = now.isoformat(timespec="microseconds")
    with ledger.database("live") as db:
        review = db.execute(
            "select max(day) from reviews where created<=?", (at,)
        ).fetchone()[0]
    if not review:
        return
    with ledger.database("strategy") as db:
        if db.execute("select 1 from runs where day=?", (review,)).fetchone():
            return
    data = feedback.snapshot(at)
    records = [r for r in data["records"] if r["day"] <= review]
    validate(records, at)
    for intent in sorted({r["intent"] for r in records if r["qty"]}):
        propose(records, {"intent": intent, "window": "30m"}, at, "日结统计")
    with ledger.database("strategy", True) as db:
        db.execute("insert into runs values(?)", (review,))


def hints(s, *, relevant=None):
    groups = (s.get("pulse") or {}).get("groups", {})
    phase = (s.get("pulse") or {}).get("breadth", {}).get("phase")
    result = []
    cases = lessons(s["stamp"], verified=True)
    if relevant is not None:
        groups = {c: g for c, g in groups.items() if c in relevant}
        # Specific, validated cases precede general cases; preserve recency within a class.
        cases.sort(key=lambda case: "industry" not in case["conditions"])
    for case in cases:
        cond = case["conditions"]
        if "phase" in cond and (
            phase != cond["phase"] or cond["industry"] not in groups.values()
        ):
            continue
        val = case["validation"]
        result.append(
            cond
            | {
                "version": case["version"],
                "n": val["n"],
                "方向均值%": val["mean_pct"],
                "验证时间": case["checked"],
            }
        )
        if len(result) == 3:
            break
    return result


def schema(name):
    props = {}
    required = []
    if name != "get_strategy_performance":
        props["symbol"] = {"type": "string"}
    if name in ("get_trading_plan", "get_similar_trades"):
        required.append("symbol")
    if name in ("get_similar_trades", "save_strategy_memory"):
        props["intent"] = {"type": "string", "enum": list(INTENTS)}
        required.append("intent")
    if name == "save_strategy_memory":
        props["window"] = {"type": "string", "enum": list(feedback.WINDOWS)}
        required.append("window")
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": DESCRIPTIONS[name],
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def execute(fn, s, allowed):
    at = s["stamp"]
    name = fn["name"]
    audit = {"name": name, "asof": at}
    try:
        args = json.loads(fn["arguments"])
        params = schema(name)["function"]["parameters"]
        if (
            not isinstance(args, dict)
            or not set(params["required"]) <= args.keys() <= params["properties"].keys()
        ):
            raise ValueError
        for k, v in args.items():
            if not isinstance(v, str) or v not in params["properties"][k].get(
                "enum", [v]
            ):
                raise ValueError
        c = args.get("symbol")
        if c is not None and (c not in allowed or c not in s["quotes"]):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        return audit | {"error": "参数不符或代码不在本轮报价内"}
    audit["args"] = args
    topic = {k: v for k, v in args.items() if k != "symbol"}
    if c and name in ("get_similar_trades", "save_strategy_memory"):
        pulse = s.get("pulse") or {}
        industry = pulse.get("groups", {}).get(c)
        phase = pulse.get("breadth", {}).get("phase")
        if not industry or not phase:
            return audit | {"error": "缺少当时的行业或市场阶段"}
        topic.update(industry=industry, phase=phase)
    if name == "get_trading_plan":
        with ledger.database("live") as db:
            cycles = holding_plans.cycles(db, at, c)
            cycle = cycles[-1] if cycles else None
            timeline = feedback.plans(db, at, c)
            trades = [
                {
                    k: r.get(k)
                    for k in (
                        "decided",
                        "intent",
                        "price",
                        "quantity",
                        "error",
                        "reason",
                    )
                }
                for r in ledger.events(db, cutoff=at)
                if r["model"] == feedback.MODEL and r["symbol"] == c
            ]
        if cycle:
            start = cycle["history"][0]["decided"]
            timeline = [x for x in timeline if x["time"] >= start]
            trades = [x for x in trades if x["decided"] >= start]
        buys = [
            x
            for x in timeline
            if x.get("side") == "BUY"
            and x.get("strategy")
            and any(t["decided"] == x["time"] and t["price"] for t in trades)
        ]
        result = {
            "cycle": (
                {k: v for k, v in cycle.items() if k != "history"}
                | holding_plans.assess(cycle, s, at)
                | {"entry": cycle["history"][0], "changes": cycle["history"][-4:]}
                if cycle
                else None
            ),
            "first_buy": buys[0] if buys else None,
            "latest_buy": buys[-1] if buys else None,
            "recent": timeline[-4:],
            "execution": trades[-4:],
        }
    else:
        data = feedback.snapshot(at)
        if name == "get_strategy_performance":
            result = data["performance"]
        elif name == "save_strategy_memory":
            if datetime.fromisoformat(at).weekday() >= 5 or ledger.now().weekday() >= 5:
                return audit | {"error": "周末不写入"}
            result = propose(data["records"], topic, at, "DeepSeek")
            audit["status"] = result.get("status") or result.get("reason")
        else:
            rows = [
                r
                for r in data["records"]
                if r["qty"]
                and matches(r, topic)
                and (name == "get_similar_trades" or not c or r["symbol"] == c)
            ]
            result = rows[-3:][::-1]
    return audit | {"result": result}
