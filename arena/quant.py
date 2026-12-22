"""Two local rules on independent, cash-only books. No LLM or broker connection."""

import json
from datetime import date, time, timedelta

from . import feeds, ledger
from .engine import MODELS, execute


def remaining(last):
    stamp = ledger.now()
    cutoff = stamp.date() - timedelta(days=int(stamp.time() < time(18)))
    return [
        path
        for path in sorted(feeds.folder().glob("????-??-??.json"))
        if (not last or path.stem > last) and path.stem <= str(cutoff)
    ]


def signal(model, price, prev, base, available, position, phase, last):
    """Only receive the just-completed close, previous close and current book."""
    if base == 0:
        if phase:
            return None
        qty = 850000 // price // 100 * 100
        return ("BUY", qty, "用约 8,500 元建立底仓，次日才可卖") if qty else None
    if phase == "done":
        return None
    if phase:
        side, entry, qty, _ = phase
        bought = side == "BUY"
        move = (price - entry) / entry * (1 if bought else -1)
        if not last and move < 0.008:
            return None
        reason = "尾盘尝试恢复日初股数" if last else "价差达到 0.8%，尝试恢复底仓"
        return ("SELL" if bought else "BUY", qty, reason)
    if last or not available or not position:
        return None
    qty = min(available, max(100, 450000 // price // 100 * 100))
    change = price / prev - 1
    if model == "GPT" and change <= -0.008:
        return "BUY", qty, f"较昨收 {change:.2%}，低吸后择机卖出昨仓"
    if model == "DeepSeek" and change >= 0.008:
        return "SELL", qty, f"较昨收 +{change:.2%}，卖出昨仓后等待回补"
    return None


def track_fill(phases, base, order, fill):
    code = order["symbol"]
    if "price" in fill:
        if code in phases:
            _, entry, qty, entry_fee = phases[code]
            spread = (fill["price"] - entry) * (1 if order["side"] == "SELL" else -1)
            fill["pair_net"] = (
                spread * qty
                - entry_fee
                - sum(fill[k] for k in ("commission", "transfer", "stamp"))
            )
            phases[code] = "done"
        elif code not in base:
            phases[code] = "done"
        else:
            phases[code] = (
                order["side"],
                fill["price"],
                order["quantity"],
                sum(fill[k] for k in ("commission", "transfer", "stamp")),
            )
    elif code not in phases:
        phases[code] = "done"


def run_session(account, model, quotes, bars):
    available = {k: p["qty"] for k, p in account["positions"].items()}
    base = available.copy()
    phases = {}
    events = []
    # 09:45 ... 11:30, 13:15 ... 14:45. Leave one full five-minute bar
    # between decision close and simulated execution at the following bar open.
    for i in range(2, 47, 3):
        orders = []
        for code, q in quotes.items():
            if q["halted"] or q["st"]:
                continue
            order = signal(
                model,
                bars[code][i][1],
                q["prev"],
                base.get(code, 0),
                available.get(code, 0),
                account["positions"].get(code),
                phases.get(code),
                i == 44,
            )
            if order:
                side, qty, reason = order
                orders.append(
                    {"symbol": code, "side": side, "quantity": qty, "reason": reason}
                )
        if not orders:
            continue
        prices = {
            k: {
                "open": bars[k][i + 2][0],
                "prev": q["prev"],
                "halted": q["halted"],
                "st": q["st"],
            }
            for k, q in quotes.items()
        }
        results = []
        for order in orders:
            code = order["symbol"]
            fill = execute(account, available, prices, order)
            track_fill(phases, base, order, fill)
            # First bar after the lunch break starts at 13:00.
            minute = feeds.ENDS[i + 1]
            fill["filled_at"] = minute[:2] + ":" + minute[2:]
            results.append(fill)
        t = feeds.ENDS[i]
        events.append((t[:2] + ":" + t[2:], orders, results))
    account["equity"] = account["cash"] + sum(
        p["qty"] * quotes[k]["close"] for k, p in account["positions"].items()
    )
    return events


def replay(db, expected, count):
    last = ledger.latest(db)
    if (last["day"] if last else None) != expected:
        raise ValueError("账本已更新，请刷新页面")
    paths = remaining(expected)[:count]
    if not paths:
        raise ValueError("没有可回放的交易日，请先更新行情")
    for path in paths:
        daily = json.loads(path.read_text(encoding="utf8"))
        bars = daily.pop("bars")
        day = daily["day"]
        if day != path.stem or date.fromisoformat(day) > ledger.now().date():
            raise ValueError("行情日期异常")
        if not last:
            ledger.post(db, daily)
        else:
            accounts = json.loads(last["accounts"])
            fills = []
            for model in MODELS:
                events = run_session(accounts[model], model, daily["quotes"], bars)
                for t, orders, results in events:
                    stamp = f"{day}T{t}:00+08:00"
                    ident = db.execute(
                        "INSERT INTO decisions VALUES (NULL,?,?,?,?,?)",
                        (
                            model,
                            stamp,
                            ledger.now().isoformat(),
                            day,
                            ledger.encode(orders),
                        ),
                    ).lastrowid
                    fills.append((ident, day, ledger.encode(results)))
            db.execute(
                "INSERT INTO days VALUES (?,?,?)",
                (day, ledger.encode(daily), ledger.encode(accounts)),
            )
            db.executemany("INSERT INTO results VALUES (?,?,?)", fills)
        last = ledger.latest(db)
