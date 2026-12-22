"""Five-second paper execution. Only immutable local model answers can enqueue."""

import json
from datetime import datetime

from . import ai, execution, ledger, live_feed, portfolio, receipts, signals
from .engine import snapshot_prices

INTERVAL = 5
MAX_AGE = 10
MODEL = "DeepSeek"


def continuous(at):
    return signals.session(at.isoformat()) is not None


def initial():
    return {
        "sequence": 0,
        "wakes": {},
        "pending": {},
        "rules": {},
        "last_fill": "",
        "seen": None,
        "missing": [],
        "notices": [],
    }


def overlay(db, s, cutoff="9999"):
    """Fold in committed execution state, preserving the minute market timestamp."""
    day = s["stamp"][:10]
    row = db.execute(
        "SELECT seen,state FROM fast_ticks WHERE seen>=? AND seen<? AND seen<=? ORDER BY seen DESC LIMIT 1",
        (day + "T", day + "U", cutoff),
    ).fetchone()
    if row and row[0] > s["stamp"]:
        latest = json.loads(row[1])
        s["fast"] = latest["control"]
        s["accounts"] = latest["accounts"]
        s["books"] = latest["books"]
        s["risk"] = latest["risk"]
        s["quotes"].update(latest["quotes"])
    return s


def commands(db, control, stamp):
    # Answers can finish out of request order. Only this append-only stream advances the cursor.
    seq = control.get("sequence", 0)
    if not seq and control.get("cursor"):
        seq = db.execute(
            "SELECT rowid FROM ai_answers WHERE ref=?", (control["cursor"],)
        ).fetchone()[0]
    return db.execute(
        """SELECT a.rowid AS seq,c.ref,c.account,c.model,a.received,a.plan FROM ai_answers a JOIN ai_calls c USING(ref)
      WHERE a.rowid>? AND c.day=? AND c.account=? AND c.ref LIKE ? AND a.received<=?
      AND json_extract(a.plan,'$.fast')=1 ORDER BY a.rowid""",
        (seq, stamp[:10], MODEL, stamp[:10] + "T%", stamp),
    )


def targets(plan):
    return {
        x["symbol"]
        for k in ("orders", "exits", "wake_conditions")
        for x in plan.get(k, [])
    } | set(plan.get("clear_wakes", ()))


def watch(db, s, stamp):
    ctrl = s["fast"]
    codes = (
        set(s["accounts"][MODEL]["positions"])
        | set(ctrl["pending"])
        | set(ctrl["rules"])
        | set(ctrl.get("wakes", {}))
    )
    for row in commands(db, ctrl, stamp):
        plan = json.loads(row["plan"])
        codes.update(targets(plan))
        codes.update(plan.get("event", {}).get("symbols", []))
    return sorted(codes)


def notice(ctrl, text):
    ctrl["notices"] = (ctrl["notices"] + [ctrl["seen"][11:19] + " " + text])[-6:]


