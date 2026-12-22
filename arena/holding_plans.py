"""Position lifecycles reconstructed from fills and accepted non-trading revisions."""

import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import ledger

MODEL = "DeepSeek"
PROMPT = (
    "新建或调整strategy时请给review_at(未来北京时间YYYY-MM-DD HH:MM)，能量化时补verify(验证)、invalidate(失效)。"
    "条件对象含price_gte或price_lte(整数分)、volume_ratio_gte或volume_ratio_lte"
    "(近5分钟量/此前5分钟量，倍)，至少一项，同时满足。"
    "持仓计划提示仅供复核，非授权。修订优先于原买入计划。到期请复核，修改已有持仓计划用plan_updates数组，每项含symbol、reason和完整strategy，"
    "修订reason建议60字内，可选deviation限60字。同股勿同时下单。复核不下单，自动卖出只看自动卖出列表。"
)


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    price_gte: int | None = Field(default=None, gt=0)
    price_lte: int | None = Field(default=None, gt=0)
    volume_ratio_gte: float | None = Field(default=None, ge=0)
    volume_ratio_lte: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("观察条件不能为空")
        if (self.price_gte is not None and self.price_lte is not None) or (
            self.volume_ratio_gte is not None and self.volume_ratio_lte is not None
        ):
            raise ValueError("同一指标只允许一个方向")
        return self


class Strategy(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, str_min_length=1, str_max_length=32
    )
    horizon: str
    take_profit: str
    stop_loss: str
    intraday: str
    review_at: str | None = None
    verify: Condition | None = None
    invalidate: Condition | None = None

    @field_validator("review_at")
    @classmethod
    def valid_time(cls, value):
        if value is not None:
            parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")
            if parsed.strftime("%Y-%m-%d %H:%M") != value:
                raise ValueError("需要北京时间 YYYY-MM-DD HH:MM")
        return value


class RevisedStrategy(Strategy):
    # Non-executable explanations can need more room than the original buy plan.
    model_config = ConfigDict(str_max_length=96)


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: str = Field(pattern=r"^[0-9]{6}$")
    reason: str = Field(min_length=1)
    deviation: str | None = Field(default=None, min_length=1, max_length=60)
    strategy: RevisedStrategy


def cycles(db, at, symbol=None):
    """The original entry survives additions. A zero balance ends that cycle."""
    changes = []
    for seen, batch in ledger.event_batches(db, cutoff=at):
        for e in batch:
            if e["model"] != MODEL or not e.get("price"):
                continue
            if symbol and e["symbol"] != symbol:
                continue
            changes.append((seen, e))
    for row in db.execute(
        "SELECT seen,body FROM plan_changes WHERE seen<=? ORDER BY seen", (at,)
    ):
        update = json.loads(row["body"])
        if not symbol or update["symbol"] == symbol:
            changes.append((row["seen"], update))

    active = {}
    result = []
    for seen, event in sorted(changes, key=lambda change: change[0]):
        code = event["symbol"]
        side = event.get("side")
        if code not in active:
            if side != "BUY":
                continue
            cycle = {
                "id": seen + "/" + code,
                "symbol": code,
                "opened": seen,
                "closed": None,
                "qty": 0,
                "history": [],
            }
            active[code] = cycle
            result.append(cycle)
        cycle = active[code]
        previous = cycle["qty"]
        qty = event.get("filled_qty", event.get("quantity", 0))
        if side:
            cycle["qty"] = event.get(
                "position_after", previous + (qty if side == "BUY" else -qty)
            )
        kind = "调整计划"
        if side == "BUY":
            kind = "加仓" if previous else "建仓"
        elif side == "SELL":
            kind = "减仓" if cycle["qty"] else "清仓"
        item = {
            "time": seen,
            "kind": kind,
            "qty": qty,
            "after": cycle["qty"],
            **{
                k: event[k]
                for k in (
                    "price",
                    "decided",
                    "reason",
                    "strategy",
                    "intent",
                    "deviation",
                )
                if event.get(k) is not None
            },
        }
        cycle["history"].append(item)
        if kind == "建仓" or (side != "SELL" and item.get("strategy")):
            cycle["current"] = item
        if not cycle["qty"]:
            cycle["closed"] = seen
            del active[code]
    return result


