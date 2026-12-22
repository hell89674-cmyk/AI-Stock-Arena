"""Keep short point-in-time evidence. Share space across results, not by call order."""

from . import kline

ROUND_BYTES = 24576


def size(data):
    return len(kline.encode(data).encode())


def summary(data):
    if "series" in data and "columns" in data:
        # Preserve every available indicator. Daily/weekly rows have no intraday fields.
        if set(data["series"]) <= {"day", "week"}:
            series = {
                period: part | {"rows": [r[:-5] for r in part["rows"]]}
                for period, part in data["series"].items()
            }
            return data | {
                "columns": data["columns"][:-5],
                "series": series,
                "units": "北京时间升序，价格/均线/ATR/MACD单位分，量为股，null未知。next_offset续查。",
            }
        return data | {
            "units": "北京时间升序，价格/均线/ATR/MACD为分，量为股。pct为%，5m/15m为交易分钟。末五列仅分钟线，volume5m_ratio为近5分钟量/此前5分钟量。null未知。next_offset单周期续查。"
        }
    name = data.get("name")
    result = data.get("result")
    if not result:
        return data
    if name in ("get_announcements", "get_news", "get_trade_history"):
        count = 5 if name == "get_trade_history" else 3
        if name == "get_announcements":
            result = sorted(
                result,
                key=lambda x: (
                    x.get("category") not in ("风险", "处罚", "减持", "业绩预告")
                ),
            )
        if len(result) > count:
            return data | {"result": result[:count], "omitted": len(result) - count}
        return data | {"result": result}
    if name == "get_index_kline":
        bars = result["bars"]
        # Index bars share one header and keep the original units.
        cols = list(bars[0])
        rows = [
            [round(b[c], 3) if isinstance(b[c], float) else b[c] for c in cols]
            for b in bars
        ]
        return data | {"result": result | {"bars": rows, "columns": cols}}
    if name == "get_stock_orderbook":
        # Largest displayed bid/ask are observations, never trade instructions.
        levels = {}
        for side in ("bids", "asks"):
            valid = [x for x in result[side] if x[0] and x[1]]
            levels[side] = max(valid, key=lambda pair: pair[1], default=None)
        return data | {"result": result | {"五档最大挂单": levels}}
    return data


def shrink(data, limit):
    if size(data) <= limit:
        return data
    if "series" in data:

        def page(n):
            series = {}
            for period, part in data["series"].items():
                rows = part["rows"][-n:]
                dropped = len(part["rows"]) - len(rows)
                offset = part["next_offset"]
                if dropped:
                    offset = data["request"]["offset"] + len(rows)
                series[period] = part | {"rows": rows, "next_offset": offset}
            return data | {
                "series": series,
                "page_limit": n,
                "compact": "保留各周期最近记录，可用next_offset续查",
            }

        low, high = 1, max(len(p["rows"]) for p in data["series"].values())
        best = None
        while low <= high:
            n = (low + high) // 2
            sample = page(n)
            if size(sample) <= limit:
                best = sample
                low = n + 1
            else:
                high = n - 1
        if best:
            return best
    result = data.get("result")
    if isinstance(result, dict):
        for field in ("groups", "bars", "rows", "top40"):
            items = result.get(field)
            if not isinstance(items, list):
                continue
            for n in range(len(items) - 1, 0, -1):
                if field == "groups" and n > 1:
                    selected = items[: (n + 1) // 2] + items[-(n // 2) :]
                elif field == "bars":
                    selected = items[-n:]
                else:
                    selected = items[:n]
                candidate = data | {
                    "result": result | {field: selected},
                    "omitted": len(items) - n,
                }
                if size(candidate) <= limit:
                    return candidate
    if isinstance(result, list):
        for n in range(len(result) - 1, 0, -1):
            selected = (
                result[-n:]
                if data.get("name") == "get_sentiment_history"
                else result[:n]
            )
            candidate = data | {
                "result": selected,
                "omitted": len(result) - n + data.get("omitted", 0),
            }
            if size(candidate) <= limit:
                return candidate
    return {"error": "当前工具结果超出本轮可用空间，请缩小查询范围"}


def pack(results):
    # Unused room from small replies is available to all longer ones.
    compact = {}
    for key, raw in results.items():
        try:
            compact[key] = summary(raw)
        except (KeyError, TypeError, ValueError, IndexError):
            compact[key] = {"error": "工具结果格式异常"}
    remaining = ROUND_BYTES
    for n, key in enumerate(sorted(compact, key=lambda k: size(compact[k]))):
        limit = remaining // (len(compact) - n)
        try:
            compact[key] = shrink(compact[key], limit)
        except (KeyError, TypeError, ValueError, IndexError):
            compact[key] = {"error": "工具结果格式异常"}
        remaining -= size(compact[key])
    return compact
