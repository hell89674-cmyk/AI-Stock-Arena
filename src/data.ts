import type { DailyReview } from "./Review";
export const models = ["GPT", "DeepSeek"] as const;
export type Model = (typeof models)[number];
export type Risk = {
  pnl: number;
  gain_pct: number;
  cash_pct: number;
  invested_pct: number;
  drawdown_pct: number;
  worst_pct: number;
  worst_from?: string | null;
  worst_at?: string | null;
  industries_pct: Record<string, number>;
  stocks_pct: Record<string, number>;
  alerts: string[];
};
export type Account = {
  receivable?: number;
  rights?: { code: string; shares: number; listing: string; cash: number; pay: string }[];
  cash: number;
  equity: number;
  positions: Record<string, { qty: number; cost: number }>;
};
export type Day = {
  benchmark_day?: string;
  risk?: Record<Model, Risk>;
  risk_samples?: number;
  actions?: Record<Model, string[]>;
  day: string;
  level: number;
  quotes: Record<
    string,
    { close: number; prev: number; time?: string; halted?: boolean; st?: boolean }
  >;
  accounts: Record<Model, Account>;
};
type DecisionEvent = {
  at: string;
  kind: string;
  symbols: string[];
  test: string;
  value: number | string;
  drop_bp?: number;
  updated_while_running?: boolean;
  previous?: string;
  industry?: string;
};
export function eventLabel(event: DecisionEvent) {
  let label = event.kind;
  if (event.drop_bp) label += " ≥ " + event.drop_bp / 100 + "%";
  else if (event.test === "volume_ratio_above") label += " ≥ " + event.value + " 倍";
  else if (event.test === "market_below") label += " · 中位数 ≤ " + event.value + "%";
  else if (event.test === "phase") label += " · " + event.previous + " → " + event.value;
  else if (event.test === "sector_above") label += " · " + event.industry;
  else if (event.test === "price_below" || event.test === "price_above")
    label += (event.test === "price_below" ? " ≤ ¥" : " ≥ ¥") + money(Number(event.value));
  return label + (event.updated_while_running ? " · 合并新变化" : "");
}
type WakeCondition = {
  symbol: string;
  type: "price_above" | "price_below" | "volume_ratio_above";
  value: number;
  authorized: string;
};
export type ExitRule = {
  symbol: string;
  quantity: number;
  stop?: number | null;
  take?: number | null;
  reason: string;
  authorized?: string;
};
export type Entry = {
  event?: DecisionEvent;
  origin?: "minute" | "model" | "condition";
  expires?: string;
  trigger_price?: number;
  authorized?: string;
  quote_time?: string;
  id: number;
  model: Model;
  decided: string;
  received: string;
  eligible: string;
  day: string | null;
  filled_at?: string;
  requested?: number;
  filled_qty?: number;
  cancelled?: number;
  volume_delta?: number;
  position_after?: number;
  reference?: number;
  slippage?: number;
  pricing?: string;
  pair_net?: number;
  symbol: string;
  side: "BUY" | "SELL";
  quantity: number;
  reason: string;
  intent?: string;
  strategy?: { horizon: string; take_profit: string; stop_loss: string; intraday: string } | null;
  error?: string;
  price?: number;
  pnl?: number | null;
  commission: number;
  transfer: number;
  stamp: number;
};
type Distribution = { median: number; p95: number; max: number };
type ExecutionFacts = {
  available: number;
  held: number;
  cash: number;
  authorization: { quantity: number; stop?: number; take?: number; ref?: string } | null;
  wakes: [string, number][];
  filled?: number;
  cancelled?: number;
};
type FactCheck = {
  symbol: string;
  kind: string;
  error: boolean;
  correction: string;
  proof: ExecutionFacts;
  asof: string;
  source: string;
  actual: boolean;
  claim: boolean;
};
export type AIStatus = {
  quality?: {
    rounds: number;
    actions: number;
    holds: number;
    processed: number;
    skipped: number;
    reasons: Record<string, number>;
    tokens: Distribution | null;
    latency: Distribution | null;
    quotes: number;
    sent: number;
    tool_attempts: number;
    failed: number;
    unprocessed: number;
    batch_count: number;
    cache_hits: number;
    compacted: number;
    raw_bytes: number;
    result_bytes: number;
    cost_units: number;
    unmetered: number;
  };
  corrections?: {
    legacy_checked: number;
    legacy_conflicts: number;
    checked: number;
    errors: number;
    repeats: number;
    opportunities: number;
    cases: (FactCheck & { next: { ref: string; repeated: boolean } | null })[];
  };
  day: string;
  limit: number | null;
  reserved: number | null;
  daily_costs: Record<
    string,
    {
      calls: number;
      unmetered: number;
      cache_unknown: number;
      prompt_tokens: number;
      completion_tokens: number;
      reasoning_tokens: number;
      prompt_cache_hit_tokens: number;
      cost_units: number;
      phases: Record<string, { calls: number; unmetered: number; cost_units: number }>;
    }
  >;
  providers: Record<
    Model,
    {
      model: string;
      enabled: boolean;
      effort: string;
      configured: boolean;
      editable: boolean;
    }
  >;
  log: {
    ref: string;
    account: Model;
    probe: boolean;
    exits?: ExitRule[];
    receipts?: {
      seen?: string;
      kind: string;
      ordinal: number;
      label: string;
      symbol: string;
      status: string;
      reason: string;
      facts?: ExecutionFacts;
    }[];
    preview?: {
      watch: string[];
      orders: Pick<Entry, "symbol" | "side" | "quantity" | "reason" | "strategy" | "intent">[];
    } | null;
    model: string;
    time: string;
    status: string;
    fen: number;
    usage: {
      phase?: string;
      event?: DecisionEvent;
      failure_type?: string;
      tool_failures?: {
        name: string;
        symbols: string[];
        turn: number;
        index: number;
        asof: string;
        error: string;
      }[];
      tool_batches?: {
        turn: number;
        elapsed_ms: number;
        items: {
          index: number;
          name: string;
          cached: boolean;
          failed?: boolean;
          compact?: boolean;
          bytes: number;
        }[];
      }[];
      checks?: FactCheck[];
      layers?: MemoryLayers;
      kline_queries?: (
        | {
            error: string;
          }
        | {
            symbol: string;
            period: string;
            limit: number;
            page_limit?: number;
            offset: number;
            asof: string;
            periods: Record<string, { count: number; total: number; last: string | null }>;
          }
      )[];
      wide_market?: { 截止: string; 有效: number; 实验分: number | null; 阶段: string | null };
      account_queries?: {
        name: string;
        asof: string;
        error?: string;
        check?: string;
        args?: Record<string, unknown>;
      }[];
      tools?: string[];
      strategy_queries?: {
        name: string;
        asof: string;
        args?: Record<string, string>;
        status?: string;
        error?: string;
      }[];
      verified_strategy?: unknown[];
      research_queries?: {
        warnings?: string[];
        name: string;
        symbols?: string[];
        asof: string;
        error?: string;
      }[];
      market_queries?: { name: string; scope: string; asof: string; error?: string }[];
      technical_codes?: string[];
      quote_count?: number;
      pool_coverage?: {
        candidates: number;
        buyable: number;
        new_watch?: number;
        missing: number;
        stale: number;
        columns: number;
        change5: number;
        ratio: number;
        vwap_omitted: number;
        base_bytes: number;
        request_bytes: number;
      };
      budget_fen?: number;
      cost_units?: number;
      prompt_cache_hit_tokens?: number;
      peak?: boolean;
      prompt_tokens?: number;
      completion_tokens?: number;
      reasoning_tokens?: number;
    };
    summary: string;
  }[];
};
export type MemoryLayers = {
  short: number;
  reviews: number;
  verified: number;
  trades: number;
  used?: string[];
  sources?: Record<string, string>;
};
export const livePath = (path = "live") => path + "?group=6d";