def consume(db, s, rows, events, stamp, valid, healthy, busy):
    ctrl = s["fast"]
    log = receipts.Journal(db, s, stamp)
    pending, rules = ctrl["pending"], ctrl["rules"]
    wakes = ctrl.setdefault("wakes", {})
    priority = ctrl.setdefault("event_decisions", {})
    batch = [(r, json.loads(r["plan"])) for r in rows]
    # Apply the event lane first when both answers reach the same five-second cycle.
    for row, plan in sorted(batch, key=lambda x: "event" not in x[1]):
        ctrl["sequence"] = max(ctrl.get("sequence", 0), row["seq"])
        event = plan.get("event")
        stale = ctrl["last_fill"] > plan["asof"]
        expired = ai.expiry(row["received"]) <= stamp
        invalid = event and (not healthy or not signals.applies(event, s, valid, stamp))
        conflicts = {
            c
            for c in targets(plan)
            if not event and (c in busy or priority.get(c, "") > plan["asof"])
        }
        revisions = plan.get("plan_updates", [])
        ref = row["ref"]
        blocked = (
            "决策后持仓已变化"
            if stale
            else "快照委托已过期"
            if expired
            else "事件条件已解除或缺少新行情"
            if invalid
            else ""
        )
        if not any(receipts.actions(plan)):
            log.record([ref, "hold", 1, ""], "观望")
        if (
            event
            and not (stale or expired or invalid)
            and (not revisions or targets(plan))
        ):
            for c in event["symbols"]:
                priority[c] = row["received"]
                if (
                    c in pending
                    and pending[c].get("origin") == "model"
                    and "event" not in pending[c]
                ):
                    old = pending.pop(c)
                    events.append(
                        old | {"error": "事件决策优先", "cancelled": old["quantity"]}
                    )
        if invalid:
            notice(ctrl, event["kind"] + "条件已解除或行情不完整，跳过指令")
        for i, update in enumerate(revisions, 1):
            c = update["symbol"]
            ticket = [ref, "plan_updates", i, c]
            if (
                stale
                or expired
                or invalid
                or not healthy
                or c in pending
                or c not in s["accounts"][MODEL]["positions"]
                or c not in valid
                or valid[c]["halted"]
                or valid[c]["st"]
                or c in s.get("paused", ())
                or (not event and (c in busy or priority.get(c, "") > plan["asof"]))
                or db.execute(
                    "SELECT 1 FROM plan_changes WHERE symbol=? AND seen>?",
                    (c, plan["asof"]),
                ).fetchone()
            ):
                notice(ctrl, c + " 计划调整未生效，状态已变化或缺少有效行情")
                log.record(
                    ticket,
                    "已过期" if expired else "已跳过",
                    blocked
                    or (
                        "事件决策优先"
                        if c in conflicts
                        else "已有委托、计划已变化或行情无效"
                    ),
                )
                continue
            db.execute(
                "INSERT INTO plan_changes VALUES(?,?,?,?,?)",
                (row["ref"] + "/" + c, row["ref"], stamp, c, ledger.encode(update)),
            )
            notice(ctrl, c + " 已更新持仓计划，仅供复核")
            log.record(ticket, "已生效", "仅供复核")
        for i, o in enumerate(ai.orders(row), 1):
            c = o["symbol"]
            o["ticket"] = [ref, "orders", i, c]
            error = blocked or (
                "事件决策优先"
                if c in conflicts
                else "同股已有委托"
                if c in pending
                else ""
            )
            if error:
                events.append(o | {"error": error, "cancelled": o["quantity"]})
            else:
                pending[c] = o
                log.record(o["ticket"], "待撮合")
        for i, rule in enumerate(plan.get("exits", []), 1):
            c = rule["symbol"]
            ticket = [ref, "exits", i, c]
            q = valid.get(c)
            if stale or expired or invalid or c in conflicts or c in pending:
                notice(ctrl, c + " 条件未生效，指令过期、冲突或账户已变化")
                log.record(
                    ticket,
                    "已过期" if expired else "已跳过",
                    blocked or ("事件决策优先" if c in conflicts else "同股已有委托"),
                )
            elif rule["quantity"]:
                if (
                    not healthy
                    or not q
                    or q["st"]
                    or q["halted"]
                    or c in s.get("paused", ())
                    or (rule.get("stop") and q["close"] <= rule["stop"])
                    or (rule.get("take") and q["close"] >= rule["take"])
                ):
                    notice(ctrl, c + " 最新价不满足设定条件，保留原授权")
                    log.record(ticket, "已跳过", "最新行情无效或触及阈值，原授权不变")
                    continue
                old = rules.get(c)
                rules[c] = rule | {
                    "authorized": row["received"],
                    "ref": ref,
                    "ticket": ticket,
                }
                log.end(old, "已替换", "授权已更新")
                log.record(ticket, "已生效")
                notice(ctrl, c + " 已设置自动卖出")
            else:
                old = rules.pop(c, None)
                log.end(old, "已撤销", "主动撤销")
                log.record(
                    ticket, "已撤销" if old else "已跳过", "" if old else "原授权已失效"
                )
                notice(ctrl, c + " 已撤销自动卖出")

        def replace_wakes(code, items):
            old = wakes.pop(code, [])
            if items:
                wakes[code] = items
            for w in old:
                log.end(w, "已替换" if items else "已撤销", "按股更新提醒")

        for i, c in enumerate(plan.get("clear_wakes", []), 1):
            ticket = [ref, "clear_wakes", i, c]
            if blocked or c in conflicts:
                log.record(
                    ticket, "已过期" if expired else "已跳过", blocked or "事件决策优先"
                )
            else:
                replace_wakes(c, [])
                log.record(ticket, "已撤销")
        changes = plan.get("wake_conditions", [])
        for c in sorted({r["symbol"] for r in changes}):
            items = [
                r
                | {
                    "authorized": row["received"],
                    "ticket": [ref, "wake_conditions", i, c],
                }
                for i, r in enumerate(changes, 1)
                if r["symbol"] == c
            ]
            reason = blocked or ("事件决策优先" if c in conflicts else "")
            if (
                not reason
                and len(items) + sum(len(v) for code, v in wakes.items() if code != c)
                > 8
            ):
                reason = "当日提醒已满"
                notice(ctrl, c + " 当日提醒已满")
            if not reason:
                replace_wakes(c, items)
            for item in items:
                log.record(
                    item["ticket"],
                    "已过期" if expired else "已跳过" if reason else "已生效",
                    reason,
                )


