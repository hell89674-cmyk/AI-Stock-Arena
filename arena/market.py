from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite
from random import Random

from .engine import STOCKS, limits

INDEX = "H00300"
DEMO_START = date(2026, 5, 6)


def next_demo(day):
    day += timedelta(days=1)
    while (
        day.weekday() >= 5
        or day.strftime("%m%d") in {"0619", "0925"}
        or "1001" <= day.strftime("%m%d") <= "1007"
    ):
        day += timedelta(days=1)
    if day.year != 2026:
        raise ValueError("演示日历截至 2026 年底")
    return day


def demo_market(day, prior):
    # Synthetic prices only. No lookups from later sessions.
    rng = Random(day.isoformat() + "65")
    market = rng.gauss(0.00045, 0.0075)
    factors = [rng.gauss(0.0017, 0.012), rng.gauss(0.001, 0.014)]
    quotes = {}
    for i, (code, (_, start)) in enumerate(STOCKS.items()):
        prev = prior["quotes"][code]["close"] if prior else start
        drift = market * 0.6 + factors[i // 6 % 2] + rng.gauss(0, 0.013)
        quotes[code] = {
            "prev": prev,
            "open": round(prev * (1 + rng.gauss(0, 0.003))),
            "close": round(prev * (1 + drift)),
            "halted": False,
            "st": False,
        }
    level = round(prior["level"] * (1 + market), 4) if prior else 6000
    return {"day": str(day), "level": level, "quotes": quotes}


def index_history(start, end):
    import akshare as ak

    data = ak.stock_zh_index_hist_csindex(
        symbol=INDEX,
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
    )
    rows = {
        row["日期"]: float(row["收盘"])
        for _, row in data.iterrows()
        if str(row["指数代码"]).upper() == INDEX and start <= row["日期"] <= end
    }
    if not rows or any(not isfinite(n) or n <= 0 for n in rows.values()):
        raise ValueError("没有有效的 H00300 收盘数据")
    return rows


def fen(num):
    return int((Decimal(num) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def from_bar(code, bar):
    if bar["tradestatus"] not in ("1", "0") or bar["isST"] not in ("1", "0"):
        raise ValueError(f"{code} 交易状态不明")
    halted = bar["tradestatus"] == "0"
    prev = fen(bar["preclose"])
    opening = prev if halted else fen(bar["open"])
    close = prev if halted else fen(bar["close"])
    low, high = limits(code, prev)
    if prev <= 0 or not (low <= opening <= high and low <= close <= high):
        raise ValueError(f"{code} 行情异常或不适用常规涨跌幅")
    return {
        "prev": prev,
        "open": opening,
        "close": close,
        "halted": halted,
        "st": bar["isST"] == "1",
    }


def public_market(last, end, codes):
    import baostock as bs

    start = last + timedelta(days=1) if last else end - timedelta(days=30)
    if start > end:
        raise ValueError("尚无新的已收盘交易日")
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock")
    try:
        cal = bs.query_trade_dates(start_date=str(start), end_date=str(end)).get_data()
        days = [
            date.fromisoformat(x)
            for x in cal.loc[cal.is_trading_day == "1", "calendar_date"]
        ]
        if not days:
            raise ValueError("区间内无交易日")
        day = min(days) if last else max(days)
        levels = index_history(day, day)
        quotes = {}
        for code in sorted(codes):
            key = ("sh." if code.startswith("6") else "sz.") + code
            frame = bs.query_history_k_data_plus(
                key,
                "date,open,close,preclose,tradestatus,isST",
                start_date=str(day),
                end_date=str(day),
                frequency="d",
                adjustflag="3",
            ).get_data()
            if len(frame) != 1 or frame.iloc[0]["date"] != str(day):
                raise ValueError(f"{day} 缺少 {code} 行情，未结算")
            quotes[code] = from_bar(code, frame.iloc[0])
        return {"day": str(day), "level": levels[day], "quotes": quotes}
    finally:
        bs.logout()
