import { useState } from "react";
import { Settings2 } from "lucide-react";
import { eventLabel, Model, models, money, stamp, AIStatus, Entry } from "./data";

const links = {
  GPT: "https://platform.openai.com/api-keys",
  DeepSeek: "https://platform.deepseek.com/api_keys",
};

export function TradePlan({ plan }: { plan: Entry["strategy"] }) {
  if (!plan) return null;
  return (
    <details className="tradePlan">
      <summary>交易计划 · {plan.horizon}</summary>
      <div>
        <b>止盈</b>　{plan.take_profit}
      </div>
      <div>
        <b>止损</b>　{plan.stop_loss}
      </div>
      <div>
        <b>做 T</b>　{plan.intraday}
      </div>
    </details>
  );
}

export function HoldingMemory({ entries, quantity }: { entries: Entry[]; quantity: number }) {
  // Walk newest-first and stop when the position was flat.
  const buys: Entry[] = [];
  let remaining = quantity;
  for (const r of entries) {
    if (!r.price) continue;
    if (r.side === "BUY") {
      buys.push(r);
      remaining = (r.position_after ?? remaining) - r.quantity;
    } else if (r.position_after === 0) break;
    else remaining = (r.position_after ?? remaining) + r.quantity;
    if (remaining === 0) break;
  }
  if (!buys.length) return <>—</>;
  return (
    <details className="holdingMemory">
      <summary>{buys.length} 笔买入</summary>
      {buys.map((r) => (
        <section key={r.decided}>
          <b>
            {r.day} {r.filled_at} · {r.intent ?? "买入"}
          </b>
          <div>
            {r.quantity} 股 × ¥{money(r.price!)}　{r.reason}
          </div>
          <TradePlan plan={r.strategy} />
        </section>
      ))}
    </details>
  );
}

const yuan = (units: number) =>
  units > 0 && units < 10000 ? "< ¥0.0001" : "¥" + (units / 1e8).toFixed(4);
const count = (n: number) => n.toLocaleString("zh-CN");

export function DailyCosts({ ai, day }: { ai: AIStatus; day?: string }) {
  const [chosen, select] = useState("");
  const selected = day || chosen || ai.day;
  const cost = ai.daily_costs[selected];
  if (!cost) return null;
  return (
    <section className="panel dailyCosts">
      <div className="row">
        <h2>DeepSeek 用量与费用</h2>
        {day ? (
          <span className="muted">{day}</span>
        ) : (
          <select aria-label="用量日期" value={selected} onChange={(e) => select(e.target.value)}>
            {Object.keys(ai.daily_costs)
              .sort()
              .reverse()
              .map((d) => (
                <option key={d}>{d}</option>
              ))}
          </select>
        )}
      </div>
      <div className="stats">
        <div>
          已报告用量估费<strong>{yuan(cost.cost_units)}</strong>
        </div>
        <div>
          请求次数<strong>{cost.calls}</strong>
        </div>
        <div>
          输入 token<strong>{count(cost.prompt_tokens)}</strong>缓存命中{" "}
          {count(cost.prompt_cache_hit_tokens)}
        </div>
        <div>
          输出 token<strong>{count(cost.completion_tokens)}</strong>含推理{" "}
          {count(cost.reasoning_tokens)}
        </div>
      </div>
      <div className="costPhases">
        {Object.entries(cost.phases).map(([name, value]) => (
          <span key={name}>
            {name} · {value.calls} 次 · {yuan(value.cost_units)}
            {value.unmetered > 0 && "（" + value.unmetered + " 次待核）"}
          </span>
        ))}
      </div>
      {cost.unmetered > 0 && (
        <p className="up">{cost.unmetered} 次请求没有返回用量，费用未计入。</p>
      )}
      <div className="muted">
        按北京时间调用日汇总本机请求，根据缓存命中和峰谷时段估算。
        {cost.cache_unknown > 0 &&
          cost.cache_unknown + " 次缺少缓存数据，按未命中估算。"}实际扣费以{" "}
        <a href="https://platform.deepseek.com/usage" target="_blank" rel="noreferrer">
          DeepSeek 账单 ↗
        </a>{" "}
        为准。
      </div>
    </section>
  );
}