def trigger(ctrl, quotes, stamp, events, log):
    for c, r in list(ctrl["rules"].items()):
        q = quotes.get(c)
        if (
            ctrl["pending"].get(c, {}).get("origin") == "condition"
            or not q
            or q["time"] <= r["authorized"]
            or q["halted"]
            or q["st"]
        ):
            continue
        if r.get("stop") and q["close"] <= r["stop"]:
            intent = "止损"
        elif r.get("take") and q["close"] >= r["take"]:
            intent = "止盈"
        else:
            continue
        if old := ctrl["pending"].pop(c, None):
            events.append(
                old | {"error": "已触发的保护单优先", "cancelled": old["quantity"]}
            )
        ctrl["pending"][c] = {
            "symbol": c,
            "model": MODEL,
            "side": "SELL",
            "intent": intent,
            "origin": "condition",
            "quantity": r["quantity"],
            "reason": r["reason"],
            "authorized": r["authorized"],
            "trigger_price": q["close"],
            "decided": stamp,
            "received": stamp,
            "eligible": stamp,
            "expires": ai.expiry(stamp),
            "day": None,
            "base_time": q["time"],
            "base_volume": q["volume"],
        }
        del ctrl["rules"][c]
        if ticket := log.authorization(r, c):
            child = [ticket[0], "condition", ticket[2], c]
            ctrl["pending"][c].update(ticket=child, parent=ticket)
            log.record(ticket, "已触发", intent)
            log.record(child, "待撮合", intent, parent=ticket)
        notice(ctrl, c + " " + intent + "已触发，等待新报价")


def match_pending(s, quotes, stamp, healthy, events, busy, log):
    ctrl = s["fast"]
    account = s["accounts"][MODEL]
    available = s["books"][MODEL]["available"]
    prices = snapshot_prices(quotes)
    for c, order in list(ctrl["pending"].items()):
        q = quotes.get(c)
        if stamp >= order["expires"]:
            result = {"error": "快照委托已过期", "cancelled": order["quantity"]}
        elif (
            order.get("origin") == "model"
            and "event" not in order
            and c in busy
            or not healthy
            or not q
            or q["time"] <= order["decided"]
        ):
            continue
        elif "event" in order and not signals.applies(
            order["event"], s, quotes, stamp, submitted=True
        ):
            result = {"error": "事件条件已解除", "cancelled": order["quantity"]}
        elif c in s.get("paused", []) or q["volume"] < s["quotes"].get(c, q)["volume"]:
            result = {"error": "累计成交量异常，暂停本股撮合"}
        elif "base_volume" not in order:
            # Never count volume traded while the model was thinking.
            order.update(base_time=q["time"], base_volume=q["volume"])
            continue
        elif q["time"] <= order["base_time"] or q["volume"] == order["base_volume"]:
            continue
        else:
            result = execution.match(
                account, available, prices, order, q["volume"] - order["base_volume"]
            )
            if "price" in result:
                ctrl["last_fill"] = stamp
                if old := ctrl["rules"].pop(c, None):
                    log.end(old, "已撤销", "成交后原条件失效")
                    notice(ctrl, c + " 成交后原条件失效")
        events.append(
            order
            | result
            | {"requested": order["quantity"], "quote_time": q["time"] if q else None}
        )
        del ctrl["pending"][c]


