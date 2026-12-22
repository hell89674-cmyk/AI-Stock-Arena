"""Independent observation feed. Never adds symbols to trading snapshots."""

import json
import logging
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx

from . import ledger, live_feed, sentiment, universe

log = logging.getLogger("uvicorn.error")
SOURCE = "腾讯公开行情"
SCOPE = "沪深北 A 股"


def fetch(codes):
    """Bound concurrency and skip failed batches. No retries inside a minute."""
    with httpx.Client(timeout=4) as client, ThreadPoolExecutor(max_workers=5) as pool:

        def batch(part):
            try:
                return live_feed.tencent(client, part, observation=True)
            except (httpx.HTTPError, UnicodeError):
                return {}

        chunks = [codes[i : i + 100] for i in range(0, len(codes), 100)]
        return {
            code: q for group in pool.map(batch, chunks) for code, q in group.items()
        }


def filter_quotes(quotes, received, closing=False):
    day = received.date()
    valid = {}
    for code, q in quotes.items():
        t = datetime.fromisoformat(q["time"])
        if t.date() != day or t > received:
            continue
        hm = t.strftime("%H:%M")
        if closing:
            if hm < "15:00":
                continue
        elif not (
            ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00")
            and (received - t).total_seconds() <= 55
            and (received.strftime("%H:%M") != "15:00" or hm == "15:00")
        ):
            continue
        valid[code] = q
    return valid


