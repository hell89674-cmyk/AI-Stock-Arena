"""Read-only market observations. No account values or trading commands."""

import json
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median

from . import candles, industries, ledger, live_feed
from .engine import limits

LABELS = [
    "≤-7%",
    "-7~-5%",
    "-5~-3%",
    "-3~-1%",
    "-1~0%",
    "平盘",
    "0~1%",
    "1~3%",
    "3~5%",
    "5~7%",
    "≥7%",
]
VERSION = 2


def phase(score, change):
    if score <= 20:
        return "冰点"
    if score >= 80:
        return "高潮"
    if change is None:
        return None
    if change <= -8:
        return "退潮"
    if change >= 8 and score < 55:
        return "修复"
    if score >= 60 and change >= 0 or score >= 55 and change >= 8:
        return "发酵"
    return "分歧"


def score(b, before=None, *, closing=False):
    """Experimental descriptive indicators. No trading thresholds."""
    n = b["valid"]
    b.update(
        score=None,
        phase=None,
        score_delta=None,
        risk=None,
        seal_pct=None,
        strong=sum(b["bins"][8:]),
        weak=sum(b["bins"][:3]),
    )
    touched = b["limit_up"] + b["broken"]
    if touched and not closing:
        b["seal_pct"] = round(100 * b["limit_up"] / touched, 2)
    if not n or n * 10 < b["total"] * 9:
        return

    def clamp(value):
        return min(100, max(0, value))

    width = 100 * (b["up"] + 0.5 * b["flat"]) / n
    midpoint = clamp(50 + 25 * b["median_pct"])
    risk = clamp(50 + 250 * (b["strong"] - b["weak"]) / n)
    value = round(0.45 * width + 0.35 * midpoint + 0.20 * risk, 1)
    delta = round(value - before, 1) if before is not None else None
    b.update(
        score=value, phase=phase(value, delta), score_delta=delta, risk=round(risk, 1)
    )


def bucket(q):
    delta = q["close"] - q["prev"]
    if not delta:
        return 5
    band = 1 + sum(abs(delta) * 100 >= q["prev"] * n for n in (1, 3, 5, 7))
    return 5 + (band if delta > 0 else -band)


def pct(q):
    return 100 * (q["close"] - q["prev"]) / q["prev"]


def observe(s, members, industry, previous=None, yesterday=None):
    """Freeze membership, classifications and the first observed limit-up per session."""
    stamp = s["stamp"]
    codes = sorted(members)
    quotes = {c: s["quotes"][c] for c in codes if c in s["quotes"]}
    active = {c: q for c, q in quotes.items() if not q["halted"]}
    if industry and (industry["seen"] > stamp or industry["effective"] > stamp[:10]):
        industry = {}
    groups = {
        c: industry["groups"][c] for c in codes if c in industry.get("groups", {})
    }
    prev = previous or {}
    if prev.get("codes") != codes or prev.get("stamp", "")[:10] != stamp[:10]:
        prev = {}
    base = yesterday or {}
    if base.get("codes") != codes or not (
        base.get("closing") or base.get("stamp", "")[11:16] == "15:00"
    ):
        base = {}
    yesterday_limits = prev.get(
        "yesterday_limits",
        {
            c: x["days"]
            for c, x in base.get("events", {}).items()
            if x["state"] in ("涨停", "回封")
        },
    )
    leaders = prev.get("leaders", base.get("top", []))
    events = {c: {**v, "state": "未知"} for c, v in prev.get("events", {}).items()}
    counts = [0] * len(LABELS)
    changes = {}
    for c, q in active.items():
        counts[bucket(q)] += 1
        changes[c] = pct(q)
        if q["st"]:
            continue
        upper = q["upper"] if "upper" in q else limits(c, q["prev"])[1]
        if upper is None:
            continue
        hit = q["close"] == upper
        if hit or c in events:
            entry = events.setdefault(c, {"first": stamp[11:16], "opened": False})
            if not hit:
                entry["opened"] = True
            entry["state"] = ("回封" if entry["opened"] else "涨停") if hit else "开板"
            entry["days"] = (yesterday_limits.get(c, 0) + 1) if hit else 0
    n = len(active)
    up = sum(counts[6:])
    leader_moves = [changes[c] for c in leaders if c in active]
    breadth = {
        "valid": n,
        "total": len(codes),
        "missing": len(codes) - len(quotes),
        "halted": len(quotes) - n,
        "up": up,
        "flat": counts[5],
        "down": sum(counts[:5]),
        "up_pct": round(100 * up / n, 2) if n else None,
        "median_pct": round(median(changes.values()), 3) if n else None,
        "bins": counts,
        "limit_up": sum(x["state"] in ("涨停", "回封") for x in events.values()),
        "broken": sum(x["state"] == "开板" for x in events.values()),
        "resealed": sum(x["state"] == "回封" for x in events.values()),
        "leader_pct": round(sum(leader_moves) / len(leader_moves), 2)
        if leader_moves
        else None,
        "leader_count": len(leader_moves),
        "amount_yuan": sum(q["amount_yuan"] for q in active.values())
        if n and all("amount_yuan" in q for q in active.values())
        else None,
    }
    score(breadth, closing=s.get("closing", False))
    result = {
        "closing": s.get("closing", False),
        "version": VERSION,
        "stamp": stamp,
        "codes": codes,
        "breadth": breadth,
        "events": events,
        "groups": groups,
        "industry": {k: v for k, v in industry.items() if k != "groups"},
        "yesterday_limits": yesterday_limits,
        "leaders": leaders,
        "top": sorted(changes, key=changes.get, reverse=True)[:10]
        if stamp[11:16] == "15:00" or s.get("closing")
        else [],
    }
    if prev:
        before = prev["breadth"]["up_pct"]
        if (
            before is not None
            and n
            and (
                datetime.fromisoformat(stamp[:16])
                - datetime.fromisoformat(prev["stamp"][:16])
            )
            == timedelta(minutes=1)
        ):
            breadth["up_delta_pp"] = round(breadth["up_pct"] - before, 2)
    return result


