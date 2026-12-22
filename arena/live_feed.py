"""Read-only quote snapshots. Never sends orders or account data."""

import json
import os
from contextlib import nullcontext
from datetime import datetime, timedelta

import httpx

from . import ledger, market
from .engine import limits

SOURCE = "Tushare rt_k" if os.getenv("ARENA_TUSHARE_TOKEN") else "腾讯公开行情"


def calendar(today):
    path = ledger.DATA / "calendar.json"
    days = json.loads(path.read_text()) if path.exists() else {}
    if str(today) not in days or str(today + timedelta(days=1)) not in days:
        import baostock as bs

        if bs.login().error_code != "0":
            raise ValueError("交易日历获取失败")
        try:
            frame = bs.query_trade_dates(
                start_date=str(today - timedelta(days=24)),
                end_date=str(today + timedelta(days=40)),
            ).get_data()
            days.update(
                {r.calendar_date: r.is_trading_day == "1" for r in frame.itertuples()}
            )
            if str(today) not in days:
                raise ValueError("交易日历尚未发布")
            path.write_text(json.dumps(days))
        finally:
            bs.logout()
    return days


def quote(code, name, current, prev, volume, stamp):
    if not name.strip():
        raise ValueError("缺少股票名称")
    price, ref = market.fen(str(current)), market.fen(str(prev))
    halted = int(volume) == 0
    low, high = limits(code, ref)
    if ref <= 0 or int(volume) < 0 or (not halted and not low <= price <= high):
        raise ValueError("价格或成交量异常")
    return {
        "name": name,
        "prev": ref,
        "close": ref if halted else price,
        "volume": int(volume),
        "st": "ST" in name.upper().replace(" ", ""),
        "halted": halted,
        "time": stamp.replace(tzinfo=ledger.CN).isoformat(),
    }


def tencent_shares(code, raw):
    # Tencent field 6 is shares on STAR, 100-share lots on other A shares.
    return int(raw) if code.startswith(("688", "689")) else int(raw) * 100


def normalize_snapshot(snapshot):
    """Only normalize decoded, legacy Tencent data in memory. Never rewrite the ledger."""
    if snapshot.get("source") == "腾讯公开行情" and "volume_unit" not in snapshot:
        for code, q in snapshot.get("quotes", snapshot.get("closed", {})).items():
            if code.startswith(("688", "689")):
                q["volume"] //= 100
        snapshot["volume_unit"] = "shares"
    return snapshot


def enrich(q, fields):
    """Optional Tencent fields never determine stock eligibility."""
    if len(fields) < 50 or q["halted"]:
        return
    try:
        amount = int(float(fields[35].split("/")[2]))
        if amount > 0:
            q["amount_yuan"] = amount
        high, low = (market.fen(fields[i]) for i in (33, 34))
        if 0 < low <= q["close"] <= high:
            q["amplitude"] = round(100 * (high - low) / q["prev"], 2)
        ratio = float(fields[49])
        if 0 < ratio < 1e6:
            q["volume_ratio"] = ratio
    except (ArithmeticError, ValueError, IndexError):
        pass
    try:
        # Volumes in book levels are displayed in the provider's original units.
        def levels(start):
            return [
                [market.fen(fields[i]), int(fields[i + 1])]
                for i in range(start, start + 10, 2)
            ]

        bids, asks = levels(9), levels(19)
        if any(px and size for px, size in bids + asks) and all(
            px >= 0 and size >= 0 for px, size in bids + asks
        ):
            q["book"] = {
                "bids": bids,
                "asks": asks,
                "spread": asks[0][0] - bids[0][0]
                if bids[0][0] and asks[0][0]
                else None,
            }
    except (ValueError, ArithmeticError):
        pass


def exchange(code):
    if code.startswith(("92", "8", "4")):
        return "bj"
    return "sh" if code.startswith("6") else "sz"


