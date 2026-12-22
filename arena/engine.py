"""All monetary amounts use integer fen. Quotes are unadjusted."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

INITIAL = 10_000_000
POSITION_LIMIT = 15
MODELS = ("GPT", "DeepSeek")
# A small universe of established listings, excluding IPO / no-limit sessions.
STOCKS = {
    "600036": ("招商银行", 3620),
    "000333": ("美的集团", 6830),
    "601318": ("中国平安", 5120),
    "600900": ("长江电力", 2430),
    "000001": ("平安银行", 1130),
    "600519": ("贵州茅台", 145000),
    "002594": ("比亚迪", 9820),
    "600030": ("中信证券", 2740),
    "300059": ("东方财富", 2110),
    "688981": ("中芯国际", 6010),
    "601398": ("工商银行", 730),
    "600276": ("恒瑞医药", 4650),
    "600000": ("浦发银行", 1120),
    "000858": ("五粮液", 12800),
    "300750": ("宁德时代", 25100),
    "601888": ("中国中免", 6600),
}


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: str = Field(pattern=r"^[0-9]{6}$")
    side: Literal["BUY", "SELL"]
    quantity: int = Field(strict=True, gt=0, le=1_000_000)
    reason: str = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["GPT", "DeepSeek"]
    decided_at: AwareDatetime
    orders: list[Order] = Field(min_length=1, max_length=50)


def ratio(n, d):
    return (n + d // 2) // d


def fees(value, sell):
    return {
        "commission": max(500, ratio(value * 25, 100000)),
        "transfer": ratio(value, 100000),
        "stamp": ratio(value, 2000) if sell else 0,
    }


def limits(code, prev):
    pct = 20 if code.startswith(("30", "688")) else 10
    return ratio(prev * (100 - pct), 100), ratio(prev * (100 + pct), 100)


def execute(account, available, quotes, order):
    code, qty = order["symbol"], order["quantity"]
    sell = order["side"] == "SELL"
    positions = account["positions"]
    lot = positions.get(code, {"qty": 0, "cost": 0})
    held = lot["qty"]
    q = quotes[code]
    if q["halted"]:
        return {"error": "停牌"}
    if q["st"]:
        return {"error": "禁止交易 ST 股票"}
    if sell and qty > held:
        return {"error": "持仓不足，禁止做空"}
    if sell and qty > available.get(code, 0):
        return {"error": "T+1 当日买入不可卖出"}
    if code.startswith("688"):
        if qty > 100000 or (qty < 200 and not (sell and qty == held)):
            return {"error": "科创板单笔 200 至 10 万股，零股须清仓"}
    elif (qty % 100 and not (sell and qty == held)) or (
        code.startswith("30") and qty > 300000
    ):
        return {"error": "须按 100 股整手交易，创业板限 30 万股"}
    price = q["open"]
    low, high = limits(code, q["prev"])
    if not sell and price >= high:
        return {"error": "涨停，买单不成交"}
    if sell and price <= low:
        return {"error": "跌停，卖单不成交"}
    value = price * qty
    charges = fees(value, sell)
    net = (value if sell else -value) - sum(charges.values())
    if account["cash"] + net < 0:
        return {"error": "现金不足，禁止融资"}
    pnl = None
    if sell:
        basis = ratio(lot["cost"] * qty, held)
        pnl = net - basis
        available[code] -= qty
        if qty == held:
            del positions[code]
        else:
            positions[code] = {"qty": held - qty, "cost": lot["cost"] - basis}
    else:
        equity = (
            account["cash"]
            + account.get("receivable", 0)
            + sum(p["qty"] * quotes[k]["open"] for k, p in positions.items())
        )
        if (qty + held) * price * 100 > POSITION_LIMIT * (
            equity - sum(charges.values())
        ):
            return {"error": "单股仓位超过 15%"}
        positions[code] = {"qty": held + qty, "cost": lot["cost"] - net}
    account["cash"] += net
    return {"price": price, **charges, "pnl": pnl}


def snapshot_prices(quotes):
    return {c: q | {"open": q["close"]} for c, q in quotes.items()}


def trade_capacity(account, available, prices, code, max_positions):
    """Maximum BUY and SELL shares separately at this snapshot, before other orders."""
    positions = account["positions"]
    held = positions.get(code, {}).get("qty", 0)
    star = code.startswith("688")
    step = 1 if star else 100
    maximum = 100000 if star else 300000 if code.startswith("30") else 1000000

    def fits(side, qty):
        # execute replaces individual lots. A fresh positions map isolates every trial.
        trial = account | {"positions": positions.copy()}
        order = {"symbol": code, "side": side, "quantity": qty}
        return "error" not in execute(trial, available.copy(), prices, order)

    sell = min(available.get(code, 0), held, maximum)
    if sell != held:
        sell -= sell % step
    if sell and not fits("SELL", sell):
        sell = 0
    if not held and len(positions) >= max_positions:
        return 0, sell

    # Only legal lots form a monotone range. Bound it before checking exact fees.
    price = prices[code]["open"]
    room = account["equity"] * POSITION_LIMIT // 100 - held * price
    upper = min(maximum, min(room, account["cash"]) // price) // step
    lower = 200 if star else 1
    buy = 0
    while lower <= upper:
        mid = (lower + upper) // 2
        if fits("BUY", mid * step):
            buy = mid * step
            lower = mid + 1
        else:
            upper = mid - 1
    return buy, sell


def settle(account, quotes, orders):
    available = {k: v["qty"] for k, v in account["positions"].items()}
    results = [execute(account, available, quotes, order) for order in orders]
    account["equity"] = account["cash"] + sum(
        p["qty"] * quotes[k]["close"] for k, p in account["positions"].items()
    )
    return results
