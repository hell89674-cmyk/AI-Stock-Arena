"""Record-date holdings, cash dividends and bonus shares for the live simulator."""

import json
from datetime import date
from decimal import Decimal

from . import ledger, market


def path(record):
    return ledger.DATA / "actions" / (record + ".json")


def download(codes, record):
    import baostock as bs

    if bs.login().error_code != "0":
        raise ValueError("权益分派源不可用")
    rows = {}
    try:
        years = [int(record[:4])]
        if record[5:] >= "12-25":
            years.append(years[0] + 1)
        for code in sorted(codes):
            key = ("sh." if code.startswith("6") else "sz.") + code
            for year in years:
                r = bs.query_dividend_data(key, year=year, yearType="operate")
                if r.error_code != "0":
                    raise ValueError("权益查询失败")
                for item in r.get_data().to_dict("records"):
                    if item["dividRegistDate"] == record:
                        if code in rows:
                            raise ValueError("同日多笔分派待核对")
                        rows[code] = item
    finally:
        bs.logout()
    return rows


def refresh(codes, record):
    rows = download(codes, record)
    target = path(record)
    target.parent.mkdir(exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(
        ledger.encode(
            {"seen": ledger.now().isoformat(), "codes": sorted(codes), "rows": rows}
        ),
        encoding="utf8",
    )
    tmp.replace(target)


def distribution(row, qty, record, day):
    ex = row["dividOperateDate"]
    if not (
        row["dividRegistDate"] == record
        and row["dividPlanDate"]
        and row["dividPlanDate"] <= record < ex <= day
    ):
        raise ValueError
    cash = market.fen(Decimal(row["dividCashPsBeforeTax"] or 0) * qty)
    shares = (
        sum(Decimal(row[k] or 0) for k in ("dividStocksPs", "dividReserveToStockPs"))
        * qty
    )
    if shares != int(shares) or min(cash, shares) < 0 or not (cash or shares):
        raise ValueError
    pay = row["dividPayDate"] if cash else ex
    listing = row["dividStockMarketDate"] if shares else ex
    for value in (ex, pay, listing):
        if date.fromisoformat(value).isoformat() != value or value < ex:
            raise ValueError
    return {
        "cash": cash,
        "shares": int(shares),
        "pay": pay,
        "listing": listing,
        "record": record,
    }


def apply(accounts, record, stamp, quotes, previous):
    """Only called on a day transition, never reprocess the same opening snapshot."""
    day = stamp[:10]
    target = path(record)
    cache = json.loads(target.read_text(encoding="utf8")) if target.exists() else {}
    if cache.get("seen", "") > stamp:
        cache = {}
    reports = {}
    for model, a in accounts.items():
        notes = []
        pending = a.get("rights", [])
        for c, p in a["positions"].items():
            row = cache.get("rows", {}).get(c)
            if not row:
                if c not in cache.get("codes", []):
                    notes.append(f"{c} 登记日权益数据未核验")
                elif (
                    c in previous
                    and c in quotes
                    and previous[c]["close"] != quotes[c]["prev"]
                ):
                    notes.append(f"{c} 昨收参考价变化，权益待核对")
                continue
            try:
                right = distribution(row, p["qty"], record, day)
            except (KeyError, ValueError, ArithmeticError):
                notes.append(f"{c} 分派日期或零股待核对，未入账")
                continue
            p["qty"] += right["shares"]
            pending.append(right | {"code": c})
            notes.append(
                f"{c} 登记 {record}，税前红利 {right['cash'] / 100:.2f} 元，送转 {right['shares']} 股"
            )
        remaining = []
        for item in pending:
            if item["cash"] and item["pay"] <= day:
                a["cash"] += item["cash"]
                notes.append(f"{item['code']} 红利到账 {item['cash'] / 100:.2f} 元")
                item["cash"] = 0
            if item["shares"] and item["listing"] <= day:
                notes.append(f"{item['code']} 送转上市 {item['shares']} 股")
                item["shares"] = 0
            if item["cash"] or item["shares"]:
                remaining.append(item)
        a["rights"] = remaining
        a["receivable"] = sum(r["cash"] for r in remaining)
        reports[model] = notes
    return reports
