"""Point-in-time industry snapshots, separate from account data."""

import json

from . import ledger


def load():
    path = ledger.DATA / "industries.json"
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}


def refresh(day):
    import baostock as bs

    if bs.login().error_code != "0":
        raise ValueError("BaoStock 行业源不可用")
    try:
        res = bs.query_stock_industry(date=day)
        groups = {}
        dates = set()
        while res.next():
            row = dict(zip(res.fields, res.get_row_data()))
            effective = row["updateDate"]
            if effective and effective <= day and row["industry"]:
                groups[row["code"].split(".")[-1]] = row["industry"]
                dates.add(effective)
        if res.error_code != "0" or not groups:
            raise ValueError("行业分类缺失")
    finally:
        bs.logout()
    data = {
        "source": "BaoStock",
        "day": day,
        "effective": max(dates),
        "seen": ledger.now().isoformat(),
        "groups": groups,
    }
    target = ledger.DATA / "industries.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(ledger.encode(data), encoding="utf8")
    tmp.replace(target)
    return data


if __name__ == "__main__":
    from . import live_feed

    pool = live_feed.load_pool()
    result = refresh(pool["asof"])
    print(
        result["effective"],
        len(result["groups"]),
        len(set(pool["names"]) & result["groups"].keys()),
    )
