import { useState } from "react";
import { CalendarClock, History, ShieldCheck } from "lucide-react";
import { money, stamp } from "./data";

type Threshold = {
  price_lte?: number;
  price_gte?: number;
  volume_ratio_lte?: number;
  volume_ratio_gte?: number;
};
type Change = {
  time: string;
  kind: string;
  intent?: string;
  price?: number;
  qty: number;
  after: number;
  reason: string;
  deviation?: string;
  strategy?: {
    horizon: string;
    take_profit: string;
    stop_loss: string;
    intraday: string;
    review_at?: string;
    verify?: Threshold;
    invalidate?: Threshold;
  };
};
export type Cycle = {
  id: string;
  symbol: string;
  opened: string;
  closed: string | null;
  status: string;
  due?: boolean;
  verified?: boolean | null;
  invalidated?: boolean | null;
  qty: number;
  available?: number | null;
  authorized?: { quantity: number; stop?: number; take?: number } | null;
  price?: number | null;
  volume_ratio?: number | null;
  history: Change[];
  current: Change;
};

const price = (v?: number | null) => (v == null ? "—" : "¥" + money(v));
const time = (s: string) => stamp(s).slice(5);

function condition(rule?: Threshold) {
  if (!rule) return "待按文字复核";
  return [
    rule.price_gte != null && "股价 ≥ " + price(rule.price_gte),
    rule.price_lte != null && "股价 ≤ " + price(rule.price_lte),
    rule.volume_ratio_gte != null && "5 分钟量比 ≥ " + rule.volume_ratio_gte + " 倍",
    rule.volume_ratio_lte != null && "5 分钟量比 ≤ " + rule.volume_ratio_lte + " 倍",
  ]
    .filter(Boolean)
    .join(" 且 ");
}

function check(rule: Threshold | undefined, met?: boolean | null) {
  return rule && <small> · {met == null ? "数据不足" : met ? "已达成" : "未达成"}</small>;
}

