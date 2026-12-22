import { useEffect, useState } from "react";
import { ExternalLink, Plus, RefreshCw, X } from "lucide-react";
import { api, stamp } from "./data";
import "./research.css";

type Fact = { published: string | null; seen: string; source: string; url: string };
type Report = Fact & {
  period: string;
  updated: string | null;
  roe: number | null;
  revenue_yoy: number | null;
  profit_yoy: number | null;
  revenue: number | null;
  profit: number | null;
};
type Event = Fact & { title: string; category: string };
type Val = Fact & { pe: number | null; pb: number | null };
type Data = {
  asof: string;
  stock: {
    symbol: string;
    industry: string | null;
    reports: Report[];
    valuation: Val | null;
    profile: (Fact & { name: string; business: string; tags: string[] }) | null;
  };
  comparison: {
    period: string | null;
    valuation_day: string | null;
    rows: {
      symbol: string;
      industry: string | null;
      report: Report | null;
      valuation: Val | null;
    }[];
  };
  flow: (Fact & { inflow: number | null; outflow: number | null; net: number | null }) | null;
  flow_note: string;
  news: Event[];
  announcements: Event[];
  checks: Record<string, { error: string | null; checked: string }>;
};

const show = (v?: number | null, unit = "") => (v == null ? "—" : v.toFixed(2) + unit);
const amount = (v?: number | null) => (v == null ? "—" : show(v / 1e8, " 亿"));
function Source({ fact }: { fact: Fact }) {
  return (
    <a href={fact.url} rel="noopener noreferrer" target="_blank">
      {fact.source} <ExternalLink size={12} />
    </a>
  );
}
function Events({ title, items, empty }: { title: string; items: Event[]; empty: string }) {
  return (
    <section className="panel">
      <h2>{title}</h2>
      {items.length === 0 && <p className="muted">{empty}</p>}
      {items.map((item) => (
        <article key={item.url}>
          <a href={item.url} target="_blank" rel="noopener noreferrer">
            {item.title} <ExternalLink size={13} />
          </a>
          <small>
            {item.source} · {stamp(item.published!)} · {item.category}
          </small>
          <small>首次收到本版本 {stamp(item.seen)}</small>
        </article>
      ))}
    </section>
  );
}
export default function Research({
  codes,
  stocks,
  held,
}: {
  codes: string[];
  stocks: Record<string, string>;
  held: string[];
}) {
  const [selected, set] = useState<string[]>(() =>
    [held.find((c) => codes.includes(c)) ?? codes[0]].filter(Boolean),
  );
  const [response, load] = useState<Data>(),
    [error, fail] = useState(""),
    [rev, refresh] = useState(0);
  const list = selected.filter((c) => codes.includes(c));
  if (!list.length && codes.length) list.push(codes[0]);
  const symbols = list.join(",");
  useEffect(() => {
    if (!symbols) return;
    let active = true;
    load(undefined);
    fail("");
    async function read() {
      try {
        const res = await api("live/research?symbols=" + symbols);
        if (active) {
          load(res);
          fail("");
        }
      } catch (e) {
        if (active) fail((e as Error).message);
      }
    }
    read();
    const timer = setInterval(read, 30000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [symbols, rev]);
  if (!codes.length) return <section className="panel">等待交易池同步</section>;
  const data =
    response?.comparison.rows.map((row) => row.symbol).join(",") === symbols ? response : undefined;
  const c = list[0],
    stock = data?.stock,
    profile = stock?.profile,
    latest = stock?.reports[0],
    flow = data?.flow;
  const empty = (kind: string) =>
    data?.checks[kind]?.error ?? (data?.checks[kind] ? "暂无可见资料" : "等待采集");
  const names: Record<string, string> = {
    profile: "公司",
    report: "财报",
    valuation: "估值",
    flow: "资金",
    announcement: "公告",
    news: "新闻",
  };
  return (
    <div className="study">
      <section className="panel">
        <div className="studyHead">
          {list.map((v, i) => (
            <div key={i}>
              <select
                aria-label={i ? "对比股票" + i : "研究股票"}
                value={v}
                onChange={(e) => set(list.map((x, j) => (j === i ? e.target.value : x)))}
              >
                {codes
                  .filter((x) => x === v || !list.includes(x))
                  .sort()
                  .map((x) => (
                    <option key={x} value={x}>
                      {x}　{stocks[x]}
                    </option>
                  ))}
              </select>
              {i > 0 && (
                <button aria-label={"移除" + v} onClick={() => set(list.filter((x) => x !== v))}>
                  <X size={16} />
                </button>
              )}
            </div>
          ))}
          {list.length < Math.min(4, codes.length) && (
            <button
              className="btn"
              onClick={() =>
                set([
                  ...list,
                  [...held, ...codes].find((x) => codes.includes(x) && !list.includes(x))!,
                ])
              }
            >
              <Plus />
              添加对比
            </button>
          )}
          <button className="btn" aria-label="刷新研究资料" onClick={() => refresh(rev + 1)}>
            <RefreshCw />
            刷新
          </button>
        </div>
        {error && <p className="up">{error}</p>}
        {!data && !error && <p>正在读取研究资料…</p>}
        {data && (
          <>
            <div className="studyTitle">
              <h2>{profile?.name ?? stocks[c]}</h2>
              <span>{stock?.industry}</span>
              <small>截至 {stamp(data.asof)} · 北京时间</small>
            </div>
            <p>{profile?.business || empty("profile")}</p>
            {profile && (
              <>
                <div className="studyTags">
                  {profile.tags.map((t) => (
                    <span key={t}>{t}</span>
                  ))}
                </div>
                <small>
                  <Source fact={profile} /> · 本版本生效 {stamp(profile.seen)}
                </small>
              </>
            )}
            {Object.entries(data.checks)
              .filter(([, v]) => v.error)
              .map(([k, v]) => (
                <small key={k} className="up">
                  {names[k]} · {v.error} · {stamp(v.checked)}，已有资料保留原时间
                </small>
              ))}
          </>
        )}
      </section>
      {data && (
        <>
          <section className="panel">
            <h2>{list.length > 1 ? "同口径比较" : "估值与财报"}</h2>
            <p>
              报告期 {data.comparison.period ?? "暂无共同报告期"}　·　估值日{" "}
              {data.comparison.valuation_day ?? "暂无同日估值"}　·　缺失项显示为 —
            </p>
            <div className="studyTable">
              <table>
                <thead>
                  <tr>
                    {[
                      "股票",
                      "市盈率 TTM",
                      "市净率",
                      "加权 ROE",
                      "营收同比",
                      "归母净利同比",
                      "财报披露",
                      "估值时刻",
                    ].map((h) => (
                      <th key={h}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.comparison.rows.map(({ symbol, valuation: v, report: r }) => (
                    <tr key={symbol}>
                      <td>
                        <b>{stocks[symbol]}</b> {symbol}
                      </td>
                      <td>{show(v?.pe)}</td>
                      <td>{show(v?.pb)}</td>
                      <td>{show(r?.roe, "%")}</td>
                      <td>{show(r?.revenue_yoy, "%")}</td>
                      <td>{show(r?.profit_yoy, "%")}</td>
                      <td>{r?.published ?? "—"}</td>
                      <td>{v?.published?.slice(11, 19) ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {stock?.valuation && (
              <small>
                <Source fact={stock.valuation} /> · {stocks[c]} {stamp(stock.valuation.published!)}
              </small>
            )}
          </section>
          <div className="studyGrid">
            <section className="panel">
              <h2>{stocks[c]} · 最新财报</h2>
              {latest ? (
                <>
                  <div className="studyStats">
                    <div>
                      营收（元）<b>{amount(latest.revenue)}</b>
                    </div>
                    <div>
                      归母净利（元）<b>{amount(latest.profit)}</b>
                    </div>
                  </div>
                  <small>
                    <Source fact={latest} /> · 报告期 {latest.period} · 披露 {latest.published}
                  </small>
                  <small>
                    更新 {latest.updated ?? "未知"} · 本地收到 {stamp(latest.seen)}
                  </small>
                </>
              ) : (
                <p>{empty("report")}</p>
              )}
            </section>
            <section className="panel">
              <h2>大单资金估算</h2>
              {flow ? (
                <>
                  <div className="studyStats">
                    {[
                      ["流入", flow.inflow],
                      ["流出", flow.outflow],
                      ["净流入", flow.net],
                    ].map(([k, v]) => (
                      <div key={k}>
                        {k}
                        <b>{amount(v as number | null)}</b>
                      </div>
                    ))}
                  </div>
                  <small>
                    <Source fact={flow} /> · 本版本采集 {stamp(flow.seen)}{" "}
                    {Date.parse(data.asof) - Date.parse(flow.seen) > 180000
                      ? "· 已过期，仅供回看"
                      : ""}
                  </small>
                </>
              ) : (
                <p>{empty("flow")}</p>
              )}
              <small>{data.flow_note}</small>
            </section>
            <Events title="公司公告" items={data.announcements} empty={empty("announcement")} />
            <Events title="相关新闻" items={data.news} empty={empty("news")} />
          </div>
        </>
      )}
    </div>
  );
}
