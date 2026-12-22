import { useEffect, useRef, useState } from "react";
import { CandlestickChart, X } from "lucide-react";
import { api, money, pct } from "./data";
import "./candles.css";

type Value = number | null;
type Candle = {
  end: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  ma5: Value;
  ma10: Value;
  ma20: Value;
  ma60: Value;
  boll: number[] | null;
  macd: number[] | null;
  rsi: Value;
  kdj: number[] | null;
  atr: Value;
};
type ChartData = { source: string; bars: Candle[]; notice?: string | null };
const periods = [
  ["1", "1分"],
  ["5", "5分"],
  ["15", "15分"],
  ["30", "30分"],
  ["60", "60分"],
  ["day", "日线"],
  ["week", "周线"],
];
const lines = [
  ["ma5", "#dc880f"],
  ["ma10", "#6854e4"],
  ["ma20", "#168ac8"],
  ["ma60", "#bc489c"],
] as const;
const price = (n: Value) => (n === null ? "—" : money(n));
const fmt = (n: Value) => (n === null ? "—" : n.toFixed(2));
const volume = (n: number) => (n >= 10000 ? (n / 10000).toFixed(2) + "万股" : n + "股");

function Graph({ bars, period }: { bars: Candle[]; period: string }) {
  const [cursor, hover] = useState<number | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const [width, resize] = useState(820);
  useEffect(() => {
    const observer = new ResizeObserver(([e]) => resize(e.contentRect.width));
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, []);
  const n = Math.min(bars.length, width < 540 ? 42 : 96);
  const rows = bars.slice(-n);
  const active = Math.min(cursor ?? n - 1, n - 1);
  const b = rows[active];
  const range = rows.flatMap((r) => [r.high, r.low, ...lines.map(([key]) => r[key] ?? r.close)]);
  const top = Math.max(...range),
    bottom = Math.min(...range);
  const maxVol = Math.max(1, ...rows.map((v) => v.volume));
  const plot = Math.max(width - 59, 100);
  const step = plot / n;
  const x = (i: number) => (i + 0.5) * step;
  const y = (p: number) => 14 + (204 * (top - p)) / Math.max(1, top - bottom);
  const label = (r: Candle) =>
    period === "day" || period === "week"
      ? r.end.slice(2, 10)
      : rows[0].end.slice(0, 10) === rows.at(-1)!.end.slice(0, 10)
        ? r.end.slice(11)
        : r.end.slice(5);
  const ticks = width < 540 ? 2 : 4;
  return (
    <div className="kGraph" ref={container}>
      <div className="kRead">
        <strong>{b.end}</strong>
        <span>开 {price(b.open)}</span>
        <span>高 {price(b.high)}</span>
        <span>低 {price(b.low)}</span>
        <span>收 {price(b.close)}</span>
        <span>量 {volume(b.volume)}</span>
      </div>
      <div className="kLines">
        {lines.map(([key, color]) => (
          <span key={key} style={{ color }}>
            {key.toUpperCase()} {price(b[key])}
          </span>
        ))}
      </div>
      <svg
        viewBox={`0 0 ${width} 326`}
        role="img"
        aria-label="价格、均线和成交量，左右方向键查看每根K线"
        tabIndex={0}
        onPointerMove={(e) =>
          hover(
            Math.max(
              0,
              Math.min(
                n - 1,
                Math.floor((e.clientX - e.currentTarget.getBoundingClientRect().left) / step),
              ),
            ),
          )
        }
        onPointerLeave={() => hover(null)}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
            e.preventDefault();
            hover(Math.max(0, Math.min(n - 1, active + (e.key === "ArrowLeft" ? -1 : 1))));
          }
        }}
      >
        {[0, 1, 2, 3, 4].map((i) => (
          <g key={i}>
            <line x1={0} x2={plot} y1={14 + i * 51} y2={14 + i * 51} stroke="#e8ecf4" />
            <text x={width - 1} textAnchor="end" y={18 + i * 51}>
              {price(top - (i * (top - bottom)) / 4)}
            </text>
          </g>
        ))}
        <text x={0} y={240}>
          成交量
        </text>
        <line x1={0} x2={plot} y1={300} y2={300} stroke="#e8ecf4" />
        {rows.map((r, i) => {
          const color = r.close >= r.open ? "#e84358" : "#0b9e7c",
            w = Math.min(step * 0.7, 14),
            h = (r.volume / maxVol) * 55;
          return (
            <g key={r.end} fill={color}>
              <line x1={x(i)} x2={x(i)} y1={y(r.high)} y2={y(r.low)} stroke={color} />
              <rect
                x={x(i) - w / 2}
                width={w}
                y={y(Math.max(r.open, r.close))}
                height={Math.max(1.2, Math.abs(y(r.close) - y(r.open)))}
              />
              <rect x={x(i) - w / 2} width={w} y={300 - h} height={h} opacity={0.72} />
            </g>
          );
        })}
        {lines.map(([key, color]) => (
          <polyline
            key={key}
            fill="none"
            stroke={color}
            strokeWidth={1.35}
            points={rows.map((r, i) => (r[key] === null ? "" : x(i) + "," + y(r[key]!))).join(" ")}
          />
        ))}
        <line
          x1={x(active)}
          x2={x(active)}
          y1="6"
          y2="300"
          stroke="#65718d"
          strokeDasharray="3 4"
        />
        {Array.from({ length: Math.min(ticks, n) }, (_, i) => {
          const j = Math.round((i * (n - 1)) / Math.max(1, Math.min(ticks, n) - 1));
          return (
            <text
              x={j === 0 ? 0 : j === n - 1 ? plot : x(j)}
              y="319"
              key={i}
              textAnchor={j === 0 ? "start" : j === n - 1 ? "end" : "middle"}
            >
              {label(rows[j])}
            </text>
          );
        })}
      </svg>
      <div className="kMetrics">
        <div>
          RSI 14<b>{fmt(b.rsi)}</b>
        </div>
        <div>
          ATR 14 · 元<b>{b.atr === null ? "—" : (b.atr / 100).toFixed(3)}</b>
        </div>
        <div>
          MACD 柱 · 分<b>{fmt(b.macd?.[2] ?? null)}</b>
        </div>
        <div>
          K / D / J<b>{b.kdj?.map(fmt).join(" / ") ?? "—"}</b>
        </div>
        <div>
          布林上轨 / 下轨<b>{b.boll?.map(price).join(" / ") ?? "—"}</b>
        </div>
      </div>
    </div>
  );
}

