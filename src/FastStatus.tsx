import { Activity, Clock3, Radar, ShieldCheck } from "lucide-react";
import { eventLabel, money, State } from "./data";

export default function FastStatus({ data }: { data: State }) {
  const live = data.live!,
    f = live.fast;
  if (!f) return null;
  const rules = Object.values(f.rules);
  const wakes = Object.values(f.wakes ?? {}).flat();
  const event = f.event?.running;
  const active = data.days.at(-1)!.accounts.DeepSeek;
  const pending = data.history.filter((e) => !e.day && e.expires);
  const watching = Object.keys(active.positions).length + pending.length + wakes.length > 0;
  const current = f.last?.startsWith(live.today);
  const late =
    f.continuous && watching && current && Date.parse(data.clock) - Date.parse(f.last!) > 15000;
  const short = (t?: string | null) => (t?.startsWith(live.today) ? t.slice(11, 19) : "—");
  const state = !f.continuous
    ? "休市待机"
    : !watching
      ? "等待监控对象"
      : late || f.error || f.missing.length
        ? "行情待恢复"
        : current
          ? "监控中"
          : "等待首份行情";
  return (
    <section className="fastStatus" aria-label="决策与撮合运行状态">
      <div className="fastLanes">
        <div>
          <Activity size={17} />
          <b>持仓与撮合 · {f.interval} 秒</b>
          <span>{state}</span>
          <small>
            最近完整报价 {short(f.valid)}　今天 {current ? f.count : 0} 次
          </small>
        </div>
        <div>
          <Clock3 size={17} />
          <b>主动决策 · 2 分钟</b>
          <span>{f.slow ? "思考中" : f.continuous ? "等待下一轮" : "休市待机"}</span>
          <small>
            快照 {short(live.last)} · 限时 {f.decision_seconds} 秒
          </small>
        </div>
        <div>
          <Radar size={17} />
          <b>事件决策 · 不限时</b>
          <span>{event ? "思考中" : f.continuous ? "监听中" : "休市待机"}</span>
          <small>
            {event ? short(event.at) + " " + event.kind : "已设 " + wakes.length + " 条提醒"} · 排队{" "}
            {f.event?.queued ?? 0} 项
          </small>
        </div>
        <div>
          <ShieldCheck size={17} />
          <b>自动卖出 · {rules.length} 组</b>
          <span>待撮合 {pending.length} 笔</span>
          <small>只执行明确授权的条件，按可卖底仓复核</small>
        </div>
      </div>
      {f.continuous && (f.error || late || f.missing.length > 0) && (
        <p className="riskAlert">
          {f.error || (late ? "快速采集延迟" : "缺少新鲜行情")} {f.missing.join("、")}
          ，缺少持仓行情时暂停撮合。
        </p>
      )}
      {f.slow_error && <p className="riskAlert">{f.slow_error}</p>}
      {f.event?.error && <p className="riskAlert">{f.event.error}</p>}
      {f.event?.warning && <p className="riskAlert">{f.event.warning}</p>}
      {!!f.event?.recent?.length && (
        <details className="toolQuery">
          <summary>
            最近事件记录 · {f.event.recent[0].kind} · {f.event.recent[0].stage}
          </summary>
          {f.event.recent.map((r, i) => (
            <div className="muted" key={r.task + i} title={r.task}>
              {short(r.at)} · {r.kind} {r.symbol || ""} · {r.stage} {r.reason}
            </div>
          ))}
        </details>
      )}
      {event && (
        <div className="ruleLine">
          <b>{eventLabel(event)}</b>
          <span>{event.symbols.map((c) => data.stocks[c] || c).join("、")}</span>
          <small>{short(event.at)} 触发 · 返回后复核</small>
        </div>
      )}
      {wakes.map((w) => (
        <div className="ruleLine" key={w.symbol + w.type}>
          <b>
            {data.stocks[w.symbol]} {w.symbol}
          </b>
          <span>
            {w.type === "volume_ratio_above"
              ? "近 5 分钟成交量 ≥ 前 5 分钟的 " + w.value + " 倍"
              : "价格 " + (w.type === "price_above" ? "≥" : "≤") + " ¥" + money(w.value)}
          </span>
          <small>{short(w.authorized)} 设置 · 仅唤醒分析</small>
        </div>
      ))}
      {rules.map((r) => (
        <div className="ruleLine" key={r.symbol}>
          <b>
            {data.stocks[r.symbol]} {r.symbol}
          </b>
          <span>{r.quantity} 股</span>
          {r.stop != null && <span>止损 ≤ ¥{money(r.stop)}</span>}
          {r.take != null && <span>止盈 ≥ ¥{money(r.take)}</span>}
          <span>{r.reason}</span>
          <small>{short(r.authorized)} 授权</small>
        </div>
      ))}
      {pending.map((o) => (
        <div className="ruleLine" key={o.symbol + o.decided}>
          <b>
            {data.stocks[o.symbol]} {o.symbol}
          </b>
          <span>
            {o.origin === "condition" ? "条件触发" : o.event ? "事件委托" : "主动委托"} · {o.intent}{" "}
            {o.quantity} 股
          </span>
          <small>等待新报价 · 截至 {short(o.expires)}</small>
        </div>
      ))}
      {current && f.notices.length > 0 && (
        <details>
          <summary>最近条件记录</summary>
          {f.notices.map((v, i) => (
            <div key={i}>{v}</div>
          ))}
        </details>
      )}
    </section>
  );
}
