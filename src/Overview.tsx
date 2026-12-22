import Candles from "./Candles";
import FastStatus from "./FastStatus";
import { useState, useRef, useLayoutEffect } from "react";
import {
  ArrowDownRight,
  ArrowUpRight,
  ChartNoAxesCombined,
  CandlestickChart,
  Crown,
  Landmark,
  Trophy,
  Info,
  Radio,
  Search,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";
import gpt from "@lobehub/icons-static-svg/icons/openai.svg";
import deep from "@lobehub/icons-static-svg/icons/deepseek-color.svg";
import { money, pct, tone, Series, State, summarize } from "./data";

export function Logo({ id }: { id: number }) {
  return id === 2 ? (
    <span className="bank">
      <Landmark size={21} />
    </span>
  ) : (
    <img className="modelLogo" src={id ? deep : gpt} alt="" />
  );
}

function line(values: number[], width: number, y: (n: number) => number) {
  return values
    .map(
      (v, i) =>
        (i ? "L" : "M") +
        ((width * i) / Math.max(1, values.length - 1)).toFixed(2) +
        " " +
        y(v).toFixed(2),
    )
    .join(" ");
}
function Spark({ s }: { s: Series }) {
  const vs = s.values,
    min = Math.min(...vs),
    max = Math.max(...vs);
  const path = line(vs, 150, (n) => 52 - ((n - min) / (max - min || 1)) * 46);
  return (
    <svg className="spark" viewBox="0 0 150 66" preserveAspectRatio="none" aria-hidden>
      <defs>
        <linearGradient id={"spark" + s.id} x2="0" y2="1">
          <stop stopColor={s.color} stopOpacity=".22" />
          <stop offset="1" stopColor={s.color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={path + " L150 66H0Z"} fill={"url(#spark" + s.id + ")"} />
      <path
        d={path}
        fill="none"
        stroke={s.color}
        strokeWidth="1.8"
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

export function Chart({
  series,
  dates,
}: {
  series: { name: string; id: number; color: string; values: number[] }[];
  dates: string[];
}) {
  const [period, setPeriod] = useState(0),
    [hover, setHover] = useState<number | null>(null);
  const [hidden, toggle] = useState<number[]>([]);
  const ref = useRef<HTMLDivElement>(null);
  const [w, width] = useState(900);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([e]) => width(e.contentRect.width));
    observer.observe(ref.current!);
    return () => observer.disconnect();
  }, []);
  const days = dates.slice(-period),
    len = days.length;
  const visible = series
    .filter((s) => !hidden.includes(s.id))
    .map((s) => ({ ...s, values: s.values.slice(-period) }));
  const vs = visible.flatMap((s) => s.values),
    max = Math.max(...vs),
    min = Math.min(...vs);
  const interval =
    [0.1, 0.2, 0.5, 1, 2, 2.5, 5, 10, 15, 20, 25, 50, 100].find((n) => n >= (max - min) / 5) ??
    Math.ceil((max - min) / 5);
  const low = Math.floor(min / interval),
    top = Math.max(low + 2, Math.ceil(max / interval));
  const labels = Array.from({ length: top - low + 1 }, (_, i) => (i + low) * interval);
  const left = w < 550 ? 42 : 53,
    right = w < 550 ? 12 : 22,
    inner = w - left - right;
  const height = w < 550 ? 195 : 238;
  const y = (v: number) => height - ((v / interval - low) / (top - low)) * (height - 14);
  const x = (i: number) => left + (i * inner) / Math.max(1, len - 1);
  const nDates = Math.min(len, w < 550 ? 4 : 9);
  const hi = hover != null && hover < len ? hover : null;
  return (
    <section className="panel chart">
      <div className="row">
        <h2>
          <ChartNoAxesCombined />
          累计收益率
        </h2>
        <div className="segments">
          {[7, 30, 60, 0].map((n) => (
            <button key={n} className={period === n ? "sel" : ""} onClick={() => setPeriod(n)}>
              {n ? "近" + n + "日" : "全部"}
            </button>
          ))}
        </div>
      </div>
      <div className="legend">
        {series.map((s) => (
          <button
            key={s.id}
            aria-pressed={!hidden.includes(s.id)}
            onClick={() => {
              if (hidden.includes(s.id)) toggle(hidden.filter((i) => i !== s.id));
              else if (hidden.length < series.length - 1) toggle([...hidden, s.id]);
            }}
          >
            <i style={{ borderColor: s.color, borderStyle: s.id === 2 ? "dashed" : "solid" }} />
            {s.name}
          </button>
        ))}
      </div>
      <div
        ref={ref}
        className="plot"
        onPointerMove={(e) => {
          const ratio = (e.clientX - e.currentTarget.getBoundingClientRect().left - left) / inner;
          setHover(Math.max(0, Math.min(len - 1, Math.round(ratio * (len - 1)))));
        }}
        onPointerLeave={() => setHover(null)}
      >
        <svg width="100%" height={height + 34} role="img" aria-label="累计收益率随交易日变化">
          {labels.map((v) => (
            <g key={v}>
              <text x={left - 13} y={y(v) + 4} textAnchor="end">
                {Number(v.toFixed(2))}%
              </text>
              <line
                x1={left}
                x2={w - right}
                y1={y(v)}
                y2={y(v)}
                stroke={v === 0 ? "#d6dae5" : "#e4e7f0"}
                strokeDasharray={v === 0 ? "" : "4 4"}
              />
            </g>
          ))}
          {Array.from({ length: nDates }, (_, i) => {
            const idx = Math.round(((len - 1) * i) / Math.max(1, nDates - 1));
            return (
              <text
                key={i}
                x={x(idx)}
                y={height + 26}
                textAnchor={w < 550 && i === nDates - 1 ? "end" : "middle"}
              >
                {days[idx].slice(5).replace("-", "/")}
              </text>
            );
          })}
          {hi != null && (
            <line
              x1={x(hi)}
              x2={x(hi)}
              y1={10}
              y2={height}
              stroke="#abb2c3"
              strokeDasharray="3 4"
            />
          )}
          {visible
            .slice()
            .reverse()
            .map((s) => {
              const path = line(s.values, inner, y),
                idx = hi ?? len - 1;
              return (
                <g key={s.id}>
                  <defs>
                    <linearGradient id={"fill" + s.id} x2="0" y2="1">
                      <stop stopColor={s.color} stopOpacity=".10" />
                      <stop offset="1" stopColor={s.color} stopOpacity=".005" />
                    </linearGradient>
                  </defs>
                  {s.id !== 2 && (
                    <path
                      d={path + " L" + inner + " " + height + "H0Z"}
                      transform={"translate(" + left + ",0)"}
                      fill={"url(#fill" + s.id + ")"}
                    />
                  )}
                  <path
                    transform={"translate(" + left + ",0)"}
                    d={path}
                    fill="none"
                    stroke={s.color}
                    strokeWidth={s.id === 2 ? 2 : 2.6}
                    strokeDasharray={s.id === 2 ? "6 5" : ""}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                  />
                  <circle
                    cx={x(idx)}
                    cy={y(s.values[idx])}
                    r="4.5"
                    stroke="white"
                    strokeWidth="2"
                    fill={s.color}
                  />
                </g>
              );
            })}
        </svg>
        {hi != null && (
          <div className="tip" style={{ left: Math.max(0, x(hi) + (x(hi) > w - 230 ? -216 : 12)) }}>
            {days[hi]}
            {visible.map((s) => (
              <div className="row" key={s.id}>
                <span>{s.name}</span>
                <strong style={{ color: s.color }}>{pct(s.values[hi])}</strong>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

function Monitor({ data }: { data: State }) {
  const live = data.live!,
    last = data.days.at(-1)!;
  const realtime = last.day !== live.closed;
  const pending = data.history.filter((r) => !r.day).length;
  const filled = data.history.filter((r) => r.day === live.today && r.price).length;
  const [query, setQuery] = useState(""),
    [tab, setTab] = useState(0),
    [page, setPage] = useState(0);
  const [sort, setSort] = useState(0);
  const [chart, openChart] = useState(() => {
    const code = new URLSearchParams(location.search).get("chart") ?? "";
    return live.codes.includes(code) ? code : "";
  });
  const held = Array.from(
    new Set(Object.values(last.accounts).flatMap((a) => Object.keys(a.positions))),
  );
  const groups = [live.codes, live.watch.GPT, live.watch.DeepSeek, held];
  const key = query.trim().toUpperCase();
  const selected = groups[tab].filter(
    (c) => c.includes(key) || data.stocks[c]?.toUpperCase().includes(key),
  );
  if (sort)
    selected.sort((a, b) => {
      const x = live.quotes[a],
        y = live.quotes[b];
      if (!x || !y) return Number(!!y) - Number(!!x);
      return sort * (x.close / x.prev - y.close / y.prev);
    });
  const pages = Math.max(1, Math.ceil(selected.length / 10)),
    index = Math.min(page, pages - 1);
  const shown = selected.slice(index * 10, index * 10 + 10);
  const valid = live.codes.filter((c) => live.quotes[c]).length;
  return (
    <section className="panel board monitor">
      {chart && (
        <Candles
          code={chart}
          name={data.stocks[chart]}
          onClose={() => openChart("")}
          features={live.factors?.[chart]}
          stamp={live.last}
        />
      )}
      <div className="row">
        <h2>
          <Radio />
          行情监控
        </h2>
        <span className="muted">
          {live.source} · {realtime ? "分钟快照" : last.day + " 收盘"}
        </span>
      </div>
      <FastStatus data={data} />
      {live.pool_error && <p className="up liveNote">{live.pool_error}</p>}
      {!!live.paused?.length && (
        <p className="up liveNote">
          累计成交量异常，本分钟暂停相关股票交易 · {live.paused.join("、")}
        </p>
      )}
      <div className="liveStats">
        <div>
          下次采集<b>{live.next ? live.next.slice(5, 16).replace("T", " ") : "等待交易日历"}</b>
        </div>
        <div>
          最近分钟采集<b>{live.last ? live.last.slice(5, 19).replace("T", " ") : "暂无"}</b>
        </div>
        <div>
          今日采集<b>{live.count} 次</b>
        </div>
        <div>
          待撮合<b>{pending} 笔</b>
        </div>
        <div>
          今日成交<b>{filled} 笔</b>
        </div>
      </div>
      <div className="poolTools">
        <div className="segments">
          {["沪深300", "GPT 关注", "DeepSeek 关注", "持仓"].map((name, i) => (
            <button
              key={name}
              className={tab === i ? "sel" : ""}
              onClick={() => {
                setTab(i);
                setPage(0);
                setSort(0);
                setQuery("");
              }}
            >
              {name} <span>{groups[i].length}</span>
            </button>
          ))}
        </div>
        <label>
          <Search size={16} />
          <input
            type="search"
            placeholder="搜索名称或代码"
            aria-label="搜索名称或代码"
            value={query}
            onChange={(e) => {
              setPage(0);
              setQuery(e.target.value);
            }}
          />
        </label>
      </div>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>代码 · K 线</th>
              <th>股票</th>
              <th>{realtime ? "最新价" : "收盘价"}</th>
              <th>
                <button
                  onClick={() => {
                    setSort(sort === 0 ? -1 : sort === -1 ? 1 : 0);
                    setPage(0);
                  }}
                >
                  涨跌幅 {sort === 0 ? "↕" : sort === -1 ? "↓" : "↑"}
                </button>
              </th>
              <th>昨收</th>
              <th>报价时间</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((code) => {
              const q = live.quotes[code];
              const link = (
                <button
                  className="kLink"
                  aria-label={code + " K线"}
                  onClick={() => openChart(code)}
                >
                  {code}
                  <CandlestickChart size={15} />
                </button>
              );
              if (!q)
                return (
                  <tr key={code}>
                    <td>{link}</td>
                    <td>{data.stocks[code]}</td>
                    <td colSpan={4}>暂无有效报价</td>
                  </tr>
                );
              const move = 100 * (q.close / q.prev - 1);
              return (
                <tr key={code}>
                  <td>{link}</td>
                  <td>
                    {data.stocks[code]}
                    {q.st ? " · ST" : q.halted ? " · 停牌" : ""}
                  </td>
                  <td>{money(q.close)}</td>
                  <td className={tone(move)}>{pct(move)}</td>
                  <td>{money(q.prev)}</td>
                  <td>{realtime && q.time ? q.time.slice(11, 19) : "日线收盘"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!shown.length && (
          <div className="empty">
            {key ? (
              <>
                当前列表未找到匹配的股票 ·{" "}
                <a
                  className="kLink"
                  href={"?page=sentiment&scope=all&stock=" + encodeURIComponent(key) + "#live"}
                >
                  在全 A 查 K 线
                </a>
              </>
            ) : tab === 3 ? (
              "两个账户当前均为空仓"
            ) : (
              "等待有效报价"
            )}
          </div>
        )}
      </div>
      <div className="poolPages">
        <span>
          共 {selected.length} 只 · 名单 {live.pool_date ?? "待同步"}
        </span>
        <div>
          <button aria-label="上一页" disabled={!index} onClick={() => setPage(index - 1)}>
            <ChevronLeft size={16} />
          </button>
          {index + 1} / {pages}
          <button
            aria-label="下一页"
            disabled={index === pages - 1}
            onClick={() => setPage(index + 1)}
          >
            <ChevronRight size={16} />
          </button>
        </div>
      </div>
      <div className="liveNote muted">
        成分股报价 {valid} / {live.codes.length} · 每个账户最多关注 30 只、持有 8 只。
        关注列表来自模型最近一次有效决策和当前持仓。基准截至 {live.closed} 收盘。
      </div>
    </section>
  );
}

export default function Overview({ data }: { data: State }) {
  const series = summarize(data),
    ranked = series
      .filter(
        (s) =>
          !data.live ||
          s.id === 2 ||
          data.live.ai.providers[s.id === 0 ? "GPT" : "DeepSeek"].enabled,
      )
      .sort((a, b) => b.total - a.total);
  const last = data.days.at(-1)!;
  return (
    <>
      <div className="cards">
        {series.map((s) => (
          <section className="panel card" key={s.id}>
            <div className="row">
              <h3>
                <Logo id={s.id} />
                {s.name}
              </h3>
              {s.id === 2 ? (
                <small className="badge">基准</small>
              ) : s === ranked[0] && s.total > ranked[1].total ? (
                <small className="badge lead">
                  <Crown size={14} fill="currentColor" />
                  领先
                </small>
              ) : null}
            </div>
            <div className="amount">
              {s.id === 2 ? money(last.level * 100) : "¥" + money(s.total)}
              {s.id === 2 && <small>点</small>}
            </div>
            <div className="gain">
              <b className={tone(s.gain)}>
                {s.gain >= 0 ? <ArrowUpRight /> : <ArrowDownRight />}
                {pct(s.gain)}
              </b>
              累计收益
            </div>
            {data.live && (
              <div className="muted liveLabel">
                {
                  [
                    data.live.ai.providers.GPT.enabled
                      ? data.live.ai.providers.GPT.model
                      : "自动决策已暂停",
                    data.live.ai.providers.DeepSeek.model,
                    last.benchmark_day
                      ? "沿用 " + last.benchmark_day + " 收盘 · H00300"
                      : "收盘基准 · H00300",
                  ][s.id]
                }
              </div>
            )}
            {s.values.length > 1 && <Spark s={s} />}
          </section>
        ))}
      </div>
      {last.benchmark_day && (
        <p className="muted">
          当前为模拟估值，H00300 沿用 {last.benchmark_day} 收盘值。当日超额收益待同日结算。
        </p>
      )}
      {last.risk?.DeepSeek && (
        <div className="riskBrief">
          <b>DeepSeek · 组合风险</b>
          <span>总仓位 {pct(last.risk.DeepSeek.invested_pct).replace("+", "")}</span>
          <span>当日收益 {pct(last.risk.DeepSeek.gain_pct)}</span>
          {last.risk_samples !== 0 && <span>日内最大回撤 {pct(last.risk.DeepSeek.worst_pct)}</span>}
          <span>{last.risk.DeepSeek.alerts.join(" · ") || "查看持仓明细了解行业分布"}</span>
          {last.actions?.DeepSeek?.length ? (
            <b>权益事项 {last.actions.DeepSeek.length} 条 · 见持仓明细</b>
          ) : null}
        </div>
      )}
      {data.live && <Monitor data={data} />}
      {data.days.length > 1 && <Chart series={series} dates={data.days.map((d) => d.day)} />}
      <section className="panel board">
        <div className="row">
          <h2>
            <Trophy />
            竞技排行榜
          </h2>
          <span className="muted">按累计收益率排名</span>
        </div>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>排名</th>
                <th>参赛账户</th>
                <th>净值</th>
                <th>累计收益率</th>
                <th>超额收益</th>
                <th>最大回撤</th>
                <th title="盈利卖单数占全部卖出成交单数的比例">
                  胜率 <Info size={13} />
                </th>
                <th>成交笔数</th>
              </tr>
            </thead>
            <tbody>
              {ranked.map((s, i) => (
                <tr key={s.id}>
                  <td>
                    <b className={"rank r" + i}>
                      {ranked.findIndex((r) => r.total === s.total) + 1}
                    </b>
                  </td>
                  <td>
                    <h3>
                      <Logo id={s.id} />
                      {s.name}
                    </h3>
                  </td>
                  <td>{(s.total / 1e7).toFixed(4)}</td>
                  <td className={tone(s.gain)}>{pct(s.gain)}</td>
                  <td className={tone(s.gain - series[2].gain)}>
                    {s.id === 2
                      ? "—"
                      : last.benchmark_day
                        ? "待结算"
                        : pct(s.gain - series[2].gain)}
                  </td>
                  <td className={tone(s.draw)}>{pct(s.draw)}</td>
                  <td>{s.win}</td>
                  <td>{s.id === 2 ? "—" : s.count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
