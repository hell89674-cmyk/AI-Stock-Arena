"""One settled checkpoint, two independent ledgers. Shared market data stays read-only for both strategies."""

import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from . import costs, ledger

MODEL = "DeepSeek"


def checkpoint():
    f = ledger.DATA / "6d" / "start.json"
    return json.loads(f.read_text(encoding="utf8")) if f.is_file() else None


def create():
    """Run once between sessions. A restart can never reset the B account."""
    dest = ledger.DATA / "6d"
    if dest.exists():
        if not checkpoint():
            raise ValueError("已有 6D 目录缺少实验起点，未覆盖")
        return checkpoint()
    with TemporaryDirectory(dir=ledger.DATA) as temp:
        stage = Path(temp) / "6d"
        stage.mkdir()
        for name in ("live", "strategy"):
            src = (ledger.DATA / f"{name}.db").resolve().as_uri()
            db = sqlite3.connect(src + "?mode=ro", uri=True)
            out = sqlite3.connect(stage / f"{name}.db")
            try:
                db.backup(out)
            finally:
                out.close()
                db.close()
        db = sqlite3.connect(stage / "live.db")
        db.row_factory = sqlite3.Row
        try:
            last = ledger.latest(db)
            latest_tick = db.execute("SELECT max(slot) FROM ticks").fetchone()[0]
            if not last or (latest_tick and latest_tick[:10] > last["day"]):
                raise ValueError("需要已结算的共同起点")
            start = {
                "created": ledger.now().isoformat(),
                "day": last["day"],
                "equity": json.loads(last["accounts"])[MODEL]["equity"],
                "level": json.loads(last["market"])["level"],
            }
        finally:
            db.close()
        (stage / "start.json").write_text(ledger.encode(start), encoding="utf8")
        stage.rename(dest)
    return start


def metrics(db, start, snapshot, worker):
    baseline = start["equity"]
    rows = db.execute(
        """SELECT day,json_extract(accounts,'$.DeepSeek') AS account,
                   json_extract(market,'$.level') AS level FROM days WHERE day>=? ORDER BY day""",
        (start["day"],),
    ).fetchall()
    points = []

    def append(day, account, level):
        points.append(
            {
                "day": day,
                "equity": account["equity"],
                "level": level,
                "gain": round(100 * (account["equity"] / baseline - 1), 6),
            }
        )

    for row in rows:
        account = json.loads(row["account"])
        append(row["day"], account, row["level"])
    active = snapshot and snapshot["stamp"][:10] > points[-1]["day"]
    if active:
        account = snapshot["accounts"][MODEL]
        append(snapshot["stamp"][:10], account, None)
    peak = baseline
    draw = 0
    for point in points:
        peak = max(peak, point["equity"])
        draw = min(draw, 100 * (point["equity"] / peak - 1))
    trades = [
        e
        for seen, batch in ledger.event_batches(db)
        if seen > start["created"]
        for e in batch
        if e["model"] == MODEL and e.get("price")
    ]
    sales = [e["pnl"] for e in trades if e.get("pnl") is not None]
    meter = costs.totals()
    counts = {"decisions": 0, "valid": 0, "events": 0, "referenced": 0}
    scheduled = {}
    latest = None
    for r in db.execute(
        """SELECT c.ref,c.requested,a.received,a.status,a.usage,a.plan
           FROM ai_calls c LEFT JOIN ai_answers a USING(ref) WHERE c.account=? AND c.requested>?
           AND instr(c.ref,'test_')=0 ORDER BY c.requested""",
        (MODEL, start["created"]),
    ):
        u = json.loads(r["usage"] or "{}")
        costs.add(meter, u, u.get("phase", "等待回包"))
        if not r["ref"][:1].isdigit():
            continue
        counts["decisions"] += 1
        counts["valid"] += bool(r["plan"])
        counts["referenced"] += bool(u.get("layers", {}).get("used"))
        plan = json.loads(r["plan"] or "{}")
        latest = {
            "stamp": r["requested"],
            "status": r["status"] or "等待回包",
            "summary": plan.get("summary"),
            "layers": u.get("layers"),
            "phase": u.get("phase"),
        }
        if "_event_" in r["ref"]:
            counts["events"] += 1
        else:
            scheduled[r["requested"][:16]] = latest
    return (
        {
            "points": points,
            "equity": account["equity"],
            "cash": account["cash"],
            "gain": points[-1]["gain"],
            "pnl": account["equity"] - baseline,
            "drawdown": round(draw, 6),
            "positions": len(account["positions"]),
            "trades": len(trades),
            "sales": len(sales),
            "win": 100 * sum(v > 0 for v in sales) / len(sales) if sales else None,
            "meter": meter,
            "latest": latest,
            "intraday": bool(active),
            "asof": max(snapshot.get("fast", {}).get("seen") or "", snapshot["stamp"])
            if active
            else points[-1]["day"],
            "error": worker.error
            or worker.fast_error
            or worker.slow_error
            or worker.settlement_error
            or worker.monitor.error,
            **counts,
        },
        scheduled,
    )


def report(worker, read_snapshot):
    start = checkpoint()
    if not start or not worker.trial:
        return {"enabled": False}
    arms = []
    slots = []
    for w in worker.arms():
        with ledger.branch(w.layered), ledger.database("live") as db:
            data, scheduled = metrics(db, start, read_snapshot(db), w)
        arms.append(data)
        slots.append(scheduled)
    common = sorted(slots[0].keys() & slots[1].keys())
    a, b = arms
    aligned = (
        a["points"][-1]["day"] == b["points"][-1]["day"]
        and a["intraday"] == b["intraday"]
    )
    return {
        "enabled": True,
        "start": start,
        "arms": arms,
        "paired": len(common),
        "difference": round(b["gain"] - a["gain"], 6) if aligned else None,
        "pair": [d[common[-1]] for d in slots] if common else [],
    }


if __name__ == "__main__":
    print(ledger.encode(create()))