export function ModelPanel({ ai, open }: { ai: AIStatus; open: () => void }) {
  return (
    <section className="panel aiBar">
      {models.map((m) => {
        const p = ai.providers[m],
          latest = ai.log.find((item) => item.account === m && item.usage.phase !== "K 线续答");
        return (
          <div key={m}>
            <b>
              {m}
              {p.enabled && p.effort === "high" && " · 深度思考"}
            </b>
            <span>
              {!p.enabled
                ? "已暂停 · 不调用 API"
                : !p.configured
                  ? "待配置密钥"
                  : latest
                    ? stamp(latest.time).slice(5, 16) + " · " + latest.status
                    : "已配置，等待首次调用"}
            </span>
          </div>
        );
      })}
      <div>
        <b>今日估费 {yuan(ai.daily_costs[ai.day].cost_units)} · 每日费用不限额</b>
        <span>每 2 分钟主动决策 · 每 10 分钟全池选股 · 事件触发加评</span>
      </div>
      <button className="btn primary" onClick={open}>
        <Settings2 />
        模型设置
      </button>
    </section>
  );
}

function KeyField({
  m,
  p,
  reload,
}: {
  m: Model;
  p: AIStatus["providers"][Model];
  reload: () => Promise<void>;
}) {
  const [value, setValue] = useState(""),
    [msg, setMsg] = useState(""),
    [busy, wait] = useState(false);
  async function save(key: string) {
    wait(true);
    setMsg("");
    try {
      const res = await fetch("/api/live/keys/" + m, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Arena": "settings" },
        body: JSON.stringify({ key }),
      });
      if (!res.ok) {
        setMsg((await res.json()).detail || "保存失败");
        return;
      }
      setValue("");
      await reload();
      setMsg(key ? "已保存，下一轮决策时验证" : "已移除，暂停后续调用");
    } catch {
      setMsg("无法确认配置，请刷新页面检查");
    } finally {
      wait(false);
    }
  }
  return (
    <section className="keyField">
      <div className="row">
        <b>
          {p.model} · {p.configured ? "已配置" : "未配置"}
        </b>
        <a href={links[m]} target="_blank" rel="noreferrer">
          获取官方密钥 ↗
        </a>
      </div>
      {p.editable ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) save(value.trim());
          }}
        >
          <input
            aria-label={m + " API Key"}
            type="password"
            placeholder={
              p.configured
                ? "输入新密钥以替换"
                : "粘贴 " + (m === "GPT" ? "OpenAI" : m) + " API Key"
            }
            value={value}
            autoComplete="off"
            onChange={(e) => setValue(e.target.value)}
          />
          <button className="btn primary" disabled={busy || !value.trim()}>
            保存
          </button>
          {p.configured && (
            <button className="btn" type="button" disabled={busy} onClick={() => save("")}>
              移除
            </button>
          )}
        </form>
      ) : (
        <p>由服务端环境变量管理</p>
      )}
      {msg && <span role="status">{msg}</span>}
    </section>
  );
}

export function KeySettings({ ai, reload }: { ai: AIStatus; reload: () => Promise<void> }) {
  return (
    <>
      <p>
        DeepSeek 全程使用高强度深度思考，包括每 2 分钟的主动决策、事件决策、每 10
        分钟全池选股、工具续答、决策重生成和每日复盘。GPT
        暂停。交易时段会将可交易股票的报价和该账户的模拟持仓、现金发给官方 API。DeepSeek
        可按需查询市场情绪、行业、指数、盘口及个股 K
        线。所有工具每次决策合计最多两轮，续答按实际用量另计费用。密钥由当前 Windows 用户加密保存。
      </p>
      {models
        .filter((m) => ai.providers[m].enabled)
        .map((m) => (
          <KeyField key={m} m={m} p={ai.providers[m]} reload={reload} />
        ))}
      <p>
        DeepSeek 不设每日或单次费用上限，输出长度采用官方默认值。跨日继续按此设置运行。
        系统按北京时间分日统计用量和估算费用，实际扣费以官方账单为准。主动决策最多 100
        秒，事件思考不限时。跨交易时段的回复不能下单。
      </p>
    </>
  );
}

function conflict(c: { source: string; kind: string; claim: boolean; actual: boolean }) {
  const source = c.source === "结构化核对" ? c.kind : c.source;
  return /^[a-z_]+$/.test(source)
    ? "字段 " + source + " 填报 " + String(c.claim) + "，账本核对为 " + String(c.actual)
    : "原文「" + source + "」与账本不符";
}

