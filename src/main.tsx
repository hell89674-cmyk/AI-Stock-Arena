import { useState, useEffect, ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  BookOpenCheck,
  Microscope,
  ChartNoAxesCombined,
  LayoutDashboard,
  BriefcaseBusiness,
  ArrowRightLeft,
  FileJson2,
  CircleHelp,
  ChevronDown,
  CalendarDays,
  Upload,
  StepForward,
  X,
  Database,
  RefreshCw,
  CheckCircle2,
  ShieldCheck,
  Activity,
} from "lucide-react";
import { api, livePath, State, models, money, tone, stamp, Entry, Model } from "./data";
import RiskPanel from "./Risk";
import {
  DailyCosts,
  ModelPanel,
  KeySettings,
  DecisionLog,
  HoldingMemory,
  TradePlan,
} from "./Models";
import Research from "./Research";
import Review from "./Review";
import Sentiment from "./Sentiment";
import Overview from "./Overview";
import "./style.css";

const pages = [
  "竞技总览",
  "持仓明细",
  "交易记录",
  "决策中心",
  "每日复盘",
  "市场情绪",
  "个股研究",
];
const icons = [
  LayoutDashboard,
  BriefcaseBusiness,
  ArrowRightLeft,
  FileJson2,
  BookOpenCheck,
  ChartNoAxesCombined,
  Microscope,
];
const modes = { live: "实时模拟盘", quant: "历史回放", demo: "演示环境", public: "公开行情" };
type Mode = keyof typeof modes;

function ReplaySummary({ data }: { data: State }) {
  return (
    <section className="panel replay">
      <div>
        <h3>
          <Activity size={18} />
          历史行情回放 · 本地策略
        </h3>
        <span className="muted">
          5 只股票 · 每 15 分钟决策 · 5 分钟行情撮合 · 剩余 {data.remaining} 个交易日
        </span>
      </div>
      {models.map((m, i) => {
        const pairs = data.history.filter((r) => r.model === m && r.pair_net != null);
        const net = pairs.reduce((total, r) => total + r.pair_net!, 0);
        return (
          <div key={m}>
            <strong>
              {m} 账户 · {i ? "高抛回补" : "低吸高卖"}
            </strong>
            <div className="muted">
              做 T {pairs.length} 次　净差价{" "}
              <b className={tone(net)}>
                {net > 0 ? "+" : ""}
                {money(net)} 元
              </b>
            </div>
          </div>
        );
      })}
    </section>
  );
}
function Table({ head, children, empty }: { head: string; children: ReactNode; empty: boolean }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {head.split(" ").map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
      {empty && <div className="empty">暂无记录</div>}
    </div>
  );
}

