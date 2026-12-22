import { ShieldCheck } from "lucide-react";
import { Day, Model, money, pct, tone } from "./data";

export default function RiskPanel({ day, model }: { day: Day; model: Model }) {
  const r = day.risk?.[model],
    account = day.accounts[model];
  if (!r) return null;
  const sectors = Object.entries(r.industries_pct);
  return (
    <section className="riskBlock">
      <div className="row">
        <h2>
          <ShieldCheck />
          组合风险
        </h2>
        <span className="muted">
          {day.day} · {day.benchmark_day ? "盘中估值" : "收盘"} · 仅观察
        </span>
      </div>
      <div className="riskGrid">
        <div>
          <div className="riskFigures">
            <div>
              总仓位<b>{r.invested_pct.toFixed(2)}%</b>
            </div>
            <div>
              现金占比<b>{r.cash_pct.toFixed(2)}%</b>
            </div>
            <div>
              当日盈亏<b className={tone(r.pnl)}>¥{money(r.pnl)}</b>
            </div>
            <div>
              当日收益<b className={tone(r.gain_pct)}>{pct(r.gain_pct)}</b>
            </div>
            <div>
              当前日内回撤<b>{day.risk_samples === 0 ? "—" : pct(r.drawdown_pct)}</b>
            </div>
            <div>
              日内最大回撤<b>{day.risk_samples === 0 ? "—" : pct(r.worst_pct)}</b>
            </div>
          </div>
          {r.worst_at && day.risk_samples !== 0 && (
            <p className="muted">
              最大回撤区间　{r.worst_from} → {r.worst_at}
            </p>
          )}
          {day.risk_samples != null && (
            <p className="muted">回放 {day.risk_samples} 个已存分钟快照，行业按本机分类补充。</p>
          )}
          {r.alerts.length > 0 && <p className="riskAlert">{r.alerts.join(" · ")}</p>}
          <details>
            <summary>提醒规则</summary>当日亏损达到 2%、日内回撤达到 3% 或单行业仓位达到 30%
            时提示。提醒不触发下单或强制减仓。日内峰值包含日初净资产。
          </details>
        </div>
        <div>
          <b>行业占净资产比例</b>
          {sectors.map(([name, value]) => (
            <div key={name} className="exposure">
              <span>{name.replace(/^[A-Z]\d\d/, "")}</span>
              <div>
                <i
                  style={{ width: value + "%", background: value >= 30 ? "#c47e11" : undefined }}
                />
              </div>
              <b>{value.toFixed(2)}%</b>
            </div>
          ))}
          {!sectors.length && <p className="muted">当前空仓</p>}
        </div>
      </div>
      {day.actions?.[model]?.length ? (
        <details open>
          <summary>权益分派与核对</summary>
          {day.actions[model].map((v, i) => (
            <div key={i}>{v}</div>
          ))}
        </details>
      ) : null}
      {account.rights?.map((r) => (
        <div key={r.code + r.pay} className="muted">
          {r.code}{" "}
          {r.cash > 0 && (
            <>
              应收 ¥{money(r.cash)} · 到账日 {r.pay}{" "}
            </>
          )}
          {r.shares > 0 && (
            <>
              {r.shares} 股暂不可卖 · 上市日 {r.listing}
            </>
          )}
        </div>
      ))}
    </section>
  );
}