def stocks(s):
    m = s["pulse"]
    out = []
    for c in m["codes"]:
        q = s["quotes"].get(c)
        if not q or q["halted"]:
            continue
        out.append(
            {
                "code": c,
                "name": q["name"],
                "price": q["close"],
                "time": q["time"],
                "change": round(pct(q), 3),
                "bin": bucket(q),
                "group": m["groups"].get(c),
                "volume": q["volume"],
                "amount": q.get("amount_yuan"),
                "amplitude": q.get("amplitude"),
                "ratio": q.get("volume_ratio"),
                "book": q.get("book"),
                "limit": m["events"].get(c),
            }
        )
    return sorted(out, key=lambda x: -x["change"])


def sectors(rows, pulse):
    groups = defaultdict(list)
    for x in rows:
        if x["group"]:
            groups[x["group"]].append(x)
    out = []
    total = pulse["breadth"]["amount_yuan"]
    for name, items in groups.items():
        n = len(items)
        out.append(
            {
                "name": name,
                "rank_change": pulse.get("rank_change", {}).get(name),
                "count": n,
                "up": sum(x["change"] > 0 for x in items),
                "change": round(sum(x["change"] for x in items) / n, 2),
                "amount_pct": round(100 * sum(x["amount"] for x in items) / total, 2)
                if total
                else None,
                "leader": items[0]["name"],
                "laggard": items[-1]["name"],
                "limit_up": sum(
                    bool(x["limit"]) and x["limit"]["state"] in ("涨停", "回封")
                    for x in items
                ),
                "broken": sum(
                    bool(x["limit"]) and x["limit"]["state"] == "开板" for x in items
                ),
            }
        )
    return sorted(out, key=lambda x: -x["change"])


def compare(db, s, prior_day):
    m = s["pulse"]
    b = m["breadth"]
    m["ranks"] = {g["name"]: i for i, g in enumerate(sectors(stocks(s), m), 1)}
    now = datetime.fromisoformat(m["stamp"])

    def previous(slot):
        row = db.execute(
            "SELECT json_extract(snapshot,'$.pulse') FROM ticks WHERE slot=?", (slot,)
        ).fetchone()
        old = json.loads(row[0]) if row and row[0] else {}
        if old.get("codes") == m["codes"] and old.get("version") == m["version"]:
            return old

    quarter = now - timedelta(minutes=15)
    old = previous(quarter.isoformat(timespec="minutes"))
    yesterday = (
        previous(prior_day + m["stamp"][10:16] + "+08:00")
        if prior_day and b["amount_yuan"]
        else None
    )
    changes(m, old, yesterday)


def changes(m, old, yesterday):
    b = m["breadth"]
    if old:
        score(b, old["breadth"].get("score"))
        before = old["breadth"]["up_pct"]
        if before is not None and b["up_pct"] is not None:
            b["delta15_pp"] = round(b["up_pct"] - before, 2)
        if old["groups"] == m["groups"]:
            m["rank_change"] = {
                k: old["ranks"][k] - v
                for k, v in m["ranks"].items()
                if k in old.get("ranks", {})
            }
    if yesterday and b["amount_yuan"]:
        y = yesterday["breadth"]
        if y.get("amount_yuan") and b["missing"] == y["missing"] == 0:
            b["amount_delta_pct"] = round(
                100 * (b["amount_yuan"] / y["amount_yuan"] - 1), 2
            )


