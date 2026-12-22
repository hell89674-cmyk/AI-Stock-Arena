"""Point-in-time evaluation of executed decisions. All monetary fields are fen unless noted."""

import json
from collections import defaultdict, deque
from datetime import datetime
from fractions import Fraction
from statistics import mean

from . import candles, costs, ledger

MODEL = "DeepSeek"
WINDOWS = ("30m", "1d", "3d", "5d", "20d")


def sessions(db, at):
    # Settled days are sequential. Intraday slots reveal today's session before settlement.
    days = {
        r[0]
        for r in db.execute(
            "select distinct substr(slot,1,10) from ticks where slot<?",
            (at[:16] + "+08:00",),
        )
    }
    rows = []
    for row in db.execute(
        """select d.*,r.created from days d left join reviews r using(day)
                           where d.day<=? order by d.day""",
        (at[:10],),
    ):
        market = json.loads(row["market"])
        seen = market.get("settled_at") or row["created"]
        if not rows and not seen:
            # Legacy opening balance is used only with a visible subsequent settlement.
            seen = row["day"] + "T23:59:59+08:00"
        if not seen or seen > at:
            break
        rows.append(
            (row["day"], json.loads(row["accounts"])[MODEL]["equity"], market["level"])
        )
        days.add(row["day"])
    return sorted(days), rows


def horizon(t, days, window):
    day = t[:10]
    if day not in days:
        return None
    i = days.index(day)
    if window == "30m":
        minute = int(t[11:13]) * 60 + int(t[14:16])
        offset = minute - (570 if minute < 720 else 660) + 30
        if offset > 240:
            i += 1
            offset -= 240
        end = candles.clock(offset) if offset <= 237 else "15:00"
    else:
        i += int(window[:-1])
        end = "15:00"
    return days[i] + " " + end if i < len(days) else None


def measure(db, e, days, at, window):
    end = horizon(e["seen"], days, window)
    result = {"end": end}
    if not end or end > at[:16].replace("T", " "):
        return result | {"state": "待观察"}
    row = db.execute(
        """select close,seen from bars where code=? and scale=? and end=? and seen<=? and volume>0""",
        (e["symbol"], 1 if window == "30m" else 240, end, at),
    ).fetchone()
    if not row:
        return result | {"state": "缺行情"}
    change = 100 * (row["close"] / e["price"] - 1)
    return result | {
        "state": "已评价",
        "close": row["close"],
        "seen": row["seen"],
        "direction_pct": round(change if e["side"] == "BUY" else -change, 4),
    }


def context(db, decision, c):
    slot = decision[:16] + "+08:00"
    row = db.execute(
        "SELECT snapshot FROM ticks WHERE slot<=? AND slot>=? ORDER BY slot DESC LIMIT 1",
        (slot, decision[:10] + "T"),
    ).fetchone()
    if not row:
        return {}
    snap = json.loads(row[0])
    if snap["stamp"] > decision:
        # A fast trigger may precede this minute's snapshot.
        prev = db.execute(
            "SELECT snapshot FROM ticks WHERE slot<? AND slot>=? ORDER BY slot DESC LIMIT 1",
            (slot, decision[:10] + "T"),
        ).fetchone()
        if not prev:
            return {}
        snap = json.loads(prev[0])
    if (
        not 0
        <= (
            datetime.fromisoformat(decision) - datetime.fromisoformat(snap["stamp"])
        ).total_seconds()
        <= 75
    ):
        return {}
    pulse = snap.get("pulse") or {}
    return {
        "phase": pulse.get("breadth", {}).get("phase"),
        "industry": pulse.get("groups", {}).get(c),
        "snapshot": snap["stamp"],
    }


def cases(db, bars, days, at):
    results = []
    for seen, batch in ledger.event_batches(db, cutoff=at):
        for e in batch:
            if e["model"] != MODEL:
                continue
            c = e["symbol"]
            t = e["decided"]
            row = {
                k: e[k]
                for k in (
                    "symbol",
                    "day",
                    "decided",
                    "intent",
                    "side",
                    "reason",
                    "deviation",
                    "strategy",
                    "price",
                    "pnl",
                    "origin",
                    "authorized",
                    "error",
                    "cancelled",
                    "trigger_price",
                )
                if k in e
            }
            row.update(
                id=t + "/" + c,
                seen=seen,
                qty=e.get("filled_qty", e["quantity"]) if e.get("price") else 0,
                requested=e.get("requested", e["quantity"]),
                fees=sum(e.get(k, 0) for k in ("commission", "stamp", "transfer")),
            )
            row.update(context(db, t, c))
            if row["qty"]:
                row["feedback"] = {w: measure(bars, row, days, at, w) for w in WINDOWS}
            results.append(row)
    return results


