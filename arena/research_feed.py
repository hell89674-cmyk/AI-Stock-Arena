"""Low-priority public research collector, isolated from the trading clock."""

import logging
import math
import os
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from . import ledger, live_feed, research

EM = "https://emweb.securities.eastmoney.com/PC_HSF10/"
CN = "https://www.cninfo.com.cn/new/"
SINA = "https://vip.stock.finance.sina.com.cn/"
log = logging.getLogger("uvicorn.error")


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def fact(key, source, url, data, published=None, updated=None):
    return {
        "id": key,
        "source": source,
        "url": url,
        "data": data,
        "published": published,
        "updated": updated,
    }


def event(title):
    return next(
        (
            x
            for x in (
                "业绩预告",
                "业绩快报",
                "减持",
                "增持",
                "回购",
                "分红",
                "风险",
                "合同",
                "年度报告",
                "季度报告",
                "半年报",
                "处罚",
                "重组",
            )
            if x in title
        ),
        "其他",
    )


class Sources:
    def __init__(self, client):
        self.client = client
        self.org = {}

    def get(self, url, **params):
        return self.client.get(url, params=params).raise_for_status()

    def profile(self, c):
        code = live_feed.exchange(c).upper() + c
        url = EM + "CompanySurvey/CompanySurveyAjax"
        info = self.get(url, code=code).json()["jbzl"]
        if info["agdm"] != c:
            raise ValueError("code")
        boards = self.get(EM + "CoreConception/PageAjax", code=code).json()["ssbk"]
        tags = [b["BOARD_NAME"] for b in boards if b["SECURITY_CODE"] == c]
        return [
            fact(
                "profile",
                "东方财富",
                url + "?code=" + code,
                {
                    "name": info["gsmc"],
                    "industry": info["sshy"],
                    "business": (info.get("gsjj") or info.get("jyfw") or "")[:240],
                    "tags": tags[:12],
                },
            )
        ]

    def report(self, c):
        sec = c + "." + live_feed.exchange(c).upper()
        url = "https://datacenter.eastmoney.com/securities/api/data/get"
        try:
            resp = self.get(
                url,
                type="RPT_F10_FINANCE_MAINFINADATA",
                sty="APP_F10_MAINFINADATA",
                filter=f'(SECUCODE="{sec}")',
                p=1,
                ps=8,
                sr=-1,
                st="REPORT_DATE",
                source="HSF10",
                client="PC",
            )
            rows = resp.json()["result"]["data"]
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            resp = self.get(
                EM + "NewFinanceAnalysis/ZYZBAjaxNew",
                code=live_feed.exchange(c).upper() + c,
                type="0",
            )
            rows = resp.json()["data"][:8]
        out = []
        for r in rows:
            if (
                r["SECUCODE"] != sec
                or not r.get("NOTICE_DATE")
                or r.get("CURRENCY") != "CNY"
            ):
                continue
            period = r["REPORT_DATE"][:10]
            if period > r["NOTICE_DATE"][:10]:
                continue
            updated = (r.get("UPDATE_DATE") or "")[:10] or None
            data = {
                "period": period,
                "updated": updated,
                "roe": number(r.get("ROEJQ")),
                "revenue_yoy": number(r.get("TOTALOPERATEREVETZ")),
                "profit_yoy": number(r.get("PARENTNETPROFITTZ")),
                "revenue": number(r.get("TOTALOPERATEREVE")),
                "profit": number(r.get("PARENTNETPROFIT")),
            }
            out.append(
                fact(
                    period,
                    "东方财富",
                    str(resp.url),
                    data,
                    r["NOTICE_DATE"][:10],
                    updated,
                )
            )
        if not out:
            raise ValueError("no report")
        return out

    def announcement(self, c):
        if not self.org:
            rows = self.get(CN + "data/szse_stock.json").json()["stockList"]
            self.org = {
                x["code"]: x["orgId"] for x in rows if x.get("category") == "A股"
            }
        day = ledger.now().date()
        params = {
            "pageNum": 1,
            "pageSize": 10,
            "column": "sse" if c.startswith("6") else "szse",
            "tabName": "fulltext",
            "stock": c + "," + self.org[c],
            "seDate": f"{day - timedelta(days=120)}~{day}",
            "isHLtitle": "false",
        }
        rows = (
            self.client.post(CN + "hisAnnouncement/query", data=params)
            .raise_for_status()
            .json()["announcements"]
        )
        out = {}
        for r in rows or []:
            if r["secCode"] != c or not r.get("adjunctUrl"):
                continue
            t = datetime.fromtimestamp(r["announcementTime"] / 1000, ledger.CN)
            when = (
                t.isoformat() if t.time().isoformat() != "00:00:00" else str(t.date())
            )
            title = re.sub("<[^>]+>", "", r["announcementTitle"])[:120]
            key = str(r["announcementId"])
            out[key] = fact(
                key,
                "巨潮资讯",
                "https://static.cninfo.com.cn/" + r["adjunctUrl"].lstrip("/"),
                {"title": title, "category": event(title)},
                when,
            )
        return list(out.values())

    def news(self, c):
        resp = self.get(
            SINA
            + "corp/go.php/vCB_AllNewsStock/symbol/"
            + live_feed.exchange(c)
            + c
            + ".phtml"
        )
        soup = BeautifulSoup(
            resp.content.decode("gb18030", errors="replace"), "html.parser"
        )
        out = {}
        for link in soup.select(".datelist a[href]"):
            raw = " ".join(str(link.previous_sibling).split())
            m = re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", raw)
            url = link["href"]
            uri = urlparse(url)
            if (
                not m
                or uri.scheme != "https"
                or not (uri.hostname or "").endswith((".sina.com.cn", ".sina.cn"))
            ):
                continue
            when = (
                datetime.fromisoformat(m.group()).replace(tzinfo=ledger.CN).isoformat()
            )
            title = link.get_text(strip=True)[:120]
            if title:
                out[url] = fact(
                    url,
                    "新浪财经·个股资讯",
                    url,
                    {"title": title, "category": event(title)},
                    when,
                )
            if len(out) >= 10:
                break
        if not out:
            raise ValueError("news unavailable")
        return list(out.values())

    def valuation(self, codes):
        url = "https://qt.gtimg.cn/q=" + ",".join(
            live_feed.exchange(c) + c for c in codes
        )
        rows = {}
        for line in self.get(url).content.decode("gb18030").splitlines():
            f = line.partition('="')[2].split("~")
            if len(f) < 47 or f[2] not in codes or not re.fullmatch(r"\d{14}", f[30]):
                continue
            t = datetime.strptime(f[30], "%Y%m%d%H%M%S").replace(tzinfo=ledger.CN)
            c = f[2]
            rows[c] = [
                fact(
                    "valuation",
                    "腾讯行情",
                    "https://qt.gtimg.cn/q=" + live_feed.exchange(c) + c,
                    {
                        "pe": number(f[39]),
                        "pb": number(f[46]),
                        "price_yuan": number(f[3]),
                    },
                    t.isoformat(),
                )
            ]
        return rows

    def flow(self, codes):
        resp = self.get(
            SINA + "quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_ssggzj",
            page=1,
            num=6500,
            sort="symbol",
            asc=1,
            # The provider’s hs300 list lags index changes. Filter locally.
            bankuai="hs_a",
            shession="qr",
        )
        rows = {}
        for r in resp.json():
            c = r["symbol"][2:]
            if c not in codes:
                continue
            data = {
                "inflow": number(r.get("r0_in")),
                "outflow": number(r.get("r0_out")),
                "net": number(r.get("r0_net")),
                "amount": number(r.get("amount")),
            }
            if data["net"] is not None:
                rows[c] = [fact("flow", "新浪财经", str(resp.url), data)]
        return rows


