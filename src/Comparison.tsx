import { useState, useEffect } from "react";
import { GitCompareArrows, ArrowUpRight, Layers3 } from "lucide-react";
import { api, State, MemoryLayers, money, pct, tone, stamp } from "./data";
import { Chart } from "./Overview";
import "./comparison.css";

const names = ["A · 6C 原版", "B · 6D 分层记忆"];
const colors = ["#2b87c9", "#7048e8"];
const cost = (units: number) => "¥" + (units / 1e8).toFixed(4);

type Decision = {
  stamp: string;
  status: string;
  summary?: string;
  phase?: string;
  layers?: MemoryLayers;
};
type Point = { day: string; gain: number; level: number | null };
type Arm = {
  points: Point[];
  equity: number;
  cash: number;
  gain: number;
  pnl: number;
  drawdown: number;
  positions: number;
  trades: number;
  sales: number;
  win: number | null;
  decisions: number;
  valid: number;
  events: number;
  referenced: number;
  meter: {
    cost_units: number;
    unmetered: number;
    calls: number;
    prompt_tokens: number;
    completion_tokens: number;
  };
  latest: Decision | null;
  intraday: boolean;
  asof: string;
  error: string | null;
};
type Report =
  | {
      enabled: true;
      arms: [Arm, Arm];
      start: { day: string; equity: number; level: number; created: string };
      difference: number | null;
      paired: number;
      pair: Decision[];
    }
  | { enabled: false };

export function ExperimentSwitch({
  live,
  page,
}: {
  live: NonNullable<State["live"]>;
  page: number;
}) {
  const path = (group: string) => {
    const query = new URLSearchParams(location.search);
    query.set("group", group);
    if (page === 7) query.delete("page");
    return "?" + query + "#live";
  };
  return (
    <div className="abSwitch">
      <div role="group" aria-label="实验账本">
        {["6c", "6d"].map((group, i) => (
          <a
            key={group}
            aria-current={page !== 7 && live.group === group ? "page" : undefined}
            href={path(group)}
          >
            {names[i]}
          </a>
        ))}
        <a aria-current={page === 7 ? "page" : undefined} href="?page=compare#live">
          <GitCompareArrows size={15} />
          对照实验
        </a>
      </div>
      <span>
        {page === 7
          ? "DeepSeek · 同一模型，独立账本"
          : live.group === "6d"
            ? "实验组 · 共同起点前的记录来自原版"
            : "对照组 · 保留原策略"}{" "}
        · 两组分别计费
      </span>
    </div>
  );
}

