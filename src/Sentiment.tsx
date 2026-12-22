import { useEffect, useRef, useState } from "react";
import {
  Activity,
  ChartColumn,
  ChartNoAxesCombined,
  CandlestickChart,
  Layers,
  ListOrdered,
  Search,
  X,
} from "lucide-react";
import { api, money, pct, tone, stamp, State } from "./data";
import Candles from "./Candles";
import "./sentiment.css";

type Point = {
  time: string;
  score: number | null;
  phase: string | null;
  up_pct: number | null;
  valid: number;
  total: number;
  up: number;
  down: number;
  median_pct: number | null;
};
type Book = { bids: number[][]; asks: number[][]; spread: number | null };
type Stock = {
  code: string;
  name: string;
  change: number;
  price: number;
  bin: number;
  group: string | null;
  time: string;
  volume: number;
  amount: number | null;
  ratio: number | null;
  amplitude: number | null;
  book: Book | null;
  limit: { state: string; first: string | null; opened: boolean; days: number } | null;
};
type Sector = {
  name: string;
  change: number;
  count: number;
  up: number;
  leader: string;
  rank_change: number | null;
  amount_pct: number | null;
  limit_up: number;
  broken: number;
};
type Pulse = {
  scope: string;
  version: number;
  closing: boolean;
  roster: { day: string; counts: Record<string, number> } | null;
  quotes_from: string | null;
  quotes_to: string | null;
  asof: string;
  source: string;
  legacy: boolean;
  breadth: Point & {
    flat: number;
    bins: number[];
    missing: number;
    halted: number;
    limit_up: number;
    broken: number;
    resealed: number;
    leader_pct: number | null;
    leader_count: number;
    amount_delta_pct?: number;
    delta15_pp?: number;
    risk: number | null;
    strong: number;
    weak: number;
    seal_pct: number | null;
    score_delta: number | null;
  };
  labels: string[];
  history: Point[];
  rows: Stock[];
  sectors: Sector[];
  industry: { source?: string; effective?: string; overlay?: boolean };
  indices: Record<string, string>;
  missing: string[];
  halted: string[];
};
const groupName = (s: string) => s.replace(/^[A-Z]\d\d/, "");
function minute(time: string) {
  const [h, m] = time.split(":").map(Number);
  return h * 60 + m;
}
const slot = (time: string) => minute(time) - 570 - (time >= "13:00" ? 80 : 0);
function Trend({ points }: { points: Point[] }) {
  const [cursor, set] = useState<number | null>(null);
  const [metric, change] = useState<"score" | "up_pct">("up_pct");
  const focus = cursor === null ? points.at(-1) : points.find((p) => slot(p.time) === cursor);
  const x = (t: string) => slot(t) * 3;
  let path = "",
    last = -1,
    previousMinute = -1;
  const missing: string[] = [];
  for (const p of points) {
    const n = minute(p.time);
    if (previousMinute >= 0 && n - previousMinute > 1) {
      for (let j = previousMinute + 1; j < n; j++)
        if (j <= 690 || j >= 780)
          missing.push(Math.floor(j / 60) + ":" + String(j % 60).padStart(2, "0"));
    }
    previousMinute = n;
    const v = p[metric];
    if (v != null) path += (last + 1 === n && path ? " L" : " M") + x(p.time) + "," + (200 - 2 * v);
    last = v == null ? -1 : n;
  }
  return (
    <section className="panel pulseTrend">
      <div className="row">
        <h2>
          <Activity />
          {metric === "score" ? "日内情绪分" : "日内上涨占比"}
        </h2>
        <button
          className="pulseLink"
          onClick={() => change(metric === "score" ? "up_pct" : "score")}
        >
          {metric === "score" ? "看上涨占比" : "看情绪分"} · {points.length} 个快照
        </button>
      </div>
      <div className="readout">
        {focus ? (
          <>
            <b>{focus.time}</b>
            <strong>
              {metric === "score"
                ? focus.score == null
                  ? "—"
                  : focus.score.toFixed(1) + " " + (focus.phase ?? "")
                : focus.up_pct == null
                  ? "—"
                  : focus.up_pct.toFixed(2) + "%"}
            </strong>
            <span className="up">涨 {focus.up}</span>
            <span className="down">跌 {focus.down}</span>
            <span>
              有效 {focus.valid}/{focus.total}
            </span>
          </>
        ) : cursor !== null && cursor > 120 && cursor < 130 ? (
          "午间休市"
        ) : (
          "该分钟无快照"
        )}
      </div>
      <div className="pulsePlot">
        {[100, 75, 50, 25, 0].map((n) => (
          <small key={n} style={{ top: 100 - n + "%" }}>
            {n}
            {metric === "up_pct" ? "%" : ""}
          </small>
        ))}
        <svg
          viewBox="0 0 750 200"
          preserveAspectRatio="none"
          role="img"
          aria-label={metric === "score" ? "日内情绪分曲线" : "日内上涨占比曲线"}
          onPointerMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            set(Math.round((250 * (e.clientX - r.left)) / r.width));
          }}
          onPointerLeave={() => set(null)}
        >
          <rect x="360" width="30" height="200" fill="#f4f5fa" />
          {[0, 50, 100, 150, 200].map((y) => (
            <line
              key={y}
              x2="750"
              y1={y}
              y2={y}
              stroke={y === 100 ? "#c7c9d8" : "#ebedf5"}
              strokeDasharray={y === 100 ? "5 4" : "none"}
            />
          ))}
          <path
            d={path}
            fill="none"
            stroke="#694bea"
            strokeWidth="2.3"
            vectorEffect="non-scaling-stroke"
            strokeLinejoin="round"
          />
          {focus && focus[metric] != null && (
            <>
              <line
                x1={x(focus.time)}
                x2={x(focus.time)}
                y2="200"
                stroke="#8771ea"
                strokeDasharray="3 3"
              />
              <circle
                cx={x(focus.time)}
                cy={200 - 2 * focus[metric]}
                r="5"
                fill="#6846ed"
                stroke="white"
                strokeWidth="2"
              />
            </>
          )}
        </svg>
        <div>
          <span>09:30</span>
          <span>10:30</span>
          <span>11:30 / 13:00</span>
          <span>14:00</span>
          <span>15:00</span>
        </div>
      </div>
      <div className="muted pulseCaption">
        {missing.length
          ? "缺失 " +
            missing.length +
            " 分钟 · " +
            missing.slice(0, 5).join("、") +
            (missing.length > 5 ? " 等" : "")
          : "分钟采样"}
        · 午休与缺失时段断开显示
      </div>
    </section>
  );
}