def observation_quote(code, fields):
    # The broader universe includes IPOs and special limits. Never infer its
    # limit from the narrower simulation engine. Use only provider prices.
    price, prev = market.fen(fields[3]), market.fen(fields[4])
    volume = tencent_shares(code, fields[6])
    if prev <= 0 or volume < 0 or (volume and price <= 0) or not fields[1].strip():
        raise ValueError("无效观察报价")
    stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S").replace(tzinfo=ledger.CN)
    q = {
        "name": fields[1],
        "prev": prev,
        "close": price if volume else prev,
        "volume": volume,
        "st": "ST" in fields[1].upper().replace(" ", ""),
        "halted": volume == 0,
        "time": stamp.isoformat(),
        "upper": None,
    }
    if len(fields) > 48 and fields[47] and fields[48]:
        try:
            upper, lower = market.fen(fields[47]), market.fen(fields[48])
            if 0 < lower < prev < upper and lower <= q["close"] <= upper:
                q["upper"] = upper
        except ArithmeticError:
            pass
    return q


def tencent(client, batch, *, observation=False):
    keys = {c: exchange(c) + c for c in batch}
    response = client.get("https://qt.gtimg.cn/q=" + ",".join(keys.values()))
    response.raise_for_status()
    out = {}
    for line in response.content.decode("gb18030").strip().splitlines():
        key, _, body = line.partition('="')
        fields = body.split("~")
        if len(fields) < 31 or key != "v_" + keys.get(fields[2], ""):
            continue
        code = fields[2]
        try:
            out[code] = (
                observation_quote(code, fields)
                if observation
                else quote(
                    code,
                    fields[1],
                    fields[3],
                    fields[4],
                    tencent_shares(code, fields[6]),
                    datetime.strptime(fields[30], "%Y%m%d%H%M%S"),
                )
            )
            enrich(out[code], fields)
        except (ValueError, ArithmeticError):
            continue
    return out


def tushare(client, batch):
    codes = [c + (".SH" if c.startswith("6") else ".SZ") for c in batch]
    body = {
        "api_name": "rt_k",
        "token": os.environ["ARENA_TUSHARE_TOKEN"],
        "params": {"ts_code": ",".join(codes)},
        "fields": "ts_code,name,close,pre_close,vol,trade_time",
    }
    response = client.post("https://api.tushare.pro", json=body)
    response.raise_for_status()
    data = response.json()["data"]
    rows = [dict(zip(data["fields"], r)) for r in data["items"]]
    return {
        r["ts_code"][:6]: quote(
            r["ts_code"][:6],
            r["name"],
            r["close"],
            r["pre_close"],
            r["vol"],
            datetime.fromisoformat(r["trade_time"]),
        )
        for r in rows
    }


def fetch(codes, *, client=None):
    codes = list(codes)
    provider = tushare if SOURCE == "Tushare rt_k" else tencent
    out = {}
    with (
        nullcontext(client) if client is not None else httpx.Client(timeout=8)
    ) as session:
        for i in range(0, len(codes), 100):
            batch = codes[i : i + 100]
            rows = provider(session, batch)
            out.update({c: rows[c] for c in batch if c in rows})
    return out


def load_pool():
    path = ledger.DATA / "hs300.json"
    return (
        normalize_snapshot(json.loads(path.read_text(encoding="utf8")))
        if path.exists()
        else {}
    )


def refresh_pool(asof, held):
    import akshare as ak

    frame = ak.index_stock_cons_csindex("000300")
    names = dict(zip(frame["成分券代码"], frame["成分券名称"]))
    updated = str(frame.iloc[0]["日期"])
    if (
        len(names) != 300
        or updated > str(ledger.now().date())
        or frame["日期"].nunique() != 1
        or any(len(c) != 6 or not c.isdigit() for c in names)
    ):
        raise ValueError("沪深300名单异常")
    # Closing snapshots are only for the monitor, never for execution.
    rows = fetch(dict.fromkeys([*names, *held]))
    closed = {
        c: q
        for c, q in rows.items()
        if q["time"][:10] == asof and q["time"][11:16] >= "15:00"
    }
    pool = {
        "asof": asof,
        "updated": updated,
        "names": names,
        "closed": closed,
        "source": SOURCE,
        "volume_unit": "shares",
    }
    path = ledger.DATA / "hs300.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(ledger.encode(pool), encoding="utf8")
    tmp.replace(path)
    return pool