def advance(db, s, quotes, at, *, fetched_at=None, active=None):
    """Called inside one write transaction after fetching outside the lock."""
    stamp = at.isoformat()
    ctrl = s["fast"]
    if s["stamp"][:10] != stamp[:10] or stamp <= max(s["stamp"], ctrl["seen"] or ""):
        return False
    ctrl["seen"] = stamp
    log = receipts.Journal(db, s, stamp)
    events = []
    rows = list(commands(db, ctrl, fetched_at or stamp))
    account = s["accounts"][MODEL]
    held = set(account["positions"])
    needed = held | set(ctrl["pending"])
    valid = {}
    for c, q in quotes.items():
        t = datetime.fromisoformat(q["time"])
        if (
            continuous(t)
            and 0 <= (at - t).total_seconds() <= MAX_AGE
            and q["time"] >= s["quotes"].get(c, q)["time"]
        ):
            valid[c] = q
    ctrl["missing"] = sorted(needed - valid.keys())
    healthy = (
        continuous(at) and held <= valid.keys() and s["source"] == live_feed.SOURCE
    )
    if healthy:
        if valid and not ctrl["missing"]:
            ctrl["valid"] = stamp
            ctrl["count"] = ctrl.get("count", 0) + 1
        trigger(
            ctrl,
            {
                c: q
                for c, q in valid.items()
                if c not in s.get("paused", ())
                and q["volume"] >= s["quotes"].get(c, q)["volume"]
            },
            stamp,
            events,
            log,
        )
    busy = (
        active["symbols"] if active and signals.applies(active, s, valid, stamp) else ()
    )
    consume(db, s, rows, events, stamp, valid, healthy, busy)
    if stamp[11:16] >= "14:57":
        if ctrl["rules"]:
            notice(ctrl, "当日未触发条件已到期")
        old = list(ctrl["rules"].values()) + [
            w for items in ctrl["wakes"].values() for w in items
        ]
        ctrl["rules"].clear()
        ctrl["wakes"].clear()
        for item in old:
            log.end(item, "已过期", "当日监控结束")
    match_pending(s, valid, stamp, healthy, events, busy, log)
    if healthy:
        account["equity"] = (
            account["cash"]
            + account.get("receivable", 0)
            + sum(p["qty"] * valid[c]["close"] for c, p in account["positions"].items())
        )
        s["risk"][MODEL] = portfolio.risk(
            account,
            valid,
            s.get("pulse", {}).get("groups", {}),
            s["risk"][MODEL],
            stamp[11:19],
        )
    for e in events:
        qty = e.get("requested", e["quantity"])
        # For partial fills execution.match returns actual quantity.
        filled = e["quantity"] if e.get("price") else 0
        e.update(
            day=stamp[:10],
            filled_at=stamp[11:19],
            requested=qty,
            filled_qty=filled,
            cancelled=qty - filled if filled else e.get("cancelled", 0),
        )
        log.settle(e)
    state = {
        "control": ctrl,
        "accounts": s["accounts"],
        "books": s["books"],
        "risk": s["risk"],
        "quotes": valid if healthy else {c: s["quotes"][c] for c in held},
    }
    db.execute(
        "INSERT INTO fast_ticks VALUES (?,?,?)",
        (stamp, ledger.encode(state), ledger.encode(events)),
    )
    return True
