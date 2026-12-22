import Strategy from "./Strategy";
import { DailyCosts } from "./Models";
import { useState } from "react";
import { BookOpenCheck, Clock3 } from "lucide-react";
import { State, money, pct, tone, stamp } from "./data";

export type DailyReview = {
  day: string;
  created: string;
  status: string;
  stats: {
    equity: number;
    cash: number;
    pnl: number;
    gain: number;
    benchmark: number;
    excess: number;
    fees: number;
    partial?: number;
    automatic?: number;
    slippage?: number;
    actions?: string[];
    realized: number;
    buys: number;
    sales: number;
    rejected: number;
    decisions: number;
    holds: number;
    failures: number;
    intents: Record<string, number>;
    positions: Record<string, { qty: number; cost: number; close: number }>;
  };
  analysis: { summary: string; execution: string; risk: string; next_session: string } | null;
};

const fields = [
  ["summary", "当日表现"],
  ["execution", "交易与计划执行"],
  ["risk", "风险与改进"],
  ["next_session", "次日关注"],
] as const;
export default function Review({ data }: { data: State }) {
  const [analysis, setAnalysis] = useState(
    () => new URLSearchParams(location.search).get("page") === "strategy",
  );
  return (
    <>
      <div className="strategyNav">
        {["每日复盘", "策略分析"].map((label, i) => (
          <button
            className={analysis === !!i ? "btn primary" : "btn"}
            key={label}
            aria-pressed={analysis === !!i}
            onClick={() => {
              const url = new URL(location.href);
              url.searchParams.set("page", i ? "strategy" : "review");
              url.hash = "live";
              history.replaceState(null, "", url);
              setAnalysis(!!i);
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {analysis ? <Strategy stocks={data.stocks} /> : <DailyReviewPanel data={data} />}
    </>
  );
}

function DailyReviewPanel({ data }: { data: State }) {
  const live = data.live!,
    reviews = live.reviews;
  const [date, select] = useState("");
  const report = reviews.find((r) => r.day === date) ?? reviews[0];
  if (!report)
    return (
      <section className="panel reviewWait">
        <BookOpenCheck size={36} />
        <h2>等待首个交易日结算</h2>
        <p>交易日 18:00 后，收盘行情和沪深 300 全收益指数到齐时自动生成复盘。</p>
        <div className="muted">最近结算日 {live.closed ?? "待同步"} · 建账基准日不生成复盘</div>
      </section>
    );
  const s = report.stats,
    holdings = Object.entries(s.positions);
  return (
    <div className="review">
      <section className="panel">
        <div className="row">
          <h2>
            <BookOpenCheck size={20} /> DeepSeek · 收盘复盘
          </h2>
          <select aria-label="复盘日期" value={report.day} onChange={(e) => select(e.target.value)}>
            {reviews.map((r) => (
              <option key={r.day}>{r.day}</option>
            ))}
          </select>
        </div>
        <div className="stats">
          <div>
            当日盈亏<strong className={tone(s.pnl)}>¥{money(s.pnl)}</strong>
          </div>
          <div>
            账户收益率<strong className={tone(s.gain)}>{pct(s.gain)}</strong>
          </div>
          <div>
            沪深 300 全收益<strong className={tone(s.benchmark)}>{pct(s.benchmark)}</strong>
          </div>
          <div>
            超额收益<strong className={tone(s.excess)}>{pct(s.excess)}</strong>
          </div>
        </div>
        <div className="reviewLine">
          <span>收盘资产 ¥{money(s.equity)}</span>
          <span>可用现金 ¥{money(s.cash)}</span>
          <span>已实现盈亏 ¥{money(s.realized)}</span>
          <span>交易费用 ¥{money(s.fees)}</span>
          {s.partial != null && (
            <span>
              部分成交 {s.partial} 笔 · 成交价已含滑点 ¥{money(s.slippage ?? 0)}
            </span>
          )}
          {s.actions?.map((v, i) => (
            <span key={i}>{v}</span>
          ))}
        </div>
      </section>
      <section className="panel">
        <h2>执行记录</h2>
        <p>
          {s.automatic != null && <>条件成交 {s.automatic} 笔　</>}有效决策 {s.decisions} 次　观望{" "}
          {s.holds} 次　调用异常 {s.failures} 次　买入 {s.buys} 笔　卖出 {s.sales} 笔　未成交{" "}
          {s.rejected} 笔
        </p>
        <div className="reviewLine">
          {Object.entries(s.intents).map(([name, n]) => (
            <span key={name}>
              {name} {n} 笔
            </span>
          ))}
        </div>
        {holdings.length > 0 ? (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {["收盘持仓", "股数", "市值", "浮动盈亏"].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {holdings.map(([code, p]) => (
                  <tr key={code}>
                    <td>
                      {data.stocks[code]} <span>{code}</span>
                    </td>
                    <td>{p.qty}</td>
                    <td>{money(p.qty * p.close)}</td>
                    <td className={tone(p.qty * p.close - p.cost)}>
                      {money(p.qty * p.close - p.cost)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">收盘空仓</p>
        )}
      </section>
      {report.analysis && (
        <div className="reviewGrid">
          {fields.map(([key, label]) => (
            <section key={key} className="panel">
              <h2>{label}</h2>
              <p>{report.analysis![key]}</p>
            </section>
          ))}
        </div>
      )}
      <DailyCosts ai={live.ai} day={report.day} />
      <div className="muted reviewInfo">
        <Clock3 size={15} />
        {stamp(report.created)} · {report.status}
        {report.analysis && " · 次日关注仅作参考，不自动下单"}
      </div>
    </div>
  );
}