def refresh(source, kind, codes):
    try:
        fn = getattr(source, kind)
        batch = fn(codes) if kind in ("valuation", "flow") else {codes[0]: fn(codes[0])}
        research.record_batch(kind, batch)
        missing = set(codes) - batch.keys()
        error = "数据源缺少该股票"
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
    ) as e:
        missing = codes
        error = "采集失败 · " + type(e).__name__
    if missing:
        research.record_batch(kind, {c: [] for c in missing}, error)


def collect(worker):
    from .live import session

    with httpx.Client(
        timeout=5,
        transport=httpx.HTTPTransport(retries=1),
        trust_env=False,
        follow_redirects=True,
    ) as client:
        source = Sources(client)
        fast_minute = None
        while not worker.stop.is_set():
            try:
                now = ledger.now()
                codes = sorted(worker.pool.get("names", {}))
                if not codes or now.weekday() >= 5 or now.hour < 7 or now.hour >= 23:
                    worker.stop.wait(30)
                    continue
                minute = now.strftime("%Y%m%d%H%M")
                active = session(now) and worker.calendar.get(str(now.date()))
                if fast_minute != minute and (
                    active or not fast_minute or minute.endswith("1501")
                ):
                    for i in range(0, len(codes), 100):
                        refresh(source, "valuation", codes[i : i + 100])
                    if os.getenv("ARENA_RESEARCH_FLOW", "1") == "1" and (
                        active or now.hour >= 15
                    ):
                        refresh(source, "flow", codes)
                    fast_minute = minute
                with ledger.database("research") as db:
                    checks = {
                        (r["code"], r["kind"]): (
                            datetime.fromisoformat(r["checked"]),
                            r["error"],
                        )
                        for r in db.execute("SELECT * FROM checks")
                    }
                focus = set(worker.all_focus)
                jobs = []
                for c in sorted(codes, key=lambda c: c not in focus):
                    for kind, ttl in [
                        ("profile", 604800),
                        ("report", 43200),
                        ("announcement", 300 if active and c in focus else 3600),
                        ("news", 300 if active and c in focus else 3600),
                    ]:
                        if (
                            kind == "news"
                            and os.getenv("ARENA_RESEARCH_NEWS", "1") != "1"
                        ):
                            continue
                        last, err = checks.get((c, kind), (None, None))
                        if last is None or (now - last).total_seconds() >= (
                            600 if err else ttl
                        ):
                            jobs.append((kind, c))
                for kind, c in jobs[:8]:
                    if worker.stop.wait(0.35):
                        return
                    refresh(source, kind, [c])
                    if ledger.now().minute != now.minute:
                        break
                if not jobs:
                    worker.stop.wait(5)
            except Exception:
                log.exception("Research refresh failed")
                worker.stop.wait(30)
