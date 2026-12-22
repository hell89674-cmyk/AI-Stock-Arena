"""Exchange listings for observation only. No execution or credentials."""

import json
from io import BytesIO

import httpx

from . import ledger, live_feed


def download():
    import akshare as ak
    import pandas as pd

    # AKShare caches these calls in process, so explicitly refresh each new day.
    ak.stock_info_sh_name_code.cache_clear()
    ak.stock_info_bj_name_code.cache_clear()
    frames = {
        "sh": ak.stock_info_sh_name_code(symbol="主板A股"),
        "star": ak.stock_info_sh_name_code(symbol="科创板"),
        "bj": ak.stock_info_bj_name_code(),
    }
    report = httpx.get(
        "https://www.szse.cn/api/report/ShowReport",
        params={"SHOWTYPE": "xlsx", "CATALOGID": "1110", "TABKEY": "tab1"},
        timeout=45,
    )
    report.raise_for_status()
    frames["sz"] = pd.read_excel(BytesIO(report.content), dtype=str)
    return {k: v.fillna("").to_dict("records") for k, v in frames.items()}


def update(frames):
    now = ledger.now()
    day = str(now.date())
    codes = []
    bj_groups = {}
    counts = {}
    for board, prefixes in (
        ("sh", ("60",)),
        ("star", ("68",)),
        ("sz", ("00", "30")),
        ("bj", ("92", "8", "4")),
    ):
        before = len(codes)
        for row in frames[board]:
            sz = board == "sz"
            code = str(row["A股代码" if sz else "证券代码"]).strip().zfill(6)
            listed = str(row["A股上市日期" if sz else "上市日期"])[:10]
            if (
                not (len(code) == 6 and code.isdigit() and code.startswith(prefixes))
                or listed > day
                or code == "000000"
            ):
                continue
            codes.append(code)
            if board == "bj" and row.get("所属行业"):
                bj_groups[code] = row["所属行业"]
        counts[board] = len(codes) - before
    if len(set(codes)) != len(codes) or not all(counts.values()):
        raise ValueError("观察名单重复或交易所缺失")
    if not set(live_feed.load_pool().get("names", {})).issubset(codes):
        raise ValueError("观察名单未覆盖沪深300")
    data = {
        "day": day,
        "seen": now.isoformat(),
        "codes": sorted(codes),
        "counts": counts,
        "bj_groups": bj_groups,
    }
    path = ledger.DATA / "universe.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(ledger.encode(data), encoding="utf8")
    tmp.replace(path)
    return data


def load():
    path = ledger.DATA / "universe.json"
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
