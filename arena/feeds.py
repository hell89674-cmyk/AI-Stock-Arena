"""Download completed market days for local intraday replay. No brokerage access."""

import json
from datetime import date, time, timedelta

from . import ledger, market
from .engine import limits

CODES = ("600036", "000001", "600030", "300059", "601318")
START = date(2026, 11, 2)
# End timestamps of the two continuous sessions, including closing auction.
ENDS = [
    f"{t // 60:02}{t % 60:02}"
    for base in (570, 780)
    for t in range(base + 5, base + 121, 5)
]


def folder():
    return ledger.DATA / "bars"


def read_bars(day, code, quote, frame):
    if quote["halted"]:
        return [[quote["prev"], quote["prev"], 0]] * 48
    expected = [day.replace("-", "") + t + "00000" for t in ENDS]
    if frame is None or list(frame["time"]) != expected:
        raise ValueError(f"{day} {code} 盘中数据不完整")
    low, high = limits(code, quote["prev"])
    bars = []
    for row in frame.itertuples():
        opening, close = market.fen(row.open), market.fen(row.close)
        if not (low <= opening <= high and low <= close <= high):
            raise ValueError(f"{day} {code} 盘中价格异常")
        bars.append([opening, close, int(row.volume)])
    if bars[-1][1] != quote["close"]:
        raise ValueError(f"{day} {code} 日线与盘中收盘价不一致")
    return bars


def download():
    import baostock as bs

    directory = folder()
    directory.mkdir(parents=True, exist_ok=True)
    existing = sorted(directory.glob("????-??-??.json"))
    start = (
        date.fromisoformat(existing[-1].stem) + timedelta(days=1) if existing else START
    )
    now = ledger.now()
    end = min(
        now.date() - timedelta(days=int(now.time() < time(18))),
        start + timedelta(days=60),
    )
    if start > end:
        return 0
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock 服务不可用")
    try:
        dates = {"start_date": str(start), "end_date": str(end)}
        cal = bs.query_trade_dates(**dates).get_data()
        days = list(cal.loc[cal.is_trading_day == "1", "calendar_date"])
        if not days:
            return 0
        levels = market.index_history(start, end)
        daily, frames = {}, {}
        for code in CODES:
            key = ("sh." if code.startswith("6") else "sz.") + code
            daily[code] = (
                bs.query_history_k_data_plus(
                    key,
                    "date,open,close,preclose,tradestatus,isST",
                    **dates,
                    frequency="d",
                    adjustflag="3",
                )
                .get_data()
                .set_index("date")
            )
            intraday = bs.query_history_k_data_plus(
                key,
                "date,time,open,close,volume",
                **dates,
                frequency="5",
                adjustflag="3",
            ).get_data()
            frames[code] = {d: group for d, group in intraday.groupby("date")}
        for day in days:
            quotes, bars = {}, {}
            for code in CODES:
                q = market.from_bar(code, daily[code].loc[day])
                quotes[code] = q
                bars[code] = read_bars(day, code, q, frames[code].get(day))
            record = {
                "day": day,
                "level": levels[date.fromisoformat(day)],
                "quotes": quotes,
                "bars": bars,
            }
            path = directory / (day + ".json")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record), encoding="utf8")
            tmp.rename(path)
        return len(days)
    finally:
        bs.logout()


if __name__ == "__main__":
    print("新增回放交易日", download())
