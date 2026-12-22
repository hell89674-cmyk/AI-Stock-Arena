"""Time-bounded technical analysis of closed bars only."""

from datetime import date, timedelta
from itertools import groupby
from math import sqrt

from . import ledger
from .candles import SLOTS, SOURCE, Bar, read

MAX_FACTOR_AGE = 5


def merge(rows):
    amounts = [b.amount for b in rows]
    return Bar(
        rows[-1].end,
        rows[0].open,
        max(b.high for b in rows),
        min(b.low for b in rows),
        rows[-1].close,
        sum(b.volume for b in rows),
        None if None in amounts else sum(amounts),
    )


def aggregate(rows, period, at):
    if period in ("1", "day"):
        return rows
    if period == "week":

        def monday(day):
            return day - timedelta(days=day.weekday())

        weeks = groupby(rows, lambda b: monday(date.fromisoformat(b.end[:10])))
        return [
            merge(list(group))
            for week, group in weeks
            if week < monday(at.date()) and str(week) >= rows[0].end[:10]
        ]
    minutes = int(period)

    def bucket(b):
        return b.end[:10], (SLOTS[b.end[11:]] - 1) // minutes

    result = []
    for (_, i), values in groupby(rows, bucket):
        group = list(values)
        expected = minutes - 2 if (i + 1) * minutes == 240 else minutes
        if len(group) == expected:
            result.append(merge(group))
    return result


def bp(value, base):
    return round(10000 * (value / base - 1)) if base else None


def vwap_price(rows):
    volume = sum(b.volume for b in rows)
    if volume and all(b.amount is not None for b in rows):
        return sum(b.amount for b in rows) / volume
    return None


def summary(rows, daily, minute, *, include_vwap=False):
    if not rows:
        return None
    n = SLOTS[rows[-1].end[11:]]
    age = minute - n
    if not 0 <= age <= MAX_FACTOR_AGE:
        return None
    price = rows[-1].close

    def window(width):
        # The last 5 minutes contain 14:56, 14:57 and the auction at 15:00.
        count = width - 2 if n == 240 else width
        if len(rows) >= count and SLOTS[rows[-count].end[11:]] == n - width + 1:
            return rows[-count:]
        return []

    five, ten, fifteen = window(5), window(10), window(15)
    prior = sum(b.volume for b in ten[: -len(five)]) if five else 0
    ratio = round(100 * sum(b.volume for b in five) / prior) if prior else None
    vwap = vwap_price(window(n))
    change5 = bp(price, five[0].open) if five else None
    change15 = bp(price, fifteen[0].open) if fifteen else None
    ma = sum(b.close for b in daily[-20:]) / 20 if len(daily) >= 20 else None
    values = [age, change5, change15, ratio, bp(price, vwap), bp(price, ma)]
    return (values, vwap) if include_vwap else values


def factors(codes, at, *, stale=None):
    minute = SLOTS.get(
        at.strftime("%H:%M"), 120 if at.strftime("%H:%M") == "13:00" else 0
    )
    result = {}
    if not minute:
        return result
    with ledger.database("candles") as db:
        for code in codes:
            bars = read(db, code, 1, at, 240, str(at.date()))
            if bars:
                if minute - SLOTS[bars[-1].end[11:]] > MAX_FACTOR_AGE:
                    if stale is not None:
                        stale.add(code)
                    continue
                daily = read(db, code, 240, at, 20)
                item = summary(bars, daily, minute)
                if item:
                    result[code] = item
    return result


def indicators(rows):
    # Prices stay in fen, including fractional moving averages.
    prices = []
    result = []
    short = long = signal = gain = loss = atr = 0
    k = d = 50
    for i, b in enumerate(rows):
        prev = prices[-1] if prices else b.close
        prices.append(b.close)

        def ma(n):
            return sum(prices[-n:]) / n if len(prices) >= n else None

        m = ma(20)
        width = 2 * sqrt(sum((x - m) ** 2 for x in prices[-20:]) / 20) if m else None
        short = short + (b.close - short) * 2 / 13 if i else b.close
        long = long + (b.close - long) * 2 / 27 if i else b.close
        dif = short - long
        signal += (dif - signal) * 2 / 10
        true_range = max(prev, b.high) - min(prev, b.low)
        atr += (true_range - atr) / min(i + 1, 14)
        if i:
            gain += (max(0, b.close - prev) - gain) / min(i, 14)
            loss += (max(0, prev - b.close) - loss) / min(i, 14)
        if i >= 8:
            nine = rows[i - 8 : i + 1]
            high = max(v.high for v in nine)
            low = min(v.low for v in nine)
            rsv = 100 * (b.close - low) / (high - low) if high > low else 50
            k = (2 * k + rsv) / 3
            d = (2 * d + k) / 3
        result.append(
            {
                "end": b.end,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "ma5": ma(5),
                "ma10": ma(10),
                "ma20": m,
                "ma60": ma(60),
                "boll": [m + width, m - width] if m else None,
                "macd": [dif, signal, 2 * (dif - signal)] if i >= 33 else None,
                "rsi": 100 * gain / (gain + loss) if i >= 14 and gain + loss else None,
                "kdj": [k, d, 3 * k - 2 * d] if i >= 8 else None,
                "atr": atr if i >= 13 else None,
            }
        )
    return result


def chart(code, period, at, *, native=False):
    daily = period in ("day", "week")
    scale = 240 if daily else int(period) if native else 1
    with ledger.database("candles") as db:
        rows = read(db, code, scale, at, 600 if daily else 12000)
    bars = rows if native and not daily else aggregate(rows, period, at)
    return {
        "source": SOURCE,
        "period": period,
        "code": code,
        "bars": indicators(bars)[-120:],
    }
