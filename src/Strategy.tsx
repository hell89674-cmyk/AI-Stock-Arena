import { livePath } from "./data";
import { useEffect, useState } from "react";
import { api, money, pct, stamp, tone } from "./data";
import { RefreshCw } from "lucide-react";
import HoldingPlans, { type Cycle } from "./HoldingPlans";
import "./strategy.css";

const windows = { "30m": "30 分钟", "1d": "1 日", "3d": "3 日", "5d": "5 日", "20d": "20 日" };
type WindowKey = keyof typeof windows;
type Evaluation = {
  end: string | null;
  state: string;
  direction_pct?: number;
  close?: number;
  seen?: string;
};
type Stats = { n: number; mean_pct: number | null; win_pct: number | null };
type Sample = { id: string; pct: number; end: string; seen: string };
type Evidence = Stats & { days: number; samples: Sample[] };
type Lesson = {
  conditions: { intent: string; window: WindowKey; phase?: string; industry?: string };
  version: number;
  source: string;
  created: string;
  checked: string | null;
  train: Evidence;
  validation: (Evidence & { passed: boolean }) | null;
};
type Plan = { horizon: string; stop_loss: string; take_profit: string; intraday: string };
type Event = {
  id: string;
  day: string;
  symbol: string;
  seen: string;
  decided: string;
  authorized?: string;
  reason: string;
  deviation?: string;
  strategy?: Plan;
  intent: string;
  price?: number;
  qty: number;
  requested: number;
  fees: number;
  pnl?: number | null;
  error?: string;
  phase?: string;
  industry?: string;
  feedback?: Record<WindowKey, Evaluation>;
};
type Action = {
  ref: string;
  time: string;
  symbol: string;
  intent?: string;
  kind: string;
  reason: string;
  deviation?: string;
  summary: string;
  strategy?: Plan;
  stop?: number;
  take?: number;
  quantity: number;
};
type Group = {
  intent: string;
  count: number;
  realized: number | null;
  fees: number;
  windows: Record<WindowKey, Stats>;
};
type Performance = {
  start?: string;
  end?: string;
  gain_pct: number;
  net: number;
  benchmark_pct: number;
  excess_pct: number;
  drawdown_pct: number;
  turnover_pct: number;
  fills: number;
  fees: number;
  realized: number;
  sales: number;
  wins: number;
  t: { paired: number; net: number | null; unpaired: number };
  groups?: Group[];
  sessions: number;
  calls: number;
  unmetered: number;
  api_yuan: number;
};
type Dashboard = {
  asof: string;
  performance: Performance;
  records: Event[];
  lessons: Lesson[];
  plans: Action[];
  cycles?: Cycle[];
};
const cash = (n?: number | null) => (n == null ? "—" : "¥" + money(n));
const rate = (v?: number | null) =>
  v == null ? (
    "—"
  ) : (
    <span className={tone(v)}>
      {v !== 0 && Math.abs(v) < 0.01 ? (v > 0 ? "+" : "") + v.toFixed(4) + "%" : pct(v)}
    </span>
  );
