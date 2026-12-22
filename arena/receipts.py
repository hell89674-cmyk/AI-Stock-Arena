"""Execution evidence lives in the same append-only transaction as the fast tick."""

import json

from . import ledger

LABELS = {
    "orders": "委托",
    "exits": "自动卖出",
    "wake_conditions": "提醒",
    "clear_wakes": "撤销提醒",
    "plan_updates": "计划修订",
    "condition": "条件委托",
    "hold": "观望",
}
MODEL = "DeepSeek"


def actions(plan):
    for kind in ("orders", "exits", "wake_conditions", "clear_wakes", "plan_updates"):
        for n, item in enumerate(plan.get(kind) or [], 1):
            yield kind, n, item if isinstance(item, str) else item["symbol"]


def facts(s, c):
    ctrl = s["fast"]
    rule = ctrl["rules"].get(c)
    account = s["accounts"][MODEL]
    return {
        "held": account["positions"].get(c, {}).get("qty", 0),
        "available": s["books"][MODEL]["available"].get(c, 0),
        "cash": account["cash"],
        "authorization": {k: rule.get(k) for k in ("ref", "quantity", "stop", "take")}
        if rule
        else None,
        "wakes": [[w["type"], w["value"]] for w in ctrl.get("wakes", {}).get(c, [])],
    }


class Journal:
    def __init__(self, db, snapshot, stamp):
        self.db, self.snapshot, self.stamp = db, snapshot, stamp

    def record(self, ticket, status, reason="", **detail):
        if not ticket:  # Older rules predate action identifiers.
            return
        ref, kind, n, c = ticket
        evidence = facts(self.snapshot, c) if c else {}
        self.db.execute(
            "INSERT INTO action_receipts VALUES(NULL,?,?,?,?,?,?,?,?)",
            (
                ref,
                self.stamp,
                kind,
                n,
                c,
                status,
                reason,
                ledger.encode(evidence | detail),
            ),
        )

    def authorization(self, rule, code):
        if rule.get("ticket"):
            return rule["ticket"]
        if rule.get("ref"):
            # A pre-upgrade rule can still trigger today. Link only exact provenance.
            row = self.db.execute(
                "SELECT plan FROM ai_answers WHERE ref=?", (rule["ref"],)
            ).fetchone()
            if row and row[0]:
                for i, proposal in enumerate(json.loads(row[0]).get("exits", []), 1):
                    if proposal["symbol"] == code and all(
                        rule.get(k) == proposal.get(k)
                        for k in ("quantity", "stop", "take")
                    ):
                        return [rule["ref"], "exits", i, code]

    def end(self, old, status, reason):
        if old:
            self.record(self.authorization(old, old.get("symbol")), status, reason)

    def settle(self, e):
        if e.get("filled_qty"):
            status = "部分成交" if e["cancelled"] else "已成交"
        else:
            status = "已过期" if "过期" in e.get("error", "") else "未成交"
        self.record(
            e.get("ticket"),
            status,
            e.get("error", ""),
            filled=e["filled_qty"],
            cancelled=e.get("cancelled", 0),
            price=e.get("price"),
        )


def read(db, cutoff, refs=None):
    query = "SELECT * FROM action_receipts WHERE seen<=?"
    args = [cutoff]
    if refs is not None:
        if not refs:
            return {}
        query += " AND ref IN (" + ",".join("?" for _ in refs) + ")"
        args.extend(refs)
    groups = {}
    for row in db.execute(query + " ORDER BY id", args):
        entry = dict(row)
        entry["facts"] = json.loads(row["facts"])
        entry["label"] = LABELS[row["kind"]]
        groups.setdefault(row["ref"], []).append(entry)
    return groups


def current(plan, entries, tracked):
    """Latest visible status per action. The original plan stays untouched."""
    latest = {(r["kind"], r["ordinal"], r["symbol"]): r for r in entries}
    for k, n, c in actions(plan):
        latest.setdefault(
            (k, n, c),
            {
                "kind": k,
                "label": LABELS[k],
                "ordinal": n,
                "symbol": c,
                "status": "待处理" if tracked else "历史未记录",
                "reason": "",
            },
        )
    if not latest:
        return [
            {
                "kind": "hold",
                "label": "观望",
                "symbol": "",
                "status": "观望",
                "reason": "",
                "ordinal": 1,
            }
        ]
    return list(latest.values())


def brief(plan, entries, tracked):
    result = []
    for r in current(plan, entries, tracked):
        f = r.get("facts", {})
        note = r["reason"]
        if f.get("filled"):
            note += str(f["filled"]) + "股"
        result.append([r["symbol"], r["label"], r["status"], note])
    return result