export default function HoldingPlans({
  cycles,
  stocks,
}: {
  cycles: Cycle[];
  stocks: Record<string, string>;
}) {
  const [closed, setClosed] = useState(false);
  const [id, select] = useState("");
  const needsReview = (c: Cycle) => Boolean(c.invalidated || c.due || c.verified);
  const open = cycles
    .filter((c) => !c.closed)
    .sort((a, b) => Number(needsReview(b)) - Number(needsReview(a)));
  const items = closed
    ? cycles.filter((c) => c.closed).sort((a, b) => b.closed!.localeCompare(a.closed!))
    : open;
  const c = items.find((row) => row.id === id) ?? items[0];
  const strategy = c?.current.strategy;
  const auth = c?.authorized;
  const pending = open.filter(needsReview).length;
  return (
    <section className="panel holdingPlans">
      <div className="strategyHeader">
        <h2>
          <CalendarClock size={19} />
          持仓计划
        </h2>
        <span>触发复核 {pending} 个</span>
        <div className="cycleTabs">
          {[false, true].map((done) => (
            <button
              key={String(done)}
              aria-pressed={closed === done}
              onClick={() => {
                setClosed(done);
                select("");
              }}
            >
              {done ? "已清仓 " + (cycles.length - open.length) : "持仓中 " + open.length}
            </button>
          ))}
        </div>
      </div>
      {c ? (
        <div className="strategyCases">
          <select
            className="cyclePicker"
            aria-label="选择持仓周期"
            value={c.id}
            onChange={(e) => select(e.target.value)}
          >
            {items.map((row) => (
              <option key={row.id} value={row.id}>
                {stocks[row.symbol]} {row.symbol} ·{" "}
                {row.closed ? time(row.opened).slice(0, 11) + " 建仓" : row.status}
              </option>
            ))}
          </select>
          <div className="caseList" aria-label="持仓周期">
            {items.map((row) => (
              <button key={row.id} aria-pressed={row.id === c.id} onClick={() => select(row.id)}>
                <b>{stocks[row.symbol] || row.symbol}</b>
                <span className={row.due || row.invalidated ? "reviewDue" : ""}>{row.status}</span>
                <small>
                  {row.symbol} ·{" "}
                  {row.closed ? time(row.opened).slice(0, 11) + " 建仓" : row.qty + " 股"}
                </small>
              </button>
            ))}
          </div>
          <div className="caseBody" key={c.id}>
            <div className="strategyHeader">
              <h3>
                {stocks[c.symbol]} {c.symbol}
              </h3>
              <span>
                {time(c.opened)} 建仓{c.closed && " · " + time(c.closed) + " 清仓"}
              </span>
            </div>
            {!closed && (
              <div className="cycleMetrics">
                <div>
                  持仓 / 可卖
                  <b>
                    {c.qty} / {c.available ?? "—"} 股
                  </b>
                </div>
                <div>
                  参考价<b>{price(c.price)}</b>
                </div>
                <div>
                  5 分钟量比<b>{c.volume_ratio == null ? "—" : c.volume_ratio + " 倍"}</b>
                </div>
              </div>
            )}
            <p>
              <b>建仓依据</b>　{c.history[0].reason}
            </p>
            {c.current.time !== c.opened && (
              <p>
                <b>更新依据</b>　{c.current.reason}
              </p>
            )}
            {strategy ? (
              <>
                <small>计划原文 · {stamp(c.current.time)} 记录，文中「今日」指记录当天</small>
                <p>
                  <b>持有期</b>　{strategy.horizon}　·　<b>复核时间</b>　
                  {strategy.review_at ?? "未指定"}
                  {c.due && <strong className="reviewDue"> · 已到期</strong>}
                </p>
                <p>
                  <b>验证条件</b>　{condition(strategy.verify)}
                  {!closed && check(strategy.verify, c.verified)}
                </p>
                <p>
                  <b>失效条件</b>　{condition(strategy.invalidate)}
                  {!closed && check(strategy.invalidate, c.invalidated)}
                </p>
                <p>
                  <b>止盈</b>　{strategy.take_profit}　<b>止损</b>　{strategy.stop_loss}
                </p>
                <p>
                  <b>做 T</b>　{strategy.intraday}
                </p>
              </>
            ) : (
              <p>本次建仓没有可用的文字计划。</p>
            )}
            {!closed && (
              <div className="cycleAuth">
                <ShieldCheck size={16} />
                <b>自动卖出</b>
                {auth
                  ? auth.quantity + " 股 · 止损 " + price(auth.stop) + " · 止盈 " + price(auth.take)
                  : "暂无生效授权"}
              </div>
            )}
            <details>
              <summary>
                <History size={15} /> 周期记录 · {c.history.length} 条
              </summary>
              {c.history.map((x, i) => (
                <article key={i}>
                  <b>
                    {time(x.time)} · {x.kind}
                    {x.intent && x.intent !== x.kind && "（" + x.intent + "）"}
                  </b>
                  <p>
                    {x.price != null && price(x.price) + " × " + x.qty + " 股 · "}
                    {x.reason}
                  </p>
                  {x.deviation && <p>偏离原因　{x.deviation}</p>}
                  {x.strategy && (
                    <>
                      <p>
                        {x.strategy.horizon} · 止盈 {x.strategy.take_profit} · 止损{" "}
                        {x.strategy.stop_loss} · 做 T {x.strategy.intraday}
                      </p>
                      {x.strategy.review_at && <p>复核时间　{x.strategy.review_at}</p>}
                      {x.strategy.verify && <p>验证　{condition(x.strategy.verify)}</p>}
                      {x.strategy.invalidate && <p>失效　{condition(x.strategy.invalidate)}</p>}
                    </>
                  )}
                  <small>变更后持仓 {x.after} 股</small>
                </article>
              ))}
            </details>
          </div>
        </div>
      ) : (
        <p>{closed ? "还没有已清仓的持仓周期。" : "暂无持仓，首次买入成交后建立计划。"}</p>
      )}
      <small>
        同股清仓后重买会开启新周期。条件按最新有效快照核对，量比取近 5 分钟成交量与此前 5
        分钟的比值。数据不足或已过期时显示 —。计划只提醒复核，自动卖出需独立授权。
      </small>
    </section>
  );
}
