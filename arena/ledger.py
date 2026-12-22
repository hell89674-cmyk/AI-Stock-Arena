import json
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from . import market
from .engine import INITIAL, MODELS, STOCKS, Decision, settle

CN = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
layered = ContextVar("layered", default=False)


@contextmanager
def branch(experiment):
    """Scope only the account and strategy stores to this task/thread."""
    token = layered.set(experiment)
    try:
        yield
    finally:
        layered.reset(token)


def path(mode):
    folder = DATA / "6d" if layered.get() and mode in ("live", "strategy") else DATA
    return folder / f"{mode}.db"


def now():
    return datetime.now(CN)


def encode(item):
    return json.dumps(item, ensure_ascii=False)


@contextmanager
def database(mode, write=False):
    DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(path(mode), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    finally:
        db.close()


def initialize(mode):
    with database(mode, True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, market TEXT, accounts TEXT)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS decisions(
            id INTEGER PRIMARY KEY, model TEXT, decided TEXT, received TEXT, eligible TEXT,
            orders TEXT, UNIQUE(model, decided))""")
        db.execute("""CREATE TABLE IF NOT EXISTS results(
            id INTEGER PRIMARY KEY REFERENCES decisions, day TEXT REFERENCES days, fills TEXT)""")
        tables = [("days", "day"), ("decisions", "id"), ("results", "id")]
        if mode == "live":
            db.execute("""CREATE TABLE IF NOT EXISTS ticks(
                slot TEXT PRIMARY KEY, snapshot TEXT NOT NULL, events TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS fast_ticks(
                seen TEXT PRIMARY KEY, state TEXT NOT NULL, events TEXT NOT NULL)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS fast_fills ON fast_ticks(seen) WHERE events!='[]'"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS minute_fills ON ticks(slot) WHERE events!='[]'"
            )
            tables.extend([("ticks", "slot"), ("fast_ticks", "seen")])
            db.execute("""CREATE TABLE IF NOT EXISTS ai_calls(
                ref TEXT PRIMARY KEY, day TEXT NOT NULL, account TEXT NOT NULL, model TEXT NOT NULL,
                requested TEXT NOT NULL, fen INTEGER NOT NULL CHECK(fen>0))""")
            db.execute("""CREATE TABLE IF NOT EXISTS event_triggers(
                ref TEXT PRIMARY KEY REFERENCES ai_calls,started TEXT NOT NULL,payload TEXT NOT NULL)""")
            tables.append(("event_triggers", "ref"))
            db.execute("""CREATE TABLE IF NOT EXISTS ai_answers(
                ref TEXT PRIMARY KEY REFERENCES ai_calls, received TEXT NOT NULL,
                status TEXT NOT NULL, usage TEXT NOT NULL, plan TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS plan_changes(
                id TEXT PRIMARY KEY, ref TEXT NOT NULL REFERENCES ai_answers,
                seen TEXT NOT NULL, symbol TEXT NOT NULL, body TEXT NOT NULL)""")
            tables.append(("plan_changes", "id"))
            db.execute("""CREATE TABLE IF NOT EXISTS action_receipts(
                id INTEGER PRIMARY KEY, ref TEXT NOT NULL REFERENCES ai_answers,
                seen TEXT NOT NULL, kind TEXT NOT NULL, ordinal INTEGER NOT NULL,
                symbol TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
                facts TEXT NOT NULL)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS by_action ON action_receipts(ref,seen)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS signal_log(
                id INTEGER PRIMARY KEY, task TEXT NOT NULL, seen TEXT NOT NULL,
                stage TEXT NOT NULL, reason TEXT NOT NULL, payload TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_signal_time ON signal_log(seen)")
            tables.extend([("action_receipts", "id"), ("signal_log", "id")])
            db.execute("""CREATE TABLE IF NOT EXISTS reviews(
                day TEXT PRIMARY KEY REFERENCES days, created TEXT NOT NULL,
                stats TEXT NOT NULL, analysis TEXT, status TEXT NOT NULL)""")
            tables.extend(
                [("ai_calls", "ref"), ("ai_answers", "ref"), ("reviews", "day")]
            )
        for table, key in tables:
            # REPLACE can bypass delete triggers on a fresh SQLite connection.
            conflict = f"{key} = NEW.{key}"
            if table == "decisions":
                conflict += " OR (model = NEW.model AND decided = NEW.decided)"
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS lock_{table}_replace
                BEFORE INSERT ON {table} WHEN EXISTS (SELECT 1 FROM {table} WHERE {conflict})
                BEGIN SELECT RAISE(ABORT, 'append only'); END""")
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS lock_{table}_{op}
                    BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT, 'append only'); END""")
        if mode == "demo" and not latest(db):
            seed(db)


def event_batches(db, *, day="", cutoff="9999"):
    """Merge both append-only streams without leaking a later same-minute fill."""
    start = day + "T" if day else ""
    end = day + "U" if day else "9999"
    rows = db.execute(
        """
        SELECT json_extract(snapshot,'$.stamp') AS seen,events FROM ticks
        WHERE events!='[]' AND slot>=? AND slot<? AND json_extract(snapshot,'$.stamp')<=?
        UNION ALL
        SELECT seen,events FROM fast_ticks WHERE events!='[]' AND seen>=? AND seen<? AND seen<=?
        ORDER BY seen""",
        (start, end, cutoff, start, end, cutoff),
    )
    for row in rows:
        yield row["seen"], json.loads(row["events"])


def events(db, *, day="", cutoff="9999"):
    for _, batch in event_batches(db, day=day, cutoff=cutoff):
        yield from batch


def latest(db):
    return db.execute("SELECT * FROM days ORDER BY day DESC LIMIT 1").fetchone()


def record(db, decision: Decision, demo, received):
    last = latest(db)
    if not last:
        raise ValueError("请先同步首日基准")
    for o in decision.orders:
        if o.symbol not in STOCKS:
            raise ValueError(f"{o.symbol} 不在股票池内")
    stamp = decision.decided_at.astimezone(CN)
    if stamp > received:
        raise ValueError("决策时间不可晚于接收时间")
    prev = date.fromisoformat(last["day"])
    if stamp < datetime.combine(prev, time(15), CN):
        raise ValueError("不可补录上次收盘前的决策")
    if demo:
        day = market.next_demo(prev)
        if stamp >= datetime.combine(day, time(9, 15), CN):
            raise ValueError("请使用演示时钟，决策须早于下一交易日 09:15")
    else:
        day = received.date() + timedelta(days=int(received.time() >= time(9, 15)))
        day = max(day, prev + timedelta(days=1))
    try:
        db.execute(
            "INSERT INTO decisions VALUES (NULL,?,?,?,?,?)",
            (
                decision.model,
                stamp.isoformat(),
                received.isoformat(),
                str(day),
                encode([o.model_dump() for o in decision.orders]),
            ),
        )
    except sqlite3.IntegrityError:
        raise ValueError("该模型同一时刻的决策已锁定，不可重复导入") from None


def pending(db):
    return db.execute("""SELECT d.* FROM decisions d LEFT JOIN results r USING(id)
                         WHERE r.day IS NULL ORDER BY id""").fetchall()


def post(db, daily):
    last = latest(db)
    if last and daily["day"] <= last["day"]:
        raise ValueError("不可覆盖历史交易日")
    accounts = (
        json.loads(last["accounts"])
        if last
        else {m: {"cash": INITIAL, "equity": INITIAL, "positions": {}} for m in MODELS}
    )
    rows = [r for r in pending(db) if r["eligible"] <= daily["day"]]
    fills = []
    for model, account in accounts.items():
        batches = [
            (r["id"], json.loads(r["orders"])) for r in rows if r["model"] == model
        ]
        results = settle(
            account, daily["quotes"], [o for _, orders in batches for o in orders]
        )
        for ident, orders in batches:
            fills.append((ident, daily["day"], encode(results[: len(orders)])))
            results = results[len(orders) :]
    db.execute(
        "INSERT INTO days VALUES (?,?,?)",
        (daily["day"], encode(daily), encode(accounts)),
    )
    db.executemany("INSERT INTO results VALUES (?,?,?)", fills)


def advance(db, demo, expected):
    last = latest(db)
    if (last["day"] if last else None) != expected:
        raise ValueError("账本已更新，请刷新页面")
    prev = date.fromisoformat(expected) if last else None
    stamp = now()
    if demo:
        day = market.next_demo(prev)
        if day > stamp.date() or (day == stamp.date() and stamp.time() < time(15)):
            raise ValueError("不可推进至尚未收盘的日期")
        daily = market.demo_market(day, json.loads(last["market"]))
    else:
        end = stamp.date() - timedelta(days=int(stamp.time() < time(16)))
        codes = set()
        if last:
            for account in json.loads(last["accounts"]).values():
                codes.update(account["positions"])
        for row in pending(db):
            if row["eligible"] <= str(end):
                codes.update(o["symbol"] for o in json.loads(row["orders"]))
        try:
            daily = market.public_market(prev, end, codes)
        except Exception as exc:
            raise ValueError(
                "公开行情暂不可用或没有新交易日，未结算。请在数据发布后重试。"
            ) from exc
        if daily["day"] > str(end):
            raise ValueError("行情尚未收盘")
    post(db, daily)


def state(db, demo):
    days = []
    for row in db.execute("SELECT * FROM days ORDER BY day"):
        data = json.loads(row["market"])
        days.append({**data, "accounts": json.loads(row["accounts"])})
    history = []
    for row in db.execute(
        """SELECT * FROM decisions LEFT JOIN results USING(id)
           ORDER BY decided DESC, id DESC"""
    ):
        orders = json.loads(row["orders"])
        results = json.loads(row["fills"]) if row["fills"] else [{} for _ in orders]
        for order, result in zip(orders, results):
            history.append(
                {
                    k: row[k]
                    for k in ("id", "model", "decided", "received", "eligible", "day")
                }
                | order
                | result
            )
    return {
        "days": days,
        "history": history,
        "stocks": {k: v[0] for k, v in STOCKS.items()},
        "demo": demo,
        "clock": now().isoformat(),
    }


def seed(db):
    day = market.DEMO_START
    prior = market.demo_market(day, None)
    post(db, prior)
    groups = [
        {"600036": 300, "000333": 200, "601318": 200, "600900": 500, "000001": 1000},
        {"002594": 100, "600030": 400, "300059": 500, "688981": 200, "601398": 1700},
    ]
    for i in range(1, 91):
        nxt = market.next_demo(day)
        if nxt >= now().date():
            break
        for model, group in zip(MODELS, groups):
            orders = []
            if i == 1:
                orders = [
                    {
                        "symbol": k,
                        "side": "BUY",
                        "quantity": v,
                        "reason": "按等风险预算分散建仓",
                    }
                    for k, v in group.items()
                ]
            elif i % 5 in (0, 1):
                code = list(group)[(i // 5 - 1) % 5]
                sell = i % 5 == 0
                orders = [
                    {
                        "symbol": code,
                        "quantity": 200 if code.startswith("688") else 100,
                        "side": "SELL" if sell else "BUY",
                        "reason": "定期降低单股风险敞口"
                        if sell
                        else "按目标权重回补仓位",
                    }
                ]
            if orders:
                stamp = datetime.combine(day, time(18), CN)
                record(
                    db,
                    Decision(model=model, decided_at=stamp, orders=orders),
                    True,
                    stamp,
                )
        day = nxt
        prior = market.demo_market(day, prior)
        post(db, prior)