function Quality({ ai }: { ai: AIStatus }) {
  const q = ai.quality;
  const audit = ai.corrections;
  if (!q || !audit) return null;
  const fraction = (a: number, b: number) =>
    b ? a + " / " + b + "（" + ((100 * a) / b).toFixed(1) + "%）" : "样本不足";
  return (
    <section className="panel quality">
      <h2>决策核验</h2>
      <div className="muted">
        今日新版决策 {q.rounds} 轮 · 观望 {q.holds} 轮 · 续答计入原轮次
      </div>
      <div className="qualityGrid">
        <div>
          全池摘要覆盖<b>{fraction(q.sent, q.quotes)}</b>
        </div>
        <div>
          未生效 / 已处理动作<b>{fraction(q.skipped, q.processed)}</b>
        </div>
        <div>
          工具失败 / 实际查询<b>{fraction(q.failed, q.tool_attempts)}</b>
        </div>
        <div>
          决策耗时中位数<b>{q.latency ? q.latency.median.toFixed(1) + " 秒" : "样本不足"}</b>
        </div>
      </div>
      <details>
        <summary>查看执行原因、输入量与事实纠错</summary>
        <div>
          待处理 {q.actions - q.processed} 项 · 并列查询未处理 {q.unprocessed} 项 · 决策估费{" "}
          {yuan(q.cost_units)} · 待核 {q.unmetered} 次
        </div>
        {Object.entries(q.reasons).map(([reason, n]) => (
          <div key={reason}>
            {reason} · {n} 项
          </div>
        ))}
        {!!q.batch_count && (
          <div>
            工具查询 {q.batch_count} 批 · 复用 {q.cache_hits} 项 · 精简 {q.compacted} 项 ·
            非重复结果 {count(q.raw_bytes)} → {count(q.result_bytes)} 字节
          </div>
        )}
        {q.tokens && (
          <div>
            每轮输入 tokens · 中位 {count(q.tokens.median)} · P95 {count(q.tokens.p95)} · 最大{" "}
            {count(q.tokens.max)}
          </div>
        )}
        {q.latency && (
          <div>
            耗时 · P95 {q.latency.p95.toFixed(1)} 秒 · 最大 {q.latency.max.toFixed(1)} 秒
          </div>
        )}
        <div>
          累计核对冲突 {fraction(audit.errors, audit.checked)} · 下次核对仍有冲突{" "}
          {fraction(audit.repeats, audit.opportunities)}
        </div>
        {!!audit.legacy_checked && (
          <div className="muted">
            旧版 wake 字段有歧义，{audit.legacy_checked} 项中有 {audit.legacy_conflicts}{" "}
            项冲突。保留原记录，单独展示，不计入纠错统计或后续提醒。
          </div>
        )}
        {audit.cases.map((c, i) => (
          <div key={i}>
            {stamp(c.asof)} · {c.symbol} · {conflict(c)} · {c.correction} ·{" "}
            {c.next ? (c.next.repeated ? "再次出现" : "下次核对通过") : "等待下次核对"}
          </div>
        ))}
      </details>
    </section>
  );
}