function orderStatus(r: Entry) {
  return !r.day
    ? "待执行"
    : r.cancelled
      ? r.price
        ? "部分成交"
        : "未成交已撤"
      : r.error
        ? "已拒绝"
        : "已成交";
}
function Detail({ page, data }: { page: number; data: State }) {
  const [idx, select] = useState(-1),
    [model, change] = useState(page === 1 ? (data.live ? "DeepSeek" : "GPT") : "全部");
  const [status, filter] = useState("全部状态");
  const [ticker, lookup] = useState(""),
    [date, pick] = useState("");
  const day = data.days.at(idx)!,
    account = day.accounts[model as "GPT" | "DeepSeek"];
  const rows = data.history.filter(
    (r) =>
      (model === "全部" || model === r.model) &&
      (page === 3 || r.day) &&
      (!date || (r.day ?? r.decided.slice(0, 10)) === date) &&
      (!ticker || r.symbol.includes(ticker) || data.stocks[r.symbol]?.includes(ticker)) &&
      (status === "全部状态" || status === orderStatus(r)),
  );
  const positions = Object.entries(account?.positions ?? {});
  return (
    <section className="panel detail">
      <div className="row">
        <div className="segments">
          {[...(page === 1 ? [] : ["全部"]), ...models].map((m) => (
            <button className={m === model ? "sel" : ""} key={m} onClick={() => change(m)}>
              {m}
            </button>
          ))}
        </div>
        {page === 1 ? (
          <select
            value={idx < 0 ? data.days.length - 1 : idx}
            onChange={(e) => select(+e.target.value)}
          >
            {data.days
              .map((d, i) => (
                <option value={i} key={d.day}>
                  {d.day}
                </option>
              ))
              .reverse()}
          </select>
        ) : (
          <select aria-label="成交状态" value={status} onChange={(e) => filter(e.target.value)}>
            {[
              "全部状态",
              "已成交",
              ...(data.live ? ["部分成交", "未成交已撤"] : []),
              "已拒绝",
              ...(page === 3 ? ["待执行"] : []),
            ].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        )}
      </div>
      {data.live && page !== 1 && (
        <div className="tradeFilters">
          <input
            placeholder="股票代码或名称"
            aria-label="股票代码或名称"
            value={ticker}
            onChange={(e) => lookup(e.target.value.trim())}
          />
          <input
            type="date"
            aria-label="交易日"
            value={date}
            onChange={(e) => pick(e.target.value)}
          />
          <button
            className="muted"
            onClick={() => {
              lookup("");
              pick("");
              filter("全部状态");
              change("全部");
            }}
          >
            重置筛选
          </button>
          <span className="muted">{rows.length} 笔</span>
        </div>
      )}
      {page === 1 ? (
        <>
          <div className="stats">
            {["总资产", "可用现金", "持仓市值", "单位净值"].map((s, i) => (
              <div key={s}>
                {s}
                <strong>
                  {i === 3
                    ? (account.equity / 1e7).toFixed(4)
                    : "¥" +
                      money(
                        [
                          account.equity,
                          account.cash,
                          account.equity - account.cash - (account.receivable ?? 0),
                        ][i],
                      )}
                </strong>
              </div>
            ))}
          </div>
          {data.live && <RiskPanel day={day} model={model as Model} />}
          <Table
            empty={!positions.length}
            head={
              "股票 代码 持股数 成本价 " +
              (data.live ? "估值价" : "收盘价") +
              " 市值 仓位 浮动盈亏" +
              (data.live ? " 交易记忆" : "")
            }
          >
            {positions.map(([code, p]) => {
              const price = day.quotes[code].close,
                val = p.qty * price;
              return (
                <tr key={code}>
                  <td>{data.stocks[code]}</td>
                  <td>{code}</td>
                  <td>{p.qty}</td>
                  <td>{money(p.cost / p.qty)}</td>
                  <td>{money(price)}</td>
                  <td>{money(val)}</td>
                  <td>{((100 * val) / account.equity).toFixed(2)}%</td>
                  <td className={tone(val - p.cost)}>{money(val - p.cost)}</td>
                  {data.live && (
                    <td>
                      <HoldingMemory
                        entries={data.history.filter(
                          (r) =>
                            r.symbol === code && r.model === model && r.day && r.day <= day.day,
                        )}
                        quantity={p.qty}
                      />
                    </td>
                  )}
                </tr>
              );
            })}
          </Table>
        </>
      ) : (
        <Table
          empty={!rows.length}
          head={
            page === 2
              ? "交易日 账户 股票 方向 实成股数 成交价 费用合计 已实现盈亏 结果及理由"
              : "决策时间 账户 股票 方向 股数 状态 执行日期 决策理由"
          }
        >
          {rows.map((r, i) => (
            <tr key={i}>
              <td>
                {page === 2 ? (
                  <>
                    {r.day} {r.filled_at}
                  </>
                ) : (
                  stamp(r.decided)
                )}
              </td>
              <td>{r.model}</td>
              <td>
                {data.stocks[r.symbol]}
                <small>{r.symbol}</small>
              </td>
              <td className={r.side === "BUY" ? "up" : "down"}>
                {r.side === "BUY" ? "买入" : "卖出"}
              </td>
              <td>
                {page === 3
                  ? (r.requested ?? r.quantity)
                  : (r.filled_qty ?? (r.price ? r.quantity : 0))}
                {r.requested != null && page === 2 && <small>委托 {r.requested}</small>}
              </td>
              {page === 2 ? (
                <>
                  <td>{r.price ? money(r.price) : "—"}</td>
                  <td>
                    {r.price ? (
                      <details>
                        <summary>{money(r.commission + r.transfer + r.stamp)}</summary>
                        <small>
                          佣金 {money(r.commission)}
                          <br />
                          过户费 {money(r.transfer)}
                          <br />
                          印花税 {money(r.stamp)}
                        </small>
                      </details>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className={tone(r.pnl ?? 0)}>{r.pnl == null ? "—" : money(r.pnl)}</td>
                  <td className="reason">
                    {r.error || orderStatus(r)}
                    {r.origin === "condition" && (
                      <small>
                        自动{r.intent} · 触发价 ¥{money(r.trigger_price!)} · 授权{" "}
                        {r.authorized?.slice(11, 19)}
                      </small>
                    )}
                    {r.origin === "model" && <small>模型直接委托 · 快速撮合</small>}
                    {r.quote_time && <small>行情时间 {r.quote_time.slice(11, 19)}</small>}
                    {!!r.cancelled && <small>余量 {r.cancelled} 股自动撤销</small>}
                    {r.volume_delta != null && <small>区间增量 {r.volume_delta} 股</small>}
                    {r.reference != null && (
                      <small>
                        {r.pricing} · 参考 ¥{money(r.reference)} · 已含滑点 ¥
                        {money(r.slippage ?? 0)}
                      </small>
                    )}
                    {r.pair_net != null && (
                      <span className={tone(r.pair_net)}>
                        {" "}
                        · 做 T 净差价 {money(r.pair_net)} 元
                      </span>
                    )}
                    <small>
                      {r.intent && r.intent + " · "}
                      {r.reason} · {stamp(r.decided)}
                    </small>
                    <TradePlan plan={r.strategy} />
                  </td>
                </>
              ) : (
                <>
                  <td>{orderStatus(r)}</td>
                  <td>
                    {r.day ||
                      (r.expires
                        ? "截至 " + r.expires.slice(11, 19)
                        : data.live
                          ? "等待 " + r.eligible.slice(11, 16)
                          : "最早 " + r.eligible)}
                  </td>
                  <td className="reason">
                    {r.intent && r.intent + " · "}
                    {r.reason}
                    <small>
                      {r.filled_at
                        ? "撮合于 " + r.filled_at + (data.live ? " · 决策于 " : " · 回放于 ")
                        : "接收于 "}
                      {stamp(r.received)}
                      {r.error && " · " + r.error}
                    </small>
                    <TradePlan plan={r.strategy} />
                  </td>
                </>
              )}
            </tr>
          ))}
        </Table>
      )}
    </section>
  );
}

function Rules({ quant, live }: { quant: boolean; live: boolean }) {
  return (
    <div className="rules">
      <h3>资金与交易</h3>GPT 和 DeepSeek 各有 10
      万元模拟资金。仅做多，买入后按撮合价格计的单股仓位不得超过扣费后总资产的
      15%。价格上涨造成的超限不强制减仓。
      <h3>决策与撮合</h3>
      {live ? (
        <p>
          后台每分钟采集沪深 300。交易日 09:30 至 11:28、13:00 至 14:54 的偶数分钟， DeepSeek
          主动决策，首问和续答共用 100 秒。每 10
          分钟扫描全池，其余轮次跟踪持仓、最近一次全池选股的关注股和委托股。无名单及持仓时从成交活跃的
          30 只中决策。可关注 30 只、持有 8 只，每轮最多发出 8
          笔委托，也可观望。独立事件线程在行情异动或提醒触发时分析相关股票，思考不限时，跨交易时段失效。
          持仓急跌、全池急跌和放量按变化幅度分档提醒，价格信号需重新穿越，公告按编号去重。仅行业拉升有
          2 分钟冷却。 同一事件在分析期间发生新变化时，保留最新变化供下一轮分析，旧答复不能下单。
          已触发的保护单优先于事件决策，同股事件决策优先于主动决策。密钥缺失或回复无效时跳过。每 5
          秒尝试采集持仓、委托股和设置提醒的股票。模型直接委托先记录生效后的成交量，再等更新的报价和增量。委托最多保留
          60 秒，午休前和 14:57
          到期。按对手一档估算不利滑点，缺少盘口时按最新价估算。按快照成交量差限制成交股数，余量自动撤销。盘中基准沿用最近收盘值，18:00
          后尝试更新当日基准及收盘估值。
        </p>
      ) : quant ? (
        <p>
          当前为历史回放，GPT 和 DeepSeek
          是模拟账户名称，交易由两套本地规则生成。首日记录基准，次日按每只股票约 8,500
          元建仓。此后每 15 分钟判断一次，较昨收跌 0.8% 时 GPT 账户尝试先买，涨 0.8% 时 DeepSeek
          账户尝试先卖。价差达到 0.8% 或至 14:45 时尝试恢复底仓。信号后隔一根完整的 5
          分钟线，按再下一根开盘价撮合。每只股票每天最多一轮。做 T
          净差价仅统计当日配对成交，已扣双边费用，已计入总资产。
        </p>
      ) : (
        "北京时间 09:15 前锁定的决策按当日开盘价依次执行，之后收到的顺延至下一交易日。"
      )}
      T+1，停牌、ST 股票不交易，涨停不买、跌停不卖。主板和创业板按 100 股整手交易，科创板单笔至少
      200 股，可按 1 股递增。仅支持股票池中的常规交易日。
      {live && (
        <>
          <h3>交易记忆</h3>每次买入都需说明理由、持有期、止盈止损和做 T
          条件。成交后纳入持仓记忆，跨日保留。文字计划仅供复核。明确授权的当日止盈止损条件只对可卖底仓有效，同股任一条件触发后撤下该组条件，后续报价再按风控尝试撮合。清仓后归档，历史计划可在交易记录查看。上下文过长时优先发送每只持仓最近的买入计划和当日做
          T 记录。
        </>
      )}
      <h3>费用与指标</h3>双边佣金万分之 2.5，每笔最低 5
      元。过户费双边十万分之一，印花税卖出收万分之五。胜率为盈利卖单占全部成交卖单的比例，按含费移动平均成本计算。最大回撤按每日净值相对历史峰值计算，超额收益为累计收益率与基准收益率之差。
      <h3>行情与限制</h3>演示环境中的个股、指数和决策均为示例。公开行情使用 AKShare 的 H00300 和
      BaoStock 未复权日线，每日 16:00
      后可手动同步。未模拟排队、滑点、分红送转及特殊交易日。系统不连接券商。
    </div>
  );
}

function Importer({
  data,
  submit,
  busy,
}: {
  data: State;
  submit: (v: unknown) => void;
  busy: boolean;
}) {
  const decided = data.demo ? data.days.at(-1)!.day + "T18:00:00+08:00" : data.clock;
  function sample(model: string) {
    return JSON.stringify(
      {
        model,
        decided_at: decided,
        orders: [
          { symbol: "600000", side: "BUY", quantity: 100, reason: "分散持仓，控制单股风险" },
        ],
      },
      null,
      2,
    );
  }
  const [json, edit] = useState(""),
    [warning, warn] = useState("");
  function send() {
    try {
      const obj = JSON.parse(json);
      if (!obj?.orders) throw Error();
      warn("");
      submit(obj);
    } catch {
      warn("请输入包含 orders 的有效 JSON 对象");
    }
  }
  return (
    <>
      <p>
        {data.demo
          ? "演示时钟以 " +
            decided.slice(0, 10) +
            " 收盘为起点。请使用当日 15:00 至下一交易日 09:15 前的决策时间。"
          : "北京时间 09:15 后接收的决策顺延至下一交易日。"}{" "}
        导入后不可修改或撤销。
      </p>
      <div className="samples">
        <label className="btn">
          <Upload />
          选择 JSON
          <input
            type="file"
            accept=".json,application/json"
            hidden
            onChange={async (e) => {
              const file = e.target.files?.[0];
              if (file) edit(await file.text());
            }}
          />
        </label>
        {models.map((m) => (
          <button key={m} onClick={() => edit(sample(m))}>
            {m} 示例
          </button>
        ))}
      </div>
      <textarea
        aria-label="决策 JSON"
        placeholder="粘贴 JSON 或载入上方示例"
        rows={13}
        value={json}
        onChange={(e) => edit(e.target.value)}
      />
      <details>
        <summary>可交易股票池 · {Object.keys(data.stocks).length} 只</summary>
        <div className="pool">
          {Object.entries(data.stocks).map(([c, n]) => (
            <span key={c}>
              {c} {n}
            </span>
          ))}
        </div>
      </details>
      {warning && <p className="up">{warning}</p>}
      <div className="foot">
        <button className="primary btn" disabled={busy || !json} onClick={send}>
          确认导入并锁定
        </button>
      </div>
    </>
  );
}

function App() {
  const [mode, setMode] = useState<Mode>(
    location.hash === "#live"
      ? "live"
      : location.hash === "#quant"
        ? "quant"
        : localStorage.arenaMode in modes
          ? localStorage.arenaMode
          : "live",
  );
  const [data, load] = useState<State>(),
    [page, go] = useState(() => {
      const target = new URLSearchParams(location.search).get("page");
      if (mode !== "live") return 0;
      return target === "holdings"
        ? 1
        : target === "trades"
          ? 2
          : target === "research"
            ? 6
            : target === "sentiment"
              ? 5
              : target === "review" || target === "strategy"
                ? 4
                : target === "costs"
                  ? 3
                  : 0;
    }),
    [dialog, show] = useState("");
  const [busy, wait] = useState(false),
    [error, fail] = useState(""),
    [msg, notify] = useState("");
  const live = mode === "live",
    quant = mode === "quant",
    demo = mode === "demo",
    last = data?.days.at(-1);
  const pending = data?.history.filter((r) => !r.day).length ?? 0;
  const advance = quant ? "回放一日" : demo ? "推进一日" : last ? "同步下一日" : "同步首日基准";
  const sync = "更新回放行情",
    batch = "回放五日";
  const upload = "导入决策";
  function navigate(index: number) {
    if (live) {
      const url = new URL(location.href);
      if (index === 1) url.searchParams.set("page", "holdings");
      else if (index === 2) url.searchParams.set("page", "trades");
      else if (index === 3) url.searchParams.set("page", "costs");
      else if (index === 4) url.searchParams.set("page", "review");
      else if (index === 6) url.searchParams.set("page", "research");
      else if (index === 5) url.searchParams.set("page", "sentiment");
      else url.searchParams.delete("page");
      url.hash = "live";
      history.replaceState(null, "", url);
    }
    go(index);
  }
  function open(name = "") {
    fail("");
    show(name);
  }
  useEffect(() => {
    if (live) {
      const url = new URL(location.href);
      if (url.searchParams.get("group") === "6c" || url.searchParams.get("page") === "compare") {
        url.searchParams.set("group", "6d");
        if (url.searchParams.get("page") === "compare") url.searchParams.delete("page");
        history.replaceState(null, "", url);
      }
    }
    let active = true;
    let timer: number;
    async function refresh() {
      try {
        const d = await api(mode === "live" ? livePath() : mode);
        if (active) {
          load(d);
          if (live) fail("");
        }
      } catch (e) {
        if (active) fail("服务连接中断，请检查本地服务");
      } finally {
        if (active && live) timer = window.setTimeout(refresh, 5000);
      }
    }
    refresh();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [mode]);
  useEffect(() => {
    if (msg) {
      const timer = setTimeout(() => notify(""), 4000);
      return () => clearTimeout(timer);
    }
  }, [msg]);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (e.key === "Escape" && !busy) open();
    }
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [busy]);
  async function action(path: string, body: unknown) {
    wait(true);
    fail("");
    try {
      const result = await api(mode + "/" + path, body);
      const state: State = await api(mode);
      load(state);
      open();
      if (path === "sync") {
        notify(result.added ? "已新增 " + result.added + " 个交易日" : "暂无新增行情");
      } else if (path === "decisions") {
        go(3);
        notify("决策已锁定，等待下一交易日执行");
      } else {
        const day = state.days.at(-1)!.day,
          rows = state.history.filter((r) => r.day && r.day > (last?.day ?? ""));
        notify(
          day +
            " 已结算 · 成交 " +
            rows.filter((r) => r.price).length +
            " 笔，拒绝 " +
            rows.filter((r) => r.error).length +
            " 笔",
        );
      }
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <>
      <header>
        <div className="wrap bar">
          <button className="brand" onClick={() => navigate(0)}>
            <img src="/arena.svg" alt="" />
            AI-Stock-Arena
          </button>
          <nav>
            {(live ? [0, 5, 6, 1, 2, 3, 4] : [0, 1, 2, 3]).map((i) => {
              const p = pages[i];
              const Icon = icons[i];
              return (
                <button key={p} className={page === i ? "active" : ""} onClick={() => navigate(i)}>
                  <Icon />
                  {p}
                  {i === 3 && pending > 0 && <sup>{pending}</sup>}
                </button>
              );
            })}
          </nav>
          <div className="tools">
            <label className="mode">
              <i />
              {modes[mode]}
              <ChevronDown size={15} />
              <select
                aria-label="切换环境"
                disabled={busy}
                value={mode}
                onChange={(e) => {
                  localStorage.arenaMode = e.target.value;
                  load(undefined);
                  history.replaceState(null, "", location.pathname);
                  setMode(e.target.value as Mode);
                  go(0);
                  fail("");
                  notify("");
                }}
              >
                {Object.entries(modes).map(([v, n]) => (
                  <option key={v} value={v}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <button aria-label="交易规则" title="交易规则" onClick={() => open("交易规则")}>
              <CircleHelp size={21} />
            </button>
          </div>
        </div>
      </header>
      <main className="wrap">
        {data ? (
          <>
            <div className="heading row">
              <div className="title">
                <h1>{(live || quant) && page === 0 ? modes[mode] : pages[page]}</h1>
                {live ? (
                  <span>
                    <CalendarDays />
                    {data.clock.slice(0, 10)} <em />
                    北京 {data.clock.slice(11, 19)}
                  </span>
                ) : (
                  last && (
                    <span>
                      <CalendarDays />
                      {last.day} <em /> 第 {data.days.length} 个交易日
                    </span>
                  )
                )}
              </div>
              <div className="actions">
                {live ? (
                  <div className="liveBadge">
                    <Activity size={16} />
                    {error
                      ? "离线"
                      : data.live?.session
                        ? data.live.error
                          ? "等待行情"
                          : "盘中采集"
                        : "休市待机"}{" "}
                    · 6D 分层记忆
                  </div>
                ) : quant ? (
                  <>
                    {data.remaining ? (
                      <>
                        <button className="btn" onClick={() => open(advance)}>
                          <StepForward />
                          {advance}
                        </button>
                        {data.remaining >= 5 && (
                          <button className="btn primary" onClick={() => open(batch)}>
                            <Activity />
                            {batch}
                          </button>
                        )}
                      </>
                    ) : (
                      <button className="btn primary" onClick={() => open(sync)}>
                        <RefreshCw />
                        {sync}
                      </button>
                    )}
                  </>
                ) : (
                  <>
                    <button className="btn" onClick={() => open(advance)}>
                      {demo ? <StepForward /> : <RefreshCw />}
                      {advance}
                    </button>
                    <button className="btn primary" disabled={!last} onClick={() => open(upload)}>
                      <Upload />
                      {upload}
                    </button>
                  </>
                )}
              </div>
            </div>
            {data.live && (page === 0 || page === 3) && (
              <ModelPanel ai={data.live.ai} open={() => open("模型设置")} />
            )}
            {data.live && page === 3 && <DailyCosts ai={data.live.ai} />}
            {data.live && page === 3 && <DecisionLog stocks={data.stocks} ai={data.live.ai} />}
            {live && error && (
              <p role="alert" className="up">
                {error}
              </p>
            )}
            {live && data.live?.error && <p className="up">{data.live.error}</p>}
            {live && data.live?.settlement_error && (
              <p className="up">{data.live.settlement_error}</p>
            )}
            {quant && page === 0 && <ReplaySummary data={data} />}
            {page === 6 && data.live ? (
              <Research
                codes={data.live.codes}
                stocks={data.stocks}
                held={Object.keys(last?.accounts.DeepSeek.positions ?? {})}
              />
            ) : page === 5 && data.live ? (
              <Sentiment live={data.live} />
            ) : live && !last ? (
              <section className="panel empty">
                等待交易日历与最近收盘基准，后台将自动同步。
              </section>
            ) : quant && !last ? (
              <section className="panel empty">
                <Activity />
                <h2>真实历史行情 · 虚拟资金</h2>
                <p>
                  两账户各 10 万元。
                  {data.remaining
                    ? "回放首日建立基准，次日开始建仓。"
                    : "请先更新回放行情，获取已收盘的交易日。"}
                </p>
              </section>
            ) : !last ? (
              <section className="panel empty">
                <Database />
                <h2>开始公开行情模拟</h2>
                <p>
                  两个独立账户各有 ¥100,000.00。请先同步已收盘的沪深300全收益指数，建立初始净值。
                </p>
                <button className="btn primary" onClick={() => open(advance)}>
                  {advance}
                </button>
              </section>
            ) : page === 4 && data.live ? (
              <Review data={data} />
            ) : page === 0 ? (
              <Overview data={data} />
            ) : (
              <Detail key={page + last.day} data={data} page={page} />
            )}
            <footer>
              <ShieldCheck size={15} />
              {live
                ? "5 秒持仓监控 · 双线决策"
                : quant
                  ? "历史回放 · BaoStock / AKShare · 未调用模型"
                  : demo
                    ? "合成行情仅供演示"
                    : "公开行情 · AKShare / BaoStock"}{" "}
              · 仅模拟交易 · 未连接证券账户
            </footer>
          </>
        ) : (
          <p>{error || "正在加载账本…"}</p>
        )}
      </main>
      {msg && (
        <div role="status">
          <CheckCircle2 size={18} />
          {msg}
        </div>
      )}
      {dialog && (
        <div
          className="overlay"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget && !busy) open();
          }}
        >
          <section className="panel modal" role="dialog" aria-modal="true" aria-label={dialog}>
            <div className="row">
              <h2>{dialog}</h2>
              <button aria-label="关闭" disabled={busy} onClick={() => open()}>
                <X />
              </button>
            </div>
            {dialog === "模型设置" && data?.live ? (
              <KeySettings ai={data.live.ai} reload={async () => load(await api(livePath()))} />
            ) : dialog === "交易规则" ? (
              <Rules quant={quant} live={live} />
            ) : dialog === upload ? (
              <Importer data={data!} submit={(v) => action("decisions", v)} busy={busy} />
            ) : (
              <>
                <p>
                  {quant
                    ? dialog === sync
                      ? "从公开数据源补充已收盘的 5 分钟行情和指数数据，可能需要几分钟。"
                      : "两个账户将按本地策略自动模拟交易，结算后不可回退。"
                    : demo
                      ? "将使用下一交易日的合成行情撮合并结算。"
                      : "同步公开行情可能需要一些时间。每次仅结算一个已收盘的交易日。"}
                  {!quant && last && "当前有 " + pending + " 笔待执行委托，结算后不可回退。"}
                </p>
                <div className="foot">
                  <button className="btn" disabled={busy} onClick={() => open()}>
                    取消
                  </button>
                  <button
                    className="btn primary"
                    disabled={busy}
                    onClick={() =>
                      dialog === sync
                        ? action("sync", {})
                        : action("advance", {
                            last_day: last?.day ?? null,
                            count: dialog === batch ? 5 : 1,
                          })
                    }
                  >
                    {busy ? "处理中…" : "确认" + dialog}
                  </button>
                </div>
              </>
            )}
            {error && (
              <p className="up" role="alert">
                {error}
              </p>
            )}
          </section>
        </div>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