def initialize():
    with ledger.database("wide", True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS observations(
            slot TEXT PRIMARY KEY, seen TEXT NOT NULL, segment TEXT NOT NULL,
            summary TEXT NOT NULL, payload BLOB NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS wide_seen ON observations(seen)")


def unpack(row):
    if not row:
        return None
    try:
        return json.loads(zlib.decompress(row[0]))
    except zlib.error as exc:
        raise ValueError("观察缓存损坏") from exc


def load_at(db, slot):
    return unpack(
        db.execute("SELECT payload FROM observations WHERE slot=?", (slot,)).fetchone()
    )


def history(db, s):
    return [
        json.loads(r[0])
        for r in db.execute(
            "SELECT summary FROM observations WHERE segment=? AND seen<=? ORDER BY slot",
            (s["segment"], s["stamp"]),
        )
    ]


def dashboard():
    if not (ledger.DATA / "wide.db").exists():
        return None
    with ledger.database("wide") as db:
        s = unpack(
            db.execute(
                "SELECT payload FROM observations ORDER BY slot DESC LIMIT 1"
            ).fetchone()
        )
        if not s:
            return None
        points = [] if s.get("closing") else history(db, s)
    return sentiment.render(s, points)


def usable(view, at):
    return bool(
        view
        and not view.get("closing")
        and view["pulse"]["breadth"]["score"] is not None
        and 0 <= (at - datetime.fromisoformat(view["stamp"])).total_seconds() <= 75
    )


def latest(at):
    """Pin the last committed, fresh observation for the entire decision."""
    if not (ledger.DATA / "wide.db").exists():
        return None
    with ledger.database("wide") as db:
        row = db.execute(
            """SELECT payload FROM observations WHERE seen BETWEEN ? AND ?
                          ORDER BY seen DESC LIMIT 1""",
            ((at - timedelta(seconds=75)).isoformat(), at.isoformat()),
        ).fetchone()
        s = unpack(row)
    return s if usable(s, at) else None


def store(s, roster, industry, prior_day):
    stamp = s["stamp"]
    day = stamp[:10]
    slot = stamp[:16]
    if roster["seen"] > stamp or not s["quotes"]:
        return False
    codes = roster["codes"]
    with ledger.database("wide") as db:
        prev = unpack(
            db.execute(
                "SELECT payload FROM observations ORDER BY slot DESC LIMIT 1"
            ).fetchone()
        )
        if prev and prev["stamp"][:16] >= slot:
            return False
        quarter = (datetime.fromisoformat(stamp) - timedelta(minutes=15)).isoformat()[
            :16
        ]
        older = load_at(db, quarter)
        yesterday = load_at(db, prior_day + stamp[10:16]) if prior_day else None
    s["roster"] = {
        "counts": roster["counts"],
        "day": roster["day"],
        "seen": roster["seen"],
    }
    if industry.get("seen", "") > stamp:
        industry = {}
    cls = dict(industry)
    labels = cls.get("groups", {})
    # Match equivalent BSE labels only when an existing industry name agrees.
    mapping = {name[3:]: name for name in labels.values()}
    bj = {c: mapping.get(name, name) for c, name in roster.get("bj_groups", {}).items()}
    cls.update(
        groups=labels | bj,
        source="BaoStock + 北交所",
        seen=max(roster["seen"], cls.get("seen", "")),
        effective=cls.get("effective", roster["day"]),
    )
    before = prev["pulse"] if prev else {}
    base = before if before.get("stamp", "")[:10] == prior_day else None
    pulse = sentiment.observe(s, codes, cls, before, base)
    pulse["scope"] = SCOPE
    s["pulse"] = pulse
    if s.get("closing"):
        for event in pulse["events"].values():
            event["first"] = None
    same = (
        before.get("stamp", "")[:10] == day
        and before.get("codes") == codes
        and before.get("version") == sentiment.VERSION
    )
    s["segment"] = prev["segment"] if same and not s.get("closing") else slot
    pulse["ranks"] = {
        g["name"]: i
        for i, g in enumerate(sentiment.sectors(sentiment.stocks(s), pulse), 1)
    }
    if not s.get("closing"):
        old = older["pulse"] if older and older["segment"] == s["segment"] else None
        y = yesterday["pulse"] if yesterday else None
        if y and (y["codes"] != codes or y["version"] != pulse["version"]):
            y = None
        sentiment.changes(pulse, old, y)
    packed = zlib.compress(
        json.dumps(s, ensure_ascii=False, separators=(",", ":")).encode(), level=1
    )
    with ledger.database("wide", True) as db:
        db.execute(
            "INSERT INTO observations VALUES (?,?,?,?,?)",
            (slot, stamp, s["segment"], ledger.encode(sentiment.point(pulse)), packed),
        )
    return True


def collect(worker):
    """One separate worker; unavailable observations never delay order matching."""
    initialize()
    roster = universe.load()
    attempt = None
    refresh_day = None
    closing_day = None
    while not worker.stop.wait(1):
        now = ledger.now()
        day = now.date().isoformat()
        hm = now.strftime("%H:%M")
        trading = worker.calendar.get(day)
        if not trading:
            continue
        try:
            if (
                not roster or (hm >= "16:30" and roster["day"] < day)
            ) and refresh_day != day:
                refresh_day = day
                roster = universe.update(universe.download())
                continue
            active = "09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00"
            closing = hm >= "16:30" and closing_day != day
            if (
                not roster
                or not (active or closing)
                or now.second < (12 if hm in ("11:30", "15:00") else 3)
                or attempt == (day, hm)
            ):
                continue
            if closing:
                closing_day = day
                with ledger.database("wide") as db:
                    if db.execute(
                        "SELECT 1 FROM observations WHERE slot>=?", (day + "T15:00",)
                    ).fetchone():
                        continue
            attempt = (day, hm)
            quotes = fetch(roster["codes"])
            seen = ledger.now()
            if seen.isoformat()[:16] != now.isoformat()[:16]:
                continue
            valid = filter_quotes(quotes, seen, closing)
            prior = max(
                (d for d, opened in worker.calendar.items() if opened and d < day),
                default=None,
            )
            if not store(
                {
                    "quotes": valid,
                    "stamp": seen.isoformat(),
                    "source": SOURCE,
                    "closing": closing,
                },
                roster,
                worker.industry,
                prior,
            ):
                log.warning("No valid observation at %s", seen)
            else:
                worker.wide_stamp = seen.isoformat()
        except Exception:
            log.exception("Full-market observation unavailable")