function PlanText({ item }: { item?: Plan }) {
  return item ? (
    <p>
      持有期 {item.horizon}　·　止盈 {item.take_profit}　·　止损 {item.stop_loss}　·　做 T{" "}
      {item.intraday}
    </p>
  ) : null;
}
function EvidenceList({
  text,
  evidence,
  onChoose,
}: {
  text: string;
  evidence: Evidence;
  onChoose: (id: string) => void;
}) {
  return (
    <div className="caseList">
      <strong>
        {text} · {evidence.n} 笔 / {evidence.days} 天 · 均值 {rate(evidence.mean_pct)}
      </strong>
      {evidence.samples.map((x) => (
        <button key={x.id} onClick={() => onChoose(x.id)}>
          {x.id.split("/")[1]} · {stamp(x.id).slice(5)} → {x.end.slice(5)}　{rate(x.pct)}
        </button>
      ))}
    </div>
  );
}
export default function Strategy({ stocks }: { stocks: Record<string, string> }) {
  const [data, load] = useState<Dashboard>(),
    [error, fail] = useState(""),
    [version, reload] = useState(0);
  const [windowKey, chooseWindow] = useState<WindowKey>("30m"),
    [filter, choose] = useState(""),
    [symbol, select] = useState(""),
    [focus, pick] = useState("");
  useEffect(() => {
    let active = true;
    async function read() {
      try {
        const d = await api(livePath("live/strategy"));
        if (active) {
          load(d);
          fail("");
        }
      } catch (e) {
        if (active) fail((e as Error).message);
      }
    }
    read();
    const timer = setInterval(read, 60000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [version]);
  if (!data)
    return (
      <section className="panel">
        {error || "正在读取策略记录…"}{" "}
        <button className="btn" onClick={() => reload(version + 1)}>
          重新读取
        </button>
      </section>
    );
  const p = data.performance,
    records = [...data.records].reverse();
  const items = records.filter(
    (x) => (!filter || x.intent === filter) && (!symbol || x.symbol === symbol),
  );
  const selected = items.find((x) => x.id === focus) ?? items[0];
  const similar =
    selected?.industry && selected.phase
      ? records.filter(
          (x) =>
            x.qty &&
            x.seen < selected.decided &&
            x.intent === selected.intent &&
            x.phase === selected.phase &&
            x.industry === selected.industry,
        )
      : [];
  const timeline = data.plans.filter((x) => x.symbol === (selected?.symbol || symbol));
  const windowsList = Object.entries(windows) as [WindowKey, string][];
  function locate(id: string) {
    choose("");
    select("");
    pick(id);
    requestAnimationFrame(() =>
      document.getElementById("evaluation")?.scrollIntoView({ block: "start" }),
    );
  }
  const options = Array.from(
    new Set([...records.map((x) => x.symbol), ...data.plans.map((x) => x.symbol)]),
  ).sort();
  return (
    <div className="strategyPage">
      <section className="panel">
        <div className="strategyHeader">
          <h2>DeepSeek · 结算表现</h2>
          <span>
            {p.sessions ? p.start + " 至 " + p.end + " · " + p.sessions + " 个交易日" : "等待结算"}
          </span>
          <button className="btn" onClick={() => reload(version + 1)}>
            <RefreshCw />
            刷新
          </button>
        </div>
        {error && <p className="up">{error}</p>}
        {p.sessions > 0 && (
          <>
            <div className="strategyStats">
              <div>
                扣费收益<b>{rate(p.gain_pct)}</b>
                {cash(p.net)}
              </div>
              <div>
                超额收益<b>{rate(p.excess_pct)}</b>沪深 300 全收益 {rate(p.benchmark_pct)}
              </div>
              <div>
                日结最大回撤<b>{rate(p.drawdown_pct)}</b>双边换手 {p.turnover_pct.toFixed(2)}%
              </div>
              <div>
                卖出胜率<b>{p.sales ? ((100 * p.wins) / p.sales).toFixed(1) + "%" : "—"}</b>盈利{" "}
                {p.wins} / 卖出 {p.sales} 笔
              </div>
              <div>
                做 T 净收益<b>{cash(p.t.net)}</b>已配对 {p.t.paired} 股 · 未配对 {p.t.unpaired} 股
              </div>
            </div>
            <p>
              共成交 {p.fills} 笔　·　交易费用 {cash(p.fees)}　·　已实现盈亏 {cash(p.realized)}
            </p>
          </>
        )}
        <p className="muted">
          截至 {stamp(data.asof)}，模型费用估算 ¥{p.api_yuan.toFixed(2)}，共 {p.calls} 次调用，其中{" "}
          {p.unmetered} 次未计量。费用单列，不扣模拟资金。
        </p>
      </section>
      {data.cycles && <HoldingPlans cycles={data.cycles} stocks={stocks} />}
      <section className="panel">
        <div className="strategyHeader">
          <h2>交易意图归因</h2>
          <select
            value={windowKey}
            aria-label="评价窗口"
            onChange={(e) => chooseWindow(e.target.value as WindowKey)}
          >
            {windowsList.map(([k, label]) => (
              <option value={k} key={k}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <p>
          正值表示买后上涨或卖后下跌。按成交价与目标时刻的不复权收盘价计算，不含假设平仓成本。缺失与未到期样本不参与均值。
        </p>
        <div className="strategyTable">
          <table>
            <thead>
              <tr>
                {["意图", "成交", "已评价", "方向均值", "方向胜率", "费用", "已实现盈亏"].map(
                  (t) => (
                    <th key={t}>{t}</th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {p.groups?.map((g) => {
                const s = g.windows[windowKey];
                return (
                  <tr key={g.intent}>
                    <td>
                      <button
                        onClick={() => {
                          choose(g.intent);
                          select("");
                          pick("");
                          document.getElementById("evaluation")?.scrollIntoView();
                        }}
                      >
                        {g.intent}
                      </button>
                    </td>
                    <td>{g.count}</td>
                    <td>{s.n}</td>
                    <td>{rate(s.mean_pct)}</td>
                    <td>{s.win_pct == null ? "—" : s.win_pct.toFixed(1) + "%"}</td>
                    <td>{cash(g.fees)}</td>
                    <td>{cash(g.realized)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {!p.groups?.length && <p>等待首笔已结算成交。</p>}
      </section>
      <section className="panel" id="evaluation">
        <div className="strategyHeader">
          <h2>成交评价与计划</h2>
          <select
            aria-label="交易意图"
            value={filter}
            onChange={(e) => {
              choose(e.target.value);
              pick("");
            }}
          >
            <option value="">全部意图</option>
            {Array.from(new Set(records.map((x) => x.intent))).map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
          <select
            aria-label="查看股票"
            value={symbol}
            onChange={(e) => {
              select(e.target.value);
              pick("");
            }}
          >
            <option value="">全部股票</option>
            {options.map((x) => (
              <option key={x} value={x}>
                {stocks[x]} {x}
              </option>
            ))}
          </select>
          <span>{items.length} 条结果</span>
        </div>
        <div className="strategyCases">
          <div className="caseList">
            {items.map((x) => (
              <button
                key={x.id}
                aria-pressed={x === selected}
                ref={(el) => {
                  if (el && focus === x.id && el.parentElement)
                    el.parentElement.scrollTop = el.offsetTop;
                }}
                onClick={() => pick(x.id)}
              >
                <b>
                  {stocks[x.symbol] || x.symbol} · {x.intent}
                </b>
                <span>{x.qty ? x.qty + " 股" : "未成交"}</span>
                <small>
                  {stamp(x.seen).slice(5)}　{x.symbol}
                </small>
              </button>
            ))}
          </div>
          <div className="caseBody">
            {selected ? (
              <>
                <h3>
                  {stocks[selected.symbol]} {selected.symbol} · {selected.intent}
                </h3>
                <p>
                  {selected.industry || "行业未记录"}　·　情绪 {selected.phase || "未记录"}　·　决策{" "}
                  {stamp(selected.decided)}
                </p>
                <p>
                  {selected.authorized && "原授权 " + stamp(selected.authorized) + " · "}
                  {selected.reason} {selected.deviation && " · 偏离原因 " + selected.deviation}
                </p>
                <PlanText item={selected.strategy} />
                {selected.qty ? (
                  <>
                    <p>
                      成交 {stamp(selected.seen)}　·　{selected.qty}/{selected.requested} 股 ×{" "}
                      {cash(selected.price)}　·　费用 {cash(selected.fees)}　·　已实现{" "}
                      {cash(selected.pnl)}
                    </p>
                    <div className="strategyTable">
                      <table>
                        <thead>
                          <tr>
                            <th>窗口</th>
                            <th>目标时点</th>
                            <th>价格</th>
                            <th>方向变化</th>
                          </tr>
                        </thead>
                        <tbody>
                          {windowsList.map(([k, label]) => {
                            const point = selected.feedback![k];
                            return (
                              <tr key={k}>
                                <td>{label}</td>
                                <td title={point.seen ? "本地收到 " + stamp(point.seen) : ""}>
                                  {point.end?.slice(5) ?? "—"}
                                </td>
                                <td>{cash(point.close)}</td>
                                <td>
                                  {point.direction_pct == null
                                    ? point.state
                                    : rate(point.direction_pct)}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </>
                ) : (
                  <p>{selected.error ?? "未成交"}，不计入方向统计。</p>
                )}
              </>
            ) : (
              <p>暂无匹配的交易结果。</p>
            )}
            {selected && selected.industry && selected.phase && (
              <details key={selected.id}>
                <summary>此前同阶段、同行业、同意图的成交 · {similar.length} 笔</summary>
                <p>仅显示在该次决策前已经收到的 {windows[windowKey]} 评价。</p>
                <div className="caseList">
                  {similar.map((x) => {
                    const point = x.feedback![windowKey];
                    return (
                      <button key={x.id} onClick={() => locate(x.id)}>
                        {stamp(x.seen)} · {stocks[x.symbol] || x.symbol}{" "}
                        {point.seen && point.seen <= selected.decided
                          ? rate(point.direction_pct)
                          : "当时无结果"}
                      </button>
                    );
                  })}
                </div>
              </details>
            )}
            {timeline.length > 0 && (
              <details>
                <summary>历次委托和条件申请 · {timeline.length} 条</summary>
                {timeline.map((x, i) => (
                  <article key={i}>
                    <b>
                      {stamp(x.time)} ·{" "}
                      {x.kind === "exits" ? (x.quantity ? "申请授权" : "申请撤销") : x.intent} ·{" "}
                      {x.quantity} 股
                    </b>
                    <p>{x.reason}</p>
                    {x.deviation && <p>偏离原计划原因 · {x.deviation}</p>}
                    <PlanText item={x.strategy} />
                    {x.kind === "exits" && (
                      <p>
                        止盈 {cash(x.take)} · 止损 {cash(x.stop)}
                      </p>
                    )}
                    <small>{x.summary}</small>
                  </article>
                ))}
              </details>
            )}
          </div>
        </div>
      </section>
      <section className="panel">
        <h2>策略经验库</h2>
        <p>
          至少 3 笔、跨 2 个交易日形成候选。只用保存后新交易日的样本验证，至少 5 笔、跨 3
          日，均值同向且同向占比达到 60% 才供后续决策参考。样本有限，不能据此确定策略有效。
        </p>
        {data.lessons.length === 0 && <p className="muted">尚无满足条件的候选经验。</p>}
        {data.lessons.map((x) => (
          <details key={JSON.stringify(x.conditions) + x.version}>
            <summary>
              {x.conditions.intent} · {windows[x.conditions.window]} {x.conditions.phase}{" "}
              {x.conditions.industry}　v{x.version}　
              {!x.validation ? "待验证" : x.validation.passed ? "已通过" : "未通过"}　·　{x.train.n}{" "}
              笔　{rate(x.train.mean_pct)}
            </summary>
            <p>
              {x.source} · 保存于 {stamp(x.created)} {x.checked && "· 验证于 " + stamp(x.checked)}
            </p>
            <div className="evidence">
              <EvidenceList text="候选样本" evidence={x.train} onChoose={locate} />
              {x.validation && (
                <EvidenceList text="后续样本" evidence={x.validation} onChoose={locate} />
              )}
            </div>
          </details>
        ))}
      </section>
    </div>
  );
}
