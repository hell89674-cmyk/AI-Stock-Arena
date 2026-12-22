"""Read-only order checks and matching for the minute simulator. Amounts in fen."""

from .engine import execute, fees, limits, trade_capacity

MAX_POSITIONS = 8


def price_for(q, code, side):
    last = q["close"]
    book = q.get("book")
    if not book or q["halted"] or q["st"]:
        return last
    bid, ask = book["bids"][0], book["asks"][0]
    low, high = limits(code, q["prev"])
    if bid[0] and ask[0] and bid[0] > ask[0]:
        raise ValueError("盘口交叉，暂停本股撮合")
    buy = side == "BUY"
    px, size = ask if buy else bid
    if not px or not size:
        if (buy and last >= high) or (not buy and last <= low):
            return last
        raise ValueError("对手方无有效挂单")
    if not low <= px <= high:
        raise ValueError("盘口价格异常")
    return max(px, last) if buy else min(px, last)


def capacity(account, available, prices, code):
    q = prices[code]

    def bound(side):
        try:
            px = price_for(q, code, side)
        except ValueError:
            return 0
        view = prices if px == q["open"] else prices | {code: q | {"open": px}}
        return trade_capacity(account, available, view, code, MAX_POSITIONS)[
            int(side == "SELL")
        ]

    if not q.get("book"):
        return trade_capacity(account, available, prices, code, MAX_POSITIONS)
    return bound("BUY"), bound("SELL")


def check(account, available, prices, order):
    """Validate the entire order before applying any liquidity constraint."""
    c = order["symbol"]
    if c not in prices:
        return {"error": "本股缺少有效新报价"}
    q = prices[c]
    if (
        order["side"] == "BUY"
        and c not in account["positions"]
        and len(account["positions"]) >= MAX_POSITIONS
    ):
        return {"error": "账户已持有 8 只股票"}
    try:
        px = price_for(q, c, order["side"])
    except ValueError as exc:
        return {"error": str(exc)}
    trial = account | {"positions": account["positions"].copy()}
    result = execute(trial, available.copy(), prices | {c: q | {"open": px}}, order)
    if "error" in result:
        return result
    return result | {
        "reference": q["close"],
        "pricing": "对手一档" if q.get("book") else "最新价估算",
        "slippage": abs(px - q["close"]) * order["quantity"],
        "cash_after": trial["cash"],
    }


def match(account, available, prices, order, volume):
    probe = check(account, available, prices, order)
    info = {"volume_delta": volume}
    if "error" in probe:
        return info | probe
    if volume <= 0:
        return info | {
            "cancelled": order["quantity"] if volume == 0 else 0,
            "error": "累计成交量回退，暂停本股撮合" if volume < 0 else "没有新增成交量",
        }
    c = order["symbol"]
    qty = order["quantity"]
    if volume < qty:
        qty = (
            (volume if volume >= 200 else 0)
            if c.startswith("688")
            else volume // 100 * 100
        )
    if not qty:
        return info | {
            "error": "新增成交量不足最小成交单位",
            "cancelled": order["quantity"],
        }
    view = prices | {c: prices[c] | {"open": probe["price"]}}
    result = execute(account, available, view, order | {"quantity": qty})
    if "error" in result:
        return info | result
    return (
        info
        | result
        | {
            "quantity": qty,
            "reference": probe["reference"],
            "pricing": probe["pricing"],
            "slippage": abs(probe["price"] - probe["reference"]) * qty,
            "position_after": account["positions"].get(c, {}).get("qty", 0),
        }
    )


def costs(q, order):
    """Quote the expected first leg and the opposite leg's break-even fill price."""
    sell = order["side"] == "SELL"
    qty = order["quantity"]
    c = order["symbol"]
    price = price_for(q, c, order["side"])

    def net(px, is_sell):
        gross = px * qty
        return (gross if is_sell else -gross) - sum(fees(gross, is_sell).values())

    initial = net(price, sell)
    low, high = limits(c, q["prev"])
    # Solve in whole fen, including each leg's separately rounded fees.
    left, right = low, high
    while left <= right:
        mid = (left + right) // 2
        profitable = initial + net(mid, not sell) >= 0
        if profitable == sell:
            left = mid + 1
        else:
            right = mid - 1
    target = right if sell else left
    return {
        "price": price,
        "fees": fees(price * qty, sell),
        "cash_change": initial,
        "slippage": abs(price - q["close"]) * qty,
        "reference": q["close"],
        "对手价来源": "对手一档" if q.get("book") else "最新价估算",
        "反向": "BUY" if sell else "SELL",
        "做T保本成交价": target if low <= target <= high else None,
        "说明": "单位分，含双边费用。反向按相同股数实际成交价，空值表示超出今日价格区间。仍受T+1与成交量限制。",
    }
