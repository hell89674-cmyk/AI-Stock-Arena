from contextlib import asynccontextmanager
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (
    candles,
    credentials,
    experiment,
    feedback,
    feeds,
    holding_plans,
    ledger,
    live,
    quant,
    research,
    sentiment,
    strategy,
    technical,
    universe,
    wide,
)
from .engine import STOCKS, Decision

Mode = Literal["demo", "public", "quant"]
Group = Literal["6c", "6d"]
feed_lock = Lock()  # BaoStock uses one shared session.


@asynccontextmanager
async def lifespan(app):
    for mode in ("demo", "public", "quant"):
        ledger.initialize(mode)
    research.initialize()
    live.initialize_layered()
    app.state.worker = live.Worker(feed_lock, layered=True)
    app.state.charts = candles.ChartCache()
    app.state.worker.start()
    try:
        yield
    finally:
        app.state.worker.stop.set()
        await app.state.charts.client.aclose()


app = FastAPI(title="AI-Stock-Arena", lifespan=lifespan)


@app.exception_handler(ValueError)
async def invalid(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def group_worker(group):
    if group == "6c":
        raise HTTPException(status_code=410, detail="6C 已停用，请使用 6D 分层记忆")
    return app.state.worker


@app.get("/api/live")
def live_overview(group: Group = "6d"):
    worker = group_worker(group)
    with ledger.branch(worker.layered), ledger.database("live") as db:
        data = live.state(db, worker)
    data["live"]["experiment"] = None
    data["live"]["group"] = group
    return data


@app.get("/api/live/comparison")
def comparison():
    return experiment.report(app.state.worker, live.last_snapshot)


@app.get("/api/live/sentiment")
def market_sentiment(scope: Literal["pool", "all"] = "pool"):
    if scope == "all":
        return JSONResponse(wide.dashboard())
    with ledger.branch(app.state.worker.layered):
        return sentiment.dashboard()


@app.get("/api/live/strategy")
def strategy_analysis(group: Group = "6d"):
    with ledger.branch(group_worker(group).layered):
        with ledger.database("live") as db:
            at = ledger.now().isoformat(timespec="microseconds")
            snapshot = live.last_snapshot(db, cutoff=at) or {}
            cycles = holding_plans.dashboard(db, snapshot, at)
        return feedback.snapshot(at) | {
            "lessons": strategy.lessons(at),
            "cycles": cycles,
        }


@app.get("/api/live/research")
def stock_research(symbols: str):
    worker = app.state.worker
    codes = symbols.split(",")
    if (
        not 1 <= len(codes) <= 4
        or len(set(codes)) != len(codes)
        or not all(c in worker.pool.get("names", {}) for c in codes)
    ):
        raise ValueError("请选择交易池内 1 至 4 只不同股票")
    at = ledger.now().isoformat(timespec="microseconds")
    industry = worker.industry
    groups = (
        industry.get("groups", {})
        if industry.get("seen", "") <= at and industry.get("effective", "") <= at[:10]
        else {}
    )
    return research.inspect_codes(codes, at, groups)


@app.get("/api/live/bars/{code}")
async def bars(
    request: Request,
    code: str,
    period: Literal["1", "5", "15", "30", "60", "day", "week"] = "5",
):
    if code not in candles.INDICES and (not code.isdigit() or len(code) != 6):
        raise ValueError("股票代码应为六位数字")
    worker = request.app.state.worker
    if code in candles.INDICES or code in worker.pool.get("names", {}):
        return await run_in_threadpool(technical.chart, code, period, ledger.now())
    if code not in universe.load().get("codes", []):
        raise ValueError("该代码不在当前观察名单内")
    scale = 240 if period in ("day", "week") else int(period)
    notice = await request.app.state.charts.refresh(code, scale, worker.calendar)
    chart = await run_in_threadpool(
        technical.chart, code, period, ledger.now(), native=True
    )
    return chart | {"observation": True, "notice": notice}


@app.post("/api/live/keys/{model}")
async def set_key(model: Literal["GPT", "DeepSeek"], request: Request):
    host = request.headers.get("host", "")
    if (
        host.split(":")[0] not in {"localhost", "127.0.0.1"}
        or request.headers.get("origin") != "http://" + host
        or request.headers.get("x-arena") != "settings"
    ):
        return JSONResponse(
            status_code=403, content={"detail": "请从本机模拟盘页面配置"}
        )
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("key"), str):
        return JSONResponse(status_code=400, content={"detail": "密钥格式不正确"})
    credentials.save(model, body["key"])
    return {"saved": True}


@app.get("/api/{mode}")
def overview(mode: Mode):
    with ledger.database(mode) as db:
        data = ledger.state(db, mode == "demo")
        if mode == "quant":
            last = ledger.latest(db)
            data["stocks"] = {c: STOCKS[c][0] for c in feeds.CODES}
            data["remaining"] = len(quant.remaining(last["day"] if last else None))
        return data


@app.post("/api/quant/sync")
def sync():
    try:
        with feed_lock:
            return {"added": feeds.download()}
    except Exception as exc:
        raise ValueError("行情暂未发布或数据不完整，稍后重试。") from exc


@app.post("/api/{mode}/decisions", status_code=201)
def submit(mode: Literal["demo", "public"], decision: Decision):
    with ledger.database(mode, True) as db:
        ledger.record(db, decision, mode == "demo", ledger.now())
    return {"locked": True}


class Advance(BaseModel):
    last_day: str | None
    count: Literal[1, 5] = 1


@app.post("/api/{mode}/advance")
def advance(mode: Mode, request: Advance):
    with ledger.database(mode, True) as db:
        if mode == "quant":
            quant.replay(db, request.last_day, request.count)
        elif mode == "public":
            with feed_lock:
                ledger.advance(db, False, request.last_day)
        else:
            ledger.advance(db, True, request.last_day)
    return {"settled": True}


if (ledger.ROOT / "dist").is_dir():
    app.mount("/", StaticFiles(directory=ledger.ROOT / "dist", html=True))