def plans(db, at, symbol=None):
    history = []
    for r in db.execute(
        """select ref,received,plan from ai_calls join ai_answers using(ref)
      where account=? and ref like day||'T%' and received<=? and plan is not null
      and (json_array_length(plan,'$.orders')>0 or json_array_length(plan,'$.exits')>0)
      order by received""",
        (MODEL, at),
    ):
        plan = json.loads(r["plan"])
        for kind in ("orders", "exits"):
            for order in plan.get(kind, []):
                if not symbol or order["symbol"] == symbol:
                    history.append(
                        order
                        | {
                            "ref": r["ref"],
                            "time": r["received"],
                            "kind": kind,
                            "summary": plan.get("summary"),
                        }
                    )
    return history


def t_profit(fills):
    # Match only explicit T legs, within one day and one symbol. Allocate fee fractions once.
    queues = defaultdict(deque)
    shares = 0
    net = Fraction()
    for r in fills:
        if r["intent"] not in ("做T买入", "做T卖出"):
            continue
        legs = queues[r["day"], r["symbol"]]
        qty = r["qty"]
        value = (1 if r["side"] == "SELL" else -1) * r["price"] - Fraction(
            r["fees"], qty
        )
        while qty and legs and legs[0][0] != r["side"]:
            leg = legs[0]
            paired = min(qty, leg[1])
            qty -= paired
            leg[1] -= paired
            net += paired * (leg[2] + value)
            shares += paired
            if not leg[1]:
                legs.popleft()
        if qty:
            legs.append([r["side"], qty, value])
    return {
        "paired": shares,
        "net": round(net) if shares else None,
        "unpaired": sum(x[1] for legs in queues.values() for x in legs),
    }


def stats(rows):
    return {
        "n": len(rows),
        "mean_pct": round(mean(rows), 4) if rows else None,
        "win_pct": round(100 * sum(v > 0 for v in rows) / len(rows), 2)
        if rows
        else None,
    }


def performance(db, at, settled, records):
    totals = costs.totals()
    for row in db.execute(
        """select c.requested,a.usage from ai_calls c join ai_answers a using(ref)
        where c.account=? and instr(c.ref,'test_')=0 and a.received<=?""",
        (MODEL, at),
    ):
        u = json.loads(row["usage"])
        if "cost_units" not in u:
            u["cost_units"] = costs.cost_units(
                u, costs.peak(datetime.fromisoformat(row["requested"]), {})
            )
        costs.add(totals, u, "all")
    result = {
        "calls": totals["calls"],
        "unmetered": totals["unmetered"],
        "api_yuan": round(totals["cost_units"] / 1e8, 4),
        "sessions": max(0, len(settled) - 1),
    }
    if len(settled) < 2:
        return result
    first, last = settled[0], settled[-1]
    fills = [e for e in records if e["qty"] and first[0] < e["day"] <= last[0]]
    sales = [e["pnl"] for e in fills if e.get("pnl") is not None]
    peak = first[1]
    worst = 0
    for _, equity, _ in settled:
        peak = max(peak, equity)
        worst = min(worst, 100 * (equity / peak - 1))
    gain = 100 * (last[1] / first[1] - 1)
    benchmark = 100 * (last[2] / first[2] - 1)
    turnover = (
        100
        * sum(r["price"] * r["qty"] for r in fills)
        / mean(r[1] for r in settled[1:])
    )
    groups = defaultdict(list)
    for e in fills:
        groups[e["intent"]].append(e)
    attribution = []
    for intent, group in groups.items():
        realized = [r["pnl"] for r in group if r.get("pnl") is not None]
        windows = {
            w: stats(
                [
                    r["feedback"][w]["direction_pct"]
                    for r in group
                    if "direction_pct" in r["feedback"][w]
                ]
            )
            for w in WINDOWS
        }
        attribution.append(
            {
                "intent": intent,
                "count": len(group),
                "realized": sum(realized) if realized else None,
                "fees": sum(r["fees"] for r in group),
                "windows": windows,
            }
        )
    return result | {
        "start": first[0],
        "end": last[0],
        "gain_pct": round(gain, 4),
        "net": last[1] - first[1],
        "benchmark_pct": round(benchmark, 4),
        "excess_pct": round(gain - benchmark, 4),
        "drawdown_pct": round(worst, 4),
        "turnover_pct": round(turnover, 3),
        "fills": len(fills),
        "fees": sum(r["fees"] for r in fills),
        "realized": sum(sales),
        "sales": len(sales),
        "wins": sum(v > 0 for v in sales),
        "t": t_profit(fills),
        "groups": attribution,
    }


def snapshot(at):
    with ledger.database("live") as db, ledger.database("candles") as bars:
        days, settled = sessions(db, at)
        records = cases(db, bars, days, at)
        return {
            "asof": at,
            "performance": performance(db, at, settled, records),
            "records": records,
            "plans": plans(db, at),
        }