export default function Comparison() {
  const [data, set] = useState<Report>(),
    [error, fail] = useState(false);
  useEffect(() => {
    let active = true,
      timer: number;
    async function load() {
      try {
        const r = await api("live/comparison");
        if (active) {
          set(r);
          fail(false);
        }
      } catch {
        if (active) fail(true);
      } finally {
        if (active) timer = window.setTimeout(load, 10000);
      }
    }
    load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, []);
  if (!data?.enabled)
    return (
      <section className="panel">
        {error ? "对比数据暂不可用" : data ? "实验尚未启用" : "正在读取两组账本…"}
      </section>
    );
  const { arms, start, paired, pair, difference } = data;
  const [a, b] = arms;
  const common = a.points.filter((p) => b.points.some((v) => v.day === p.day));
  const series = arms.map((arm, i) => ({
    name: names[i],
    id: i,
    color: colors[i],
    values: common.map((d) => arm.points.find((p) => p.day === d.day)!.gain),
  }));
  const live = arms.some((arm) => arm.intraday);
  if (!live)
    series.push({
      name: "沪深300全收益",
      id: 2,
      color: "#929db1",
      values: common.map((p) => 100 * (p.level! / start.level - 1)),
    });
  const cards = [
    ["分组起点", "¥" + money(start.equity), start.day + " 结算净值 / 组"],
    [
      "收益差 · B − A",
      difference == null
        ? "暂不可比"
        : (difference > 0 ? "+" : "") + difference.toFixed(3) + " 个百分点",
      difference == null ? "两组估值日期不一致" : "按共同起点计算",
    ],
    ["同分钟主动决策", paired + " 轮", "两组均已发起请求"],
    [
      "两组合计 API 估费",
      cost(a.meter.cost_units + b.meter.cost_units),
      a.meter.calls +
        b.meter.calls +
        " 次调用 · " +
        (a.meter.unmetered + b.meter.unmetered) +
        " 次待核",
    ],
  ];
  return (
    <div className="abPage">
      {error && <p className="up">刷新失败，保留上次结果</p>}
      <section className="panel abStats">
        {cards.map(([label, value, note]) => (
          <div key={label}>
            <span>{label}</span>
            <b>{value}</b>
            <small>{note}</small>
          </div>
        ))}
      </section>
      <div className="abArms">
        {arms.map((arm, i) => (
          <section className={"panel abArm arm" + i} key={i}>
            <div className="row">
              <h2>
                <i />
                {names[i]}
              </h2>
              <a href={"?group=" + (i ? "6d" : "6c") + "&page=holdings#live"}>
                查看持仓 <ArrowUpRight size={15} />
              </a>
            </div>
            <p>
              {i
                ? "保留原版输入，加入近期决策、多日复盘和记忆引用。"
                : "沿用原交易记忆、上一交易日观察条件与已验证经验。"}
            </p>
            <div className="abBalance">
              ¥{money(arm.equity)} <b className={tone(arm.gain)}>{pct(arm.gain)}</b>
            </div>
            <div className="abDate">
              {stamp(arm.asof)} · {arm.intraday ? "盘中估值" : "已结算"}
            </div>
            <dl>
              {[
                ["实验盈亏", "¥" + money(arm.pnl)],
                ["最大回撤", pct(arm.drawdown)],
                ["可用现金", "¥" + money(arm.cash)],
                ["持仓数量", arm.positions + " 只"],
                ["实成 / 卖出", arm.trades + " / " + arm.sales + " 笔"],
                ["卖出胜率", arm.win === null ? "—" : arm.win.toFixed(1) + "%"],
                ["解析通过 / 决策", arm.valid + " / " + arm.decisions + " 轮"],
                ["事件决策", arm.events + " 轮"],
                ["模型调用", arm.meter.calls + " 次"],
                ["API 估费", cost(arm.meter.cost_units)],
                [
                  "输入 / 输出 token",
                  arm.meter.prompt_tokens.toLocaleString() +
                    " / " +
                    arm.meter.completion_tokens.toLocaleString(),
                ],
                ["声明引用记忆", i ? arm.referenced + " 轮" : "未要求标注"],
              ].map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
            {arm.error && <p className="up">{arm.error}</p>}
            <a href={"?group=" + (i ? "6d" : "6c") + "&page=costs#live"}>
              决策与费用明细 <ArrowUpRight size={15} />
            </a>
          </section>
        ))}
      </div>
      {common.length > 1 && <Chart series={series} dates={common.map((p) => p.day)} />}
      <section className="panel abPair">
        <h2>
          <Layers3 size={20} />
          同一时点的决定
        </h2>
        {pair.length ? (
          <div className="abArms">
            {pair.map((d, i) => (
              <article key={i}>
                <b>
                  {names[i]} · {stamp(d.stamp)}
                </b>
                <p>
                  {d.status} {d.summary}
                </p>
                {d.layers && (
                  <small>
                    近期 {d.layers.short} 轮 · 复盘 {d.layers.reviews} 日 · 已验证{" "}
                    {d.layers.verified} 条 ·{" "}
                    {d.layers.used?.length ? "引用 " + d.layers.used.join("、") : "未声明引用"}
                  </small>
                )}
              </article>
            ))}
          </div>
        ) : (
          <p>等待首轮共同决策。两组会在同一分钟收到同一批行情，独立决定是否交易。</p>
        )}
      </section>
      <div className="abNotes">
        分组于 {stamp(start.created)}
        。只比较分组后的表现，成交价已计模拟滑点，交易费用已入账。回撤按每日结算净值及最新盘中估值计算。卖出胜率按盈利卖出笔数统计。API
        费用单列，未计量调用不计入估费。引用依据为模型自报，短期差异可能来自模型随机性、响应速度或行情变化。
      </div>
    </div>
  );
}