function Depth({ row }: { row: Stock }) {
  const book = row.book!;
  return (
    <div className="bookGrid">
      <b>五档 · {row.time.slice(11, 19)}</b>
      <span>价格（元）</span>
      <span>挂单量（源单位）</span>
      {[...book.asks]
        .reverse()
        .concat(book.bids)
        .map(([price, size], i) => (
          <div key={i}>
            <span className={i < 5 ? "down" : "up"}>
              {i < 5 ? "卖 " + (5 - i) : "买 " + (i - 4)}
            </span>
            <b>{price ? money(price) : "—"}</b>
            <span>{size || "—"}</span>
          </div>
        ))}
      <span>买卖价差</span>
      <b>{book.spread == null ? "—" : money(book.spread)}</b>
    </div>
  );
}

const metrics = {
  change: "涨幅",
  loss: "跌幅",
  amount: "成交额",
  ratio: "量比",
  amplitude: "振幅",
  volume: "成交量",
};
type Metric = keyof typeof metrics;

function Score({ data }: { data: Pulse }) {
  const b = data.breadth;
  return (
    <section className="panel scorePanel">
      <div className="scoreItems">
        <div className="scoreMain">
          <span>综合情绪 · 试验版</span>
          <div>
            <strong>{b.score?.toFixed(1) ?? "—"}</strong> / 100 {b.phase && <b>{b.phase}</b>}
          </div>
          {b.score != null && (
            <div className="scoreScale">
              <i style={{ left: b.score + "%" }} />
            </div>
          )}
        </div>
        <div>
          <span>赚钱效应 · 上涨占比</span>
          <strong>
            {b.up_pct?.toFixed(2) ?? "—"}
            {b.up_pct != null && "%"}
          </strong>
          <small>
            涨 {b.up} · 跌 {b.down}
          </small>
        </div>
        <div>
          <span>风险偏好 · 强弱对比</span>
          <strong>{b.risk?.toFixed(1) ?? "—"}</strong>
          <small>
            涨 ≥3% {b.strong} 只 · 跌 ≥3% {b.weak} 只
          </small>
        </div>
        <div>
          <span>观测封板率</span>
          <strong>{b.seal_pct == null ? "—" : b.seal_pct.toFixed(2) + "%"}</strong>
          <small>
            {data.closing
              ? "盘后单次采样"
              : b.limit_up + b.broken
                ? "曾触板 " + (b.limit_up + b.broken) + " 只"
                : "未观测到触板"}
          </small>
        </div>
        <div>
          <span>15 分钟情绪变化</span>
          <strong>
            {b.score_delta == null
              ? "—"
              : (b.score_delta > 0 ? "+" : "") + b.score_delta.toFixed(1)}
          </strong>
          <small>
            {b.score == null
              ? "有效样本不足 90%"
              : b.score_delta == null
                ? "暂无同池对照"
                : "同一观察池 · 分"}
          </small>
        </div>
      </div>
      <details>
        <summary>查看评分与阶段规则 · v{data.version} · 仅供观察</summary>
        <p>
          综合分由市场宽度（45%）、涨跌幅中位数（35%）和风险偏好（20%）加权。市场宽度按上涨家数加一半平盘家数计算占比。中位数从
          −2% 至 +2% 映射至 0 至 100。风险偏好以 50 为中心，涨幅至少 3% 与跌幅至少 3%
          的股票占比每相差 1 个百分点，加减 2.5 分。各分项限制在 0 至
          100。赚钱效应以相对昨收上涨的股票占比近似。
        </p>
        <p>
          20 分及以下标为冰点，80 分及以上标为高潮。中间区间与同池 15 分钟前比较，回落至少 8
          分为退潮，上升至少 8 分且低于 55 分为修复，达到 55 分且上升至少 8 分或达到 60
          分且未回落为发酵，其他为分歧。缺失对照时不推断变化方向。封板率按现涨停除以现涨停与未回封之和计算。统计不包含
          ST 的涨停事件。评分未经收益预测验证，不触发交易。
        </p>
      </details>
    </section>
  );
}
function Coverage({ data }: { data: Pulse }) {
  return (
    <section className="panel marketCoverage">
      <h2>
        <Layers />
        交易所覆盖
      </h2>
      {["上海", "深圳", "北京"].map((name, i) => {
        const items = data.rows.filter(
          (r) => (r.code.startsWith("6") ? 0 : /^(92|4|8)/.test(r.code) ? 2 : 1) === i,
        );
        const up = items.filter((r) => r.change > 0).length,
          down = items.filter((r) => r.change < 0).length;
        return (
          <div className="exchangeRow" key={name}>
            <b>{name}</b>
            <div>
              <div className="row">
                <span className="up">涨 {up}</span>
                <span>平 {items.length - up - down}</span>
                <span className="down">跌 {down}</span>
              </div>
              <div className="exchangeBar">
                <i style={{ width: (100 * up) / (items.length || 1) + "%" }} />
                <i style={{ width: (100 * down) / (items.length || 1) + "%" }} />
              </div>
            </div>
            <b>{items.length} 只</b>
          </div>
        );
      })}
      <p className="muted">
        盘后仅有单点报价，不补画日内曲线。报价时间 {data.quotes_from?.slice(11, 19)} 至{" "}
        {data.quotes_to?.slice(11, 19)}。
      </p>
    </section>
  );
}
const normalize = (value: string) => value.normalize("NFKC").toUpperCase().replace(/\s+/g, "");
function Board({ data, codes }: { data: Pulse; codes: string[] }) {
  const b = data.breadth;
  const [filter, select] = useState<string>(""),
    [ranking, rank] = useState<Metric>("change"),
    [text, search] = useState(""),
    [count, more] = useState(12),
    [chart, open] = useState(""),
    [book, depth] = useState("");
  const [expanded, expand] = useState(false);
  const [sectorOrder, sortSectors] = useState("count");
  const table = useRef<HTMLElement>(null);
  function drill(value: string) {
    select(value);
    search("");
    rank("change");
    more(12);
    depth("");
    table.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  useEffect(() => {
    const url = new URL(location.href);
    const stock = url.searchParams.get("stock")?.trim();
    if (!stock) return;
    url.searchParams.delete("stock");
    window.history.replaceState(null, "", url);
    search(stock);
    const exact = data.rows.find((r) => r.code === stock || normalize(r.name) === normalize(stock));
    if (exact) open(exact.code);
    else if (data.halted.includes(stock) || data.missing.includes(stock)) open(stock);
    table.current?.scrollIntoView({ block: "start" });
  }, [data]);
  const by = ranking === "loss" ? "change" : ranking;
  const avail = (m: Metric) => m === "loss" || data.rows.some((x) => x[m] != null);
  const needle = normalize(text);
  const filtered = data.rows
    .filter(
      (x) =>
        (!filter ||
          x.group === filter ||
          data.labels[x.bin] === filter ||
          (filter === "涨停" && ["涨停", "回封"].includes(x.limit?.state ?? "")) ||
          (filter === "开板" && x.limit?.state === "开板") ||
          (filter === "回封" && x.limit?.state === "回封")) &&
        (!needle || normalize(x.name + x.code).includes(needle)) &&
        x[by] != null,
    )
    .sort((a, b) => (ranking === "loss" ? 1 : -1) * (a[by]! - b[by]!));
  const selected = data.rows.find((x) => x.code === chart);
  const excluded = [...data.halted, ...data.missing];
  const chartLink = (code: string, name?: string) => (
    <button
      key={code}
      className="pulseLink"
      aria-label={[name, code, "K线"].filter(Boolean).join(" ")}
      onClick={() => open(code)}
    >
      {name ?? code}
      <CandlestickChart size={15} />
    </button>
  );
  const activeBook = filtered.find((x) => x.code === book);
  const red = b.up_pct ?? 0,
    grey = b.valid ? (100 * b.flat) / b.valid : 0;
  const max = Math.max(1, ...b.bins);
  const ordered = [...data.sectors].sort((a, b) =>
    sectorOrder === "count"
      ? b.count - a.count
      : sectorOrder === "strong"
        ? b.change - a.change
        : a.change - b.change,
  );
  const pickedGroup = data.sectors.find((g) => g.name === filter);
  return (
    <div className="pulse">
      {chart && (
        <Candles
          key={chart}
          code={chart}
          observation={!codes.includes(chart) && !(chart in data.indices)}
          name={data.indices[chart] ?? selected?.name ?? chart}
          stamp={data.asof}
          onClose={() => open("")}
        />
      )}
      <div className="pulseMeta">
        <strong>
          {data.scope} · {data.legacy ? "历史样本" : data.closing ? "盘后补采" : "观察池"}
        </strong>
        <span>
          {data.source}　{stamp(data.asof)}{" "}
          {data.closing ? "接收" : data.asof.slice(11, 16) === "15:00" ? "收盘" : "快照"}
        </span>
        <span>
          有效{" "}
          <b>
            {b.valid}/{b.total}
          </b>{" "}
          · 停牌或无成交 {b.halted} · 缺失 {b.missing}
        </span>
      </div>
      {data.roster && (
        <div className="muted">
          名单更新于 {data.roster.day} · 沪 {data.roster.counts.sh + data.roster.counts.star} · 深{" "}
          {data.roster.counts.sz} · 北 {data.roster.counts.bj}
          {!data.closing && (
            <>
              {" "}
              · 报价时间 {data.quotes_from?.slice(11, 19)} 至 {data.quotes_to?.slice(11, 19)}
            </>
          )}
        </div>
      )}
      {!!(b.missing + b.halted) && (
        <details>
          <summary>查看未计入的股票</summary>
          <div className="pulseSkipped">
            缺失 {data.missing.length ? data.missing.map((c) => chartLink(c)) : "无"}
          </div>
          <div className="pulseSkipped">
            停牌或无成交 {data.halted.length ? data.halted.map((c) => chartLink(c)) : "无"}
          </div>
        </details>
      )}
      <Score data={data} />
      <div className="pulseGrid">
        <section className="panel thermometer">
          <div className="row">
            <h2>
              <ChartNoAxesCombined />
              市场宽度
            </h2>
            <span className="muted">相对昨收</span>
          </div>
          <div className="pulseGauge">
            <div
              className="dial"
              style={{
                background: b.valid
                  ? "conic-gradient(#ef5260 " +
                    red +
                    "%,#cbd1dd " +
                    red +
                    "% " +
                    (red + grey) +
                    "%,#17ae87 " +
                    (red + grey) +
                    "%)"
                  : "#edf0f5",
              }}
            >
              <div>
                <strong>{b.up_pct == null ? "—" : red.toFixed(2) + "%"}</strong>上涨占比
              </div>
            </div>
            <div className="pulseCounts">
              {[
                ["上涨", b.up, "up"],
                ["平盘", b.flat, ""],
                ["下跌", b.down, "down"],
              ].map(([n, v, c]) => (
                <div key={n}>
                  <span>{n}</span>
                  <b className={String(c)}>{v}</b>
                </div>
              ))}
            </div>
          </div>
          <div className="pulseMetrics">
            <div>
              涨跌幅中位数
              <strong className={tone(b.median_pct ?? 0)}>
                {b.median_pct == null
                  ? "—"
                  : (b.median_pct > 0 ? "+" : "") + b.median_pct.toFixed(3) + "%"}
              </strong>
            </div>
            <div>
              较 15 分钟前
              <strong>
                {b.delta15_pp == null
                  ? "—"
                  : (b.delta15_pp > 0 ? "+" : "") + b.delta15_pp.toFixed(2) + " 个百分点"}
              </strong>
            </div>
          </div>
        </section>
        {data.closing ? <Coverage data={data} /> : <Trend points={data.history} />}
      </div>
      <div className="pulseIndices">
        <b>价格指数 K 线</b>
        {Object.entries(data.indices).map(([code, name]) => (
          <button key={code} onClick={() => open(code)}>
            <CandlestickChart size={16} />
            {name}
          </button>
        ))}
        <span>独立行情 · 不作全收益基准</span>
      </div>
      <div className="pulseGrid reverse">
        <section className="panel">
          <div className="row">
            <h2>
              <ChartColumn />
              涨跌分布
            </h2>
            <span className="muted">点击分档查看个股</span>
          </div>
          <div className="histogram">
            {b.bins.map((n, i) => (
              <button
                key={i}
                disabled={!n}
                aria-label={data.labels[i] + " " + n + "只"}
                onClick={() => drill(data.labels[i])}
                className={tone(i - 5)}
              >
                <strong>{n}</strong>
                <div style={{ height: (106 * n) / max + "px" }} />
                <small>{data.labels[i].replaceAll("%", "").replace("~", "至")}</small>
              </button>
            ))}
          </div>
          <div className="pulseCaption muted">单位 %　边界按绝对涨跌幅归入外侧区间</div>
        </section>
        <section className="panel">
          <h2>
            <Layers />
            涨停与开板
          </h2>
          <div className="pulseLimits">
            {[b.limit_up, b.broken, b.resealed].map((n, i) => (
              <button
                key={i}
                disabled={!n || (data.closing && i > 0)}
                onClick={() => drill(["涨停", "开板", "回封"][i])}
              >
                {["现涨停", "未回封", "已回封"][i]}
                <strong>{data.closing && i > 0 ? "—" : n}</strong>
              </button>
            ))}
          </div>
          <div className="pulseCaption">
            昨日涨幅前十 · 今日均值{"　"}
            {b.leader_pct == null
              ? "暂无可比样本"
              : pct(b.leader_pct) + "（" + b.leader_count + " 只）"}
          </div>
          <div className="pulseCaption">
            成交额较昨日同期{"　"}
            {b.amount_delta_pct == null ? "暂无可比样本" : pct(b.amount_delta_pct)}
          </div>
          <div className="pulseCaption muted">
            {data.closing ? "盘后快照仅统计收盘涨停" : "仅统计分钟观测 · 已回封计入现涨停"}
          </div>
        </section>
      </div>
      <section className="panel">
        <div className="row">
          <h2>
            <Layers />
            行业热力图
          </h2>
          <div className="sectorControls">
            {!!ordered.length && (
              <select
                value={sectorOrder}
                aria-label="行业排序"
                onChange={(e) => sortSectors(e.target.value)}
              >
                <option value="count">样本最多</option>
                <option value="strong">涨幅居前</option>
                <option value="weak">跌幅居前</option>
              </select>
            )}
            {ordered.length > 12 && (
              <button className="pulseLink" onClick={() => expand(!expanded)}>
                {expanded ? "收起" : "全部 " + ordered.length + " 个行业"}
              </button>
            )}
          </div>
        </div>
        {ordered.length ? (
          <>
            <p className="muted">
              {data.industry.source} · {data.industry.effective}{" "}
              {data.industry.overlay ? "· 盘后补充分类，仅供展示 " : ""} · 覆盖{" "}
              {ordered.reduce((n, x) => n + x.count, 0)} 只 · 等权涨跌
            </p>
            <div className="sectorTiles">
              {ordered.slice(0, expanded ? undefined : 12).map((g) => {
                const color =
                  g.change > 0 ? "220,49,67" : g.change < 0 ? "0,151,111" : "128,137,161";
                return (
                  <button
                    key={g.name}
                    title={
                      groupName(g.name) +
                      " · 领涨 " +
                      g.leader +
                      " · 涨停 " +
                      g.limit_up +
                      " · 开板 " +
                      g.broken +
                      (g.amount_pct == null ? "" : " · 成交额占比 " + g.amount_pct + "%")
                    }
                    onClick={() => drill(g.name)}
                    style={{
                      background:
                        "rgba(" +
                        color +
                        "," +
                        (0.06 + Math.min(0.2, Math.abs(g.change) * 0.1)) +
                        ")",
                    }}
                  >
                    <b>{groupName(g.name)}</b>
                    <strong className={tone(g.change)}>{pct(g.change)}</strong>
                    <span>
                      {g.up}/{g.count} 上涨{" "}
                      {g.rank_change != null &&
                        " · 15分排名 " + (g.rank_change > 0 ? "+" : "") + g.rank_change}
                    </span>
                  </button>
                );
              })}
            </div>
          </>
        ) : (
          <p className="muted">当前快照无可用行业分类</p>
        )}
      </section>

      <section className="panel pulseRank" ref={table}>
        <div className="row">
          <h2>
            <ListOrdered />
            个股强弱榜
          </h2>
          <label>
            <Search size={16} />
            <input
              type="search"
              placeholder="搜索名称或代码"
              value={text}
              onChange={(e) => {
                search(e.target.value);
                more(12);
              }}
            />
          </label>
        </div>
        {excluded.includes(text.trim()) && (
          <p className="muted">本次快照无有效成交，查看历史 K 线 {chartLink(text.trim())}</p>
        )}
        {pickedGroup && (
          <p className="muted">
            {groupName(pickedGroup.name)} · {pickedGroup.count} 只 · 领涨 {pickedGroup.leader} ·
            涨停 {pickedGroup.limit_up} · 开板 {pickedGroup.broken}
            {pickedGroup.amount_pct != null && " · 成交额占比 " + pickedGroup.amount_pct + "%"}
          </p>
        )}
        <div className="rankSort">
          {(Object.keys(metrics) as Metric[]).map((m) => (
            <button
              key={m}
              onClick={() => {
                rank(m);
                more(12);
              }}
              disabled={!avail(m)}
              title={avail(m) ? metrics[m] : "快照未包含该指标"}
              aria-pressed={m === ranking}
            >
              {metrics[m]}
            </button>
          ))}
          {filter && (
            <button onClick={() => drill("")} className="pulseLink">
              {groupName(filter)} <X size={14} />
            </button>
          )}
          <span className="muted">{filtered.length} 只</span>
        </div>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {[
                  "排名",
                  "股票",
                  "行业",
                  "最新价",
                  "涨跌幅",
                  "成交量（万股）",
                  "成交额（亿）",
                  "量比",
                  "振幅",
                  "五档",
                ].map((n) => (
                  <th key={n}>{n}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filtered.slice(0, count).map((r, i) => (
                <tr key={r.code}>
                  <td>{i + 1}</td>
                  <td>
                    {chartLink(r.code, r.name)}
                    <small>
                      {r.code}
                      {r.limit &&
                        " · " +
                          (r.limit.first ?? "收盘") +
                          " " +
                          r.limit.state +
                          " · 观测连板 " +
                          r.limit.days +
                          " 天"}
                    </small>
                  </td>
                  <td>{r.group ? groupName(r.group) : "—"}</td>
                  <td>{money(r.price)}</td>
                  <td className={tone(r.change)}>{pct(r.change)}</td>
                  <td>{(r.volume / 1e4).toFixed(2)}</td>
                  <td>{r.amount == null ? "—" : (r.amount / 1e8).toFixed(2)}</td>
                  <td>{r.ratio ?? "—"}</td>
                  <td>{r.amplitude == null ? "—" : r.amplitude.toFixed(2) + "%"}</td>
                  <td>
                    {r.book ? (
                      <button
                        className="pulseLink"
                        onClick={() => depth(book === r.code ? "" : r.code)}
                      >
                        盘口
                      </button>
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {activeBook?.book && (
          <div
            className="pulseDepth"
            onClick={(e) => {
              if (e.currentTarget === e.target) depth("");
            }}
          >
            <section className="panel" role="dialog" aria-label="五档盘口">
              <div className="row">
                <h2>{activeBook.name}</h2>
                <button aria-label="关闭盘口" onClick={() => depth("")}>
                  <X />
                </button>
              </div>
              <Depth row={activeBook} />
            </section>
          </div>
        )}
        {!filtered.length && <div className="empty">当前条件下无有效股票</div>}
        {filtered.length > count && (
          <button className="moreStocks" onClick={() => more(count + 30)}>
            显示更多 · 已显示 {count} / {filtered.length}
          </button>
        )}
        <p className="muted">
          未采集的指标显示为 — 。盘口为单次快照，无法还原逐笔成交或撤单。
          {data.legacy && "历史快照按留存的成分股报价复算。"}
        </p>
      </section>
    </div>
  );
}

export default function Sentiment({ live }: { live: NonNullable<State["live"]> }) {
  const [scope, choose] = useState(() =>
    new URLSearchParams(location.search).get("scope") === "all" ? "all" : "pool",
  );
  const [data, set] = useState<Pulse | null>(),
    [error, fail] = useState(false);
  const refresh = scope === "all" ? live.wide_stamp : live.last;
  useEffect(() => {
    let ignore = false;
    api("live/sentiment?scope=" + scope)
      .then((d) => {
        if (!ignore) {
          set(d);
          fail(false);
        }
      })
      .catch(() => {
        if (!ignore) fail(true);
      });
    return () => {
      ignore = true;
    };
  }, [refresh, scope]);
  function switchTo(v: string) {
    if (scope === v) return;
    const url = new URL(location.href);
    url.searchParams.set("scope", v);
    window.history.replaceState(null, "", url);
    set(undefined);
    fail(false);
    choose(v);
  }
  const stale =
    data && live.session && (Date.now() - Date.parse(data.asof) > 75000 || data.closing);
  return (
    <>
      <div className="universeNav">
        <div className="segments">
          <button className={scope === "pool" ? "sel" : ""} onClick={() => switchTo("pool")}>
            沪深 300
          </button>
          <button className={scope === "all" ? "sel" : ""} onClick={() => switchTo("all")}>
            沪深北全 A
          </button>
        </div>
        <span>观察范围可切换 · 交易池仍为沪深 300</span>
      </div>
      {stale && (
        <p role="alert" className="up">
          观察数据未更新，以下为最近一次快照。过期数据不会用于决策。
        </p>
      )}
      {error ? (
        <div className="panel empty">市场数据暂不可用，请刷新重试</div>
      ) : data ? (
        <Board key={scope + data.asof.slice(0, 10)} data={data} codes={live.codes} />
      ) : (
        <div className="panel empty">
          {data === null ? "等待该观察池首个有效行情快照" : "正在读取市场快照…"}
        </div>
      )}
    </>
  );
}