def _matches(rule, price, ratio):
    if not rule:
        return None
    matches = True
    for key, threshold in rule.items():
        value = price if key.startswith("price_") else ratio
        if value is None:
            return None
        matches &= value >= threshold if key.endswith("_gte") else value <= threshold
    return matches


def _fresh(seen, at, seconds):
    return (
        bool(seen)
        and 0
        <= (datetime.fromisoformat(at) - datetime.fromisoformat(seen)).total_seconds()
        <= seconds
    )


def assess(cycle, snapshot, at):
    """Evaluate against the supplied frozen view only. Never enqueue an action."""
    if cycle["closed"]:
        return {"status": "已清仓"}
    code = cycle["symbol"]
    plan = cycle["current"].get("strategy") or {}
    quote = snapshot.get("quotes", {}).get(code, {})
    stamp = snapshot.get("market_stamp") or snapshot.get("stamp")
    factor = snapshot.get("factors", {}).get(code)
    price = ratio = None
    if (
        code not in snapshot.get("paused", ())
        and not quote.get("halted")
        and _fresh(quote.get("time"), at, 55)
    ):
        price = quote.get("close")
        if (
            factor
            and _fresh(stamp, at, 75)
            and 0 <= factor[0] <= 1
            and factor[3] is not None
        ):
            ratio = factor[3] / 100
    verify = _matches(plan.get("verify"), price, ratio)
    invalid = _matches(plan.get("invalidate"), price, ratio)
    due = bool(plan.get("review_at") and plan["review_at"] <= at[:16].replace("T", " "))
    if invalid:
        status = "失效条件达成"
    elif due:
        status = "到期待复核"
    elif verify:
        status = "验证条件达成"
    elif (plan.get("verify") and verify is None) or (
        plan.get("invalidate") and invalid is None
    ):
        status = "数据不足"
    elif plan.get("review_at") or plan.get("verify") or plan.get("invalidate"):
        status = "观察中"
    else:
        status = "文字待复核"
    account = snapshot.get("accounts", {}).get(MODEL, {})
    held = account.get("positions", {}).get(code)
    same_day = bool(stamp and stamp[:10] == at[:10])
    available = snapshot.get("books", {}).get(MODEL, {}).get("available", {})
    control = snapshot.get("fast", {})
    rule = (
        control.get("rules", {}).get(code) if same_day and at[11:16] < "14:57" else None
    )
    return {
        "status": status,
        "due": due,
        "verified": verify,
        "invalidated": invalid,
        "price": price,
        "volume_ratio": ratio,
        "qty": held["qty"] if held else cycle["qty"],
        "available": available.get(code, 0) if same_day and held else None,
        "authorized": rule,
    }


def dashboard(db, snapshot, at):
    return [cycle | assess(cycle, snapshot, at) for cycle in cycles(db, at)]


def reminders(snapshot):
    """Compact review evidence, including revisions that did not generate a fill."""
    at = snapshot["stamp"]
    held = snapshot["accounts"][MODEL]["positions"]
    if not held:
        return {}
    notes = {}
    with ledger.database("live") as db:
        for cycle in cycles(db, at):
            code = cycle["symbol"]
            if cycle["closed"] or code not in held:
                continue
            current = cycle["current"]
            plan = current.get("strategy", {})
            state = assess(cycle, snapshot, at)
            revised = current["kind"] == "调整计划"
            if revised or state["status"] != "文字待复核":
                notes[code] = {
                    "状态": state["status"],
                    "到期": state["due"],
                    "验证": state["verified"],
                    "失效": state["invalidated"],
                    "复核时间": plan.get("review_at"),
                }
                if revised:
                    reason = current["reason"]
                    notes[code].update(
                        修订原因=reason if len(reason) <= 120 else reason[:119] + "…",
                        最新计划=plan,
                    )
                    if current.get("deviation"):
                        notes[code]["偏离原因"] = current["deviation"]
    return notes


def inject(body, snapshot):
    # This bounded supplement must not displace any stock's technical features.
    body["messages"][0]["content"] += PROMPT
    notes = reminders(snapshot)
    if notes:
        user = body["messages"][1]
        data = json.loads(user["content"])
        data["持仓计划提示"] = notes
        user["content"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