function Series({ code, period }: { code: string; period: string }) {
  const [data, set] = useState<ChartData>();
  const [error, fail] = useState(false);
  useEffect(() => {
    let live = true;
    async function refresh() {
      try {
        const chart = await api("live/bars/" + code + "?period=" + period);
        if (live) {
          set(chart);
          fail(false);
        }
      } catch {
        if (live) fail(true);
      }
    }
    refresh();
    const timer = setInterval(refresh, 30000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [code, period]);
  if (error && !data?.bars.length) return <div className="empty">读取 K 线失败，稍后自动重试</div>;
  if (!data) return <div className="empty">正在加载 K 线…</div>;
  if (!data.bars.length)
    return <div className="empty">{data.notice ?? "暂无该周期的完整 K 线"}，稍后自动刷新</div>;
  return (
    <>
      {(error || data.notice) && (
        <p className="kNotice" role="status">
          {data.notice ?? "刷新失败"}，以下为历史缓存，稍后自动刷新
        </p>
      )}
      <Graph bars={data.bars} period={period} />
      <div className="kSource">
        {data.source} · 最新完整 K 线 {data.bars.at(-1)!.end} ·{" "}
        {period === "week" ? "仅显示已结束的自然周" : "北京时间"} · 样本不足显示 —
      </div>
    </>
  );
}

export default function Candles({
  code,
  name,
  onClose,
  features,
  observation,
  stamp,
}: {
  code: string;
  name: string;
  onClose: () => void;
  features?: Value[];
  observation?: boolean;
  stamp: string | null;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [period, select] = useState("5");
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className="kDialog"
      aria-label="K 线分析"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) ref.current.close();
      }}
    >
      <article>
        <div className="kTitle">
          <h2>
            <CandlestickChart />
            {name || code}{" "}
            <small>
              {name && name !== code && code}
              {observation && " · 仅观察"}
            </small>
          </h2>
          <button onClick={() => ref.current?.close()} aria-label="关闭K线">
            <X size={20} />
          </button>
        </div>
        <div className="segments">
          {periods.map(([id, label]) => (
            <button
              key={id}
              className={period === id ? "sel" : ""}
              aria-pressed={period === id}
              onClick={() => select(id)}
            >
              {label}
            </button>
          ))}
        </div>
        <Series key={period} code={code} period={period} />
        {features && stamp && (
          <div className="kSummary">
            <strong>
              决策快照 · {stamp.slice(5, 16).replace("T", " ")} · 滞后 {features[0]} 交易分钟
            </strong>
            {["5 分涨跌", "15 分涨跌", "5 分量比", "偏离 VWAP", "偏离日 MA20"].map((title, i) => {
              const v = features[i + 1];
              return (
                <span key={title}>
                  {title} {v == null ? "—" : i === 2 ? (v / 100).toFixed(2) + "×" : pct(v / 100)}
                </span>
              );
            })}
          </div>
        )}
      </article>
    </dialog>
  );
}