export type State = {
  days: Day[];
  history: Entry[];
  stocks: Record<string, string>;
  demo: boolean;
  remaining?: number;
  live?: {
    experiment?: { day: string; created: string; equity: number } | null;
    group?: "6c" | "6d";
    ai: AIStatus;
    reviews: DailyReview[];
    paused?: string[];
    pool_date: string | null;
    factors: Record<string, (number | null)[]>;
    codes: string[];
    quotes: Day["quotes"];
    watch: Record<Model, string[]>;
    pool_error: string | null;
    source: string;
    session: boolean;
    wide_stamp: string | null;
    fast?: {
      interval: number;
      last: string | null;
      valid: string | null;
      count: number;
      pending: string[];
      error: string | null;
      slow: string | null;
      slow_error: string | null;
      decision_seconds: number;
      event: {
        running: DecisionEvent | null;
        queued: number;
        error: string | null;
        sector_cooldown: number;
        warning?: string | null;
        recent?: {
          at: string;
          task: string;
          kind: string;
          symbol?: string;
          stage: string;
          reason: string;
        }[];
      };
      wakes: Record<string, WakeCondition[]>;
      missing: string[];
      rules: Record<string, ExitRule>;
      notices: string[];
      continuous: boolean;
    };
    last: string | null;
    next: string | null;
    attempt: string | null;
    error: string | null;
    settlement_error: string | null;
    closed: string | null;
    today: string;
    count: number;
  };
  clock: string;
};
export type Series = ReturnType<typeof summarize>[number];
export const money = (n: number) =>
  (n / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const pct = (n: number) => (n > 0 ? "+" : "") + n.toFixed(2) + "%";
export const tone = (n: number) => (n > 0 ? "up" : n < 0 ? "down" : "");
export const colors = ["#7052f5", "#149ff2", "#929db1"];
export const stamp = (s: string) => s.slice(0, 19).replace("T", " ");

export function summarize({ days, history }: State) {
  return [...models, "沪深300全收益" as const].map((name, id) => {
    const levels = days.map((d) =>
      name === "沪深300全收益" ? (d.level / days[0].level) * 1e7 : d.accounts[name].equity,
    );
    const values = levels.map((n) => n / 1e5 - 100);
    let high = 1e7,
      draw = 0;
    levels.forEach((v) => {
      high = Math.max(v, high);
      draw = Math.min(draw, (v / high - 1) * 100);
    });
    const trades = history.filter((r) => r.model === name && r.price);
    const sales = trades.filter((r) => r.pnl != null);
    const wins = sales.filter((r) => r.pnl! > 0).length;
    return {
      id,
      name,
      color: colors[id],
      values,
      total: levels.at(-1) ?? 1e7,
      gain: values.at(-1) ?? 0,
      draw,
      count: trades.length,
      win: sales.length ? ((wins / sales.length) * 100).toFixed(1) + "%" : "—",
    };
  });
}

export async function api(path: string, body?: unknown) {
  const res = await fetch(
    "/api/" + path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "JSON 格式不符，请对照示例检查字段、股数和时区",
    );
  return data;
}