export function DecisionLog({ ai, stocks }: { ai: AIStatus; stocks: Record<string, string> }) {
  return (
    <>
      <Quality ai={ai} />
      <section className="panel aiLog">
        <h2>模型调用记录</h2>
        {!ai.log.length && (
          <p className="muted">暂无调用。配置密钥后，交易时段收到有效行情时自动决策。</p>
        )}
        {ai.log.map((r) => (
          <article key={r.ref}>
            <b>
              {r.account} · {r.usage.phase && r.usage.phase + " · "}
              {r.status}
              {r.usage.failure_type && " · " + r.usage.failure_type}
            </b>{" "}
            <span className="muted">
              {stamp(r.time)} · {r.model} ·{" "}
              {r.usage.cost_units == null ? "费用待核" : "估费 " + yuan(r.usage.cost_units)}
              {r.usage.peak != null && (r.usage.peak ? " · 高峰" : " · 空闲")}
              {r.usage.prompt_cache_hit_tokens != null &&
                " · 缓存命中 " + count(r.usage.prompt_cache_hit_tokens)}
              {r.usage.technical_codes && (
                <span title={r.usage.technical_codes.join(" ")}>
                  {" "}
                  · K 线摘要 {r.usage.technical_codes.length}/{r.usage.quote_count} 只
                </span>
              )}
              {r.usage.prompt_tokens != null &&
                " · 输入 " +
                  r.usage.prompt_tokens +
                  " / 输出 " +
                  r.usage.completion_tokens +
                  " tokens"}
              {r.usage.reasoning_tokens != null && "（含推理 " + r.usage.reasoning_tokens + "）"}
            </span>
            {r.probe && <div className="muted">收盘快照测试 · 不提交委托，不计入模拟业绩</div>}
            {r.usage.pool_coverage && (
              <details className="muted">
                <summary>
                  全池初筛 · 非持仓 {r.usage.pool_coverage.candidates} 只 · 可新买{" "}
                  {r.usage.pool_coverage.buyable} 只
                  {r.usage.pool_coverage.new_watch != null &&
                    ` · 选入关注 ${r.usage.pool_coverage.new_watch} 只`}
                </summary>
                <div>
                  全池摘要缺失 · 无数据 {r.usage.pool_coverage.missing} 只 · 过期{" "}
                  {r.usage.pool_coverage.stale} 只
                </div>
                <div>
                  非持仓统一 {r.usage.pool_coverage.columns} 列 · 有 5 分钟涨跌幅{" "}
                  {r.usage.pool_coverage.change5} 只 · 有量比 {r.usage.pool_coverage.ratio} 只
                  {r.usage.pool_coverage.columns === 3 &&
                    ` · 预算省略 VWAP 偏离，${r.usage.pool_coverage.vwap_omitted} 只原有数据`}
                </div>
                <div>
                  基础输入 {count(r.usage.pool_coverage.base_bytes)} 字节 · 含计划与记忆的完整首问{" "}
                  {count(r.usage.pool_coverage.request_bytes)} 字节
                </div>
              </details>
            )}
            {r.usage.layers && (
              <div className="muted">
                6D 记忆 · 近期决策 {r.usage.layers.short} 轮 · 当日实成 {r.usage.layers.trades} 笔 ·
                复盘 {r.usage.layers.reviews} 日 · 已验证 {r.usage.layers.verified} 条 ·{" "}
                {r.usage.layers.used?.length
                  ? "模型引用 " + r.usage.layers.used.join("、")
                  : "未声明引用"}
                {r.usage.layers.sources && Object.keys(r.usage.layers.sources).length > 0 && (
                  <details>
                    <summary>本轮记忆来源</summary>
                    {Object.entries(r.usage.layers.sources).map(([key, desc]) => (
                      <div key={key}>
                        {key} ·{" "}
                        {key.startsWith("S") ? "决策" : key.startsWith("M") ? "复盘" : "已验证经验"}{" "}
                        · {desc.replace("T", " ")}{" "}
                        {r.usage.layers?.used?.includes(key) ? " · 已引用" : ""}
                      </div>
                    ))}
                  </details>
                )}
              </div>
            )}
            {r.usage.event && (
              <div className="muted">
                {stamp(r.usage.event.at)} 触发 · {eventLabel(r.usage.event)} ·{" "}
                {r.usage.event.symbols.map((c) => stocks[c] || c).join("、")}
                {r.usage.event.test === "announcement" && " · " + r.usage.event.value}
              </div>
            )}
            {r.exits?.map((x) => (
              <div className="muted" key={x.symbol}>
                {x.quantity ? "提议自动卖出" : "提议撤销条件"} · {stocks[x.symbol]} {x.symbol}
                {!!x.quantity && (
                  <>
                    {" "}
                    · {x.quantity} 股 {x.stop && " · 止损 ¥" + money(x.stop)}{" "}
                    {x.take && " · 止盈 ¥" + money(x.take)}
                  </>
                )}{" "}
                · {x.reason}
              </div>
            ))}
            {r.usage.wide_market && (
              <div className="muted">
                全 A 观察 · {stamp(r.usage.wide_market.截止)} · 有效 {r.usage.wide_market.有效} 只 ·
                情绪 {r.usage.wide_market.实验分 ?? "—"} {r.usage.wide_market.阶段}
              </div>
            )}
            {r.usage.account_queries?.map((q, i) => (
              <div className="muted" key={i}>
                {q.name} · {stamp(q.asof)} · {q.error ?? q.check ?? "账户只读查询"}{" "}
                {Object.values(q.args ?? {}).join(" ")}
              </div>
            ))}
            {r.usage.verified_strategy?.length && (
              <div className="muted">附带 {r.usage.verified_strategy.length} 条已验证策略经验</div>
            )}
            {r.usage.strategy_queries?.map((q, i) => (
              <div className="muted" key={i}>
                {q.name} · {Object.values(q.args ?? {}).join(" ")} · {stamp(q.asof)} ·{" "}
                {q.error ?? q.status ?? "策略记录已返回"}
              </div>
            ))}
            {r.usage.research_queries?.map((q, i) => (
              <div className="muted" key={i}>
                {q.name} · {q.symbols?.map((c) => stocks[c] || c).join("、")} · {stamp(q.asof)} ·{" "}
                {q.error ?? "研究资料已返回"} {q.warnings?.join("、")}
              </div>
            ))}
            {r.usage.market_queries?.map((q, i) => (
              <div className="muted" key={i}>
                {q.name} · {q.scope} · {stamp(q.asof)} · {q.error ?? "市场快照"}
              </div>
            ))}
            {r.usage.kline_queries?.map((q, i) =>
              "error" in q ? (
                <div key={i}>K 线查询 · {q.error}</div>
              ) : (
                <details className="toolQuery" key={i}>
                  <summary>
                    get_kline · {stocks[q.symbol]} {q.symbol} · {Object.keys(q.periods).length}{" "}
                    个周期 · {Object.values(q.periods).reduce((n, p) => n + p.count, 0)} 根
                  </summary>
                  <div className="muted">
                    数据截止 {stamp(q.asof)} ·{" "}
                    {q.page_limit || q.limit
                      ? "每周期最多 " + (q.page_limit || q.limit) + " 根"
                      : "全部可用历史"}{" "}
                    · 向前跳过 {q.offset} 根
                  </div>
                  <div className="toolPeriods">
                    {Object.entries(q.periods).map(([key, v]) => (
                      <div key={key}>
                        <b>
                          {key === "day"
                            ? "日线"
                            : key === "week"
                              ? "周线"
                              : key.replace("m", " 分钟")}
                        </b>{" "}
                        {v.count} / {v.total} 根
                        <div className="muted">{v.last ?? "本页无数据"}</div>
                      </div>
                    ))}
                  </div>
                </details>
              ),
            )}
            {r.usage.tool_batches?.map((batch) => (
              <details className="toolQuery" key={batch.turn}>
                <summary>
                  第 {batch.turn} 轮工具 · {batch.items.length} 项 · 复用{" "}
                  {batch.items.filter((x) => x.cached).length} 项 · {batch.elapsed_ms} ms
                </summary>
                {batch.items.map((x) => (
                  <div className="muted" key={x.index}>
                    {x.index}. {x.name} ·{" "}
                    {x.failed ? "失败" : x.cached ? "复用" : x.compact ? "已精简" : "已返回"} ·{" "}
                    {count(x.bytes)} 字节
                  </div>
                ))}
              </details>
            ))}
            {r.usage.tool_failures?.map((issue, i) => (
              <div key={i}>
                第 {issue.turn} 轮第 {issue.index} 项 · {issue.name} {issue.symbols.join("、")} ·
                截止 {stamp(issue.asof)} · {issue.error}
              </div>
            ))}
            {r.summary && <div>模型原文　{r.summary}</div>}
            {r.usage.checks
              ?.filter((c) => c.error)
              .map((c, i) => (
                <div key={i} className="riskAlert">
                  {conflict(c)} · {c.symbol} 可卖 {c.proof.available} 股 ·{" "}
                  {c.proof.authorization ? "有自动卖出授权" : "无自动卖出授权"} · {c.correction}
                </div>
              ))}
            {!!r.receipts?.length && (
              <details className="toolQuery">
                <summary>
                  执行回执 · {Array.from(new Set(r.receipts.map((x) => x.status))).join("、")}
                </summary>
                {r.receipts.map((x, i) => (
                  <div key={i}>
                    {x.seen && stamp(x.seen)} {x.symbol} {x.label} #{x.ordinal} · {x.status}{" "}
                    {x.reason}
                    {x.facts && x.symbol && (
                      <div className="muted">
                        处理时持仓 {x.facts.held} 股 · 可卖 {x.facts.available} 股 · 现金 ¥
                        {money(x.facts.cash)} ·
                        {x.facts.authorization
                          ? " 自动卖出 " + x.facts.authorization.quantity + " 股"
                          : " 无自动卖出授权"}{" "}
                        · 提醒 {x.facts.wakes.length} 条
                        {x.facts.filled != null &&
                          " · 成交 " + x.facts.filled + " 股 · 撤余 " + x.facts.cancelled + " 股"}
                      </div>
                    )}
                  </div>
                ))}
              </details>
            )}
            {r.preview && (
              <details>
                <summary>
                  查看测试结果 · 关注 {r.preview.watch.length} 只 · 交易意向{" "}
                  {r.preview.orders.length} 笔
                </summary>
                {r.preview.orders.map((o) => (
                  <div className="previewOrder" key={o.symbol}>
                    <b>
                      {stocks[o.symbol]} {o.symbol} · {o.side === "BUY" ? "买入" : "卖出"}{" "}
                      {o.quantity} 股
                    </b>
                    　{o.intent && o.intent + " · "}
                    {o.reason}
                    <TradePlan plan={o.strategy} />
                  </div>
                ))}
                <div className="muted">
                  关注名单　{r.preview.watch.map((c) => stocks[c] || c).join("、")}
                </div>
              </details>
            )}
          </article>
        ))}
      </section>
    </>
  );
}