def summary(m):
    b = m["breadth"]
    return {
        "范围": m.get("scope", "沪深300样本"),
        "实验分": b.get("score"),
        "阶段": b.get("phase"),
        "风险偏好": b.get("risk"),
        "封板率%": b.get("seal_pct"),
        "样本": b["total"],
        "有效": b["valid"],
        "缺失": b["missing"],
        "无成交": b["halted"],
        "涨平跌": [b["up"], b["flat"], b["down"]],
        "上涨占比%": b["up_pct"],
        "较上分钟百分点": b.get("up_delta_pp"),
        "较15分钟前百分点": b.get("delta15_pp"),
        "涨跌中位%": b["median_pct"],
        "涨停": b["limit_up"],
        "开板": b["broken"],
    }


def point(m):
    return {
        "time": m["stamp"][11:16],
        "score": m["breadth"].get("score"),
        "phase": m["breadth"].get("phase"),
        **{
            k: m["breadth"][k]
            for k in (
                "up_pct",
                "median_pct",
                "valid",
                "total",
                "up",
                "down",
                "limit_up",
                "broken",
            )
        },
    }


def session_data(db, end, industry=None):
    """Replay old ticks in order. Discard the previous segment on membership change."""
    history = []
    prev = None
    latest = None
    for row in db.execute(
        "SELECT snapshot FROM ticks WHERE slot BETWEEN ? AND ? ORDER BY slot",
        (end[:10], end[:16] + "+08:00"),
    ):
        snap = live_feed.normalize_snapshot(json.loads(row[0]))
        if snap["stamp"] > end:
            continue
        pulse = snap.get("pulse")
        if pulse is None:
            pulse = observe(snap, snap["quotes"], {}, prev)
            snap["pulse"] = pulse
            pulse["legacy"] = True
        if prev and (
            prev["codes"] != pulse["codes"] or prev["version"] != pulse["version"]
        ):
            history = []
        if pulse.get("legacy") or "score" not in pulse["breadth"]:
            target = (
                datetime.fromisoformat(pulse["stamp"]) - timedelta(minutes=15)
            ).strftime("%H:%M")
            prior = next((p for p in reversed(history) if p["time"] == target), None)
            score(pulse["breadth"], prior["score"] if prior else None)
        history.append(point(pulse))
        prev = pulse
        latest = snap
    if latest and prev.get("legacy") and prev["breadth"]["up_pct"] is not None:
        target = (datetime.fromisoformat(end) - timedelta(minutes=15)).strftime("%H:%M")
        before = next((p["up_pct"] for p in history if p["time"] == target), None)
        if before is not None:
            prev["breadth"]["delta15_pp"] = round(prev["breadth"]["up_pct"] - before, 2)
    # Legacy UI-only overlay. Never attach later metadata to a model request.
    if latest and prev.get("legacy") and industry and industry["effective"] <= end[:10]:
        prev["groups"] = {
            c: industry["groups"][c] for c in prev["codes"] if c in industry["groups"]
        }
        prev["industry"] = {k: v for k, v in industry.items() if k != "groups"} | {
            "overlay": True
        }
    return latest, history


def dashboard():
    with ledger.database("live") as db:
        last = db.execute(
            "SELECT json_extract(snapshot,'$.stamp') FROM ticks ORDER BY slot DESC LIMIT 1"
        ).fetchone()
        if not last:
            return None
        s, history = session_data(db, last[0], industries.load())
    return render(s, history)


def render(s, history):
    m = s["pulse"]
    rows = stocks(s)
    return {
        "asof": s["stamp"],
        "scope": m.get("scope", "沪深300"),
        "version": m["version"],
        "closing": s.get("closing", False),
        "roster": s.get("roster"),
        "quotes_from": min((q["time"] for q in s["quotes"].values()), default=None),
        "quotes_to": max((q["time"] for q in s["quotes"].values()), default=None),
        "source": s["source"],
        "legacy": m.get("legacy", False),
        "labels": LABELS,
        "breadth": m["breadth"],
        "industry": m["industry"],
        "sectors": sectors(rows, m),
        "rows": rows,
        "history": history,
        "indices": candles.INDICES,
        "missing": [c for c in m["codes"] if c not in s["quotes"]],
        "halted": [c for c in m["codes"] if s["quotes"].get(c, {}).get("halted")],
    }
