# AI-Stock-Arena 量化开源项目调研

2026-12-16 · 范围为沪深 300 模拟盘的行情、决策、撮合和复盘。本文只记录调研与离线实验，未引入新依赖或改变交易策略。

## 选取依据

[GitHub 仓库流量](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository)中的克隆量有权限限制。下表分列 GitHub Star 和 [PyPI Stats](https://pypistats.org/about) 的近月包下载快照。Star 反映关注度，重复安装和自动化构建可能增加下载次数。各页更新时间相差数天，横向比较仅供参考。横线表示未核实同口径下载量。源码链接固定到本次查看的默认分支提交。样本按工程相关性选择，不是全站排行榜。

| 项目 | Star | 近月包下载 | 提交 | 源码入口与可借鉴点 |
|---|---:|---:|---|---|
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader) | 32,362 | [758,529](https://pypistats.org/packages/nautilus-trader) | 2cebae70 | [按时间合成 K 线，区分启动时的残缺首根和无更新窗口](https://github.com/nautechsystems/nautilus_trader/blob/2cebae707a2a66ce2770bd798ea250578ee9c19a/crates/data/src/aggregation.rs#L1946-L1982) |
| [vectorbt](https://github.com/polakowo/vectorbt) | 10,170 | [394,288](https://pypistats.org/packages/vectorbt) | 16eae937 | [同一批计算中按窗口与算法缓存均线，避免重复计算](https://github.com/polakowo/vectorbt/blob/16eae937db92ce990db544af5ac9434b1b1f4226/vectorbt/indicators/nb.py#L45-L72) |
| [backtesting.py](https://github.com/kernc/backtesting.py) | 9,409 | [265,160](https://pypistats.org/packages/backtesting) | ca2e2611 | [跳过指标预热期，逐根限定可见范围，先处理已有订单再运行策略](https://github.com/kernc/backtesting.py/blob/ca2e2611621e472542ba90f7243a1fa06a7d7108/backtesting/backtesting.py#L1331-L1354) |
| [Backtrader](https://github.com/mementum/backtrader) | 23,922 | [151,817](https://pypistats.org/packages/backtrader) | b853d7c9 | [按周期判断当前 K 线是否结束，参考其边界处理](https://github.com/mementum/backtrader/blob/b853d7c90b6721476eb5a5ea3135224e33db1f14/backtrader/resamplerfilter.py#L142-L180) |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | 57,959 | [69,971](https://pypistats.org/packages/freqtrade) | 72b5ec0d | [比较完整数据与截断数据在同一时点的指标，发现使用未来信息的代码](https://github.com/freqtrade/freqtrade/blob/72b5ec0dd3396946d17b609daedd3ef407989d1d/freqtrade/optimize/analysis/lookahead.py#L66-L96) |
| [vn.py](https://github.com/vnpy/vnpy) | 46,768 | [8,654](https://pypistats.org/packages/vnpy) | 45710294 | [从分钟线合成更大周期，维护高低价、末价和成交量](https://github.com/vnpy/vnpy/blob/45710294136b82e006475ec0c245105a7655b3de/vnpy/trader/utility.py#L281-L319) |
| [RQAlpha](https://github.com/ricequant/rqalpha) | 6,932 | [4,703](https://pypistats.org/packages/rqalpha) | 4384c20a | [按成交量限制可成交股数，处理部分成交及剩余委托](https://github.com/ricequant/rqalpha/blob/4384c20ad791a2b72491eff3b8abfeefefb13b1f/rqalpha/mod/rqalpha_mod_sys_simulation/matcher/bar_matcher.py#L87-L122) |
| [Qlib](https://github.com/microsoft/qlib) | 51,090 | — | 8a165037 | [将价格、成交量和滚动窗口转换成可比的数值特征](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/qlib/contrib/data/loader.py#L61-L164) |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | 126,405 | — | 1d94c9c3 | [根据事件发生时间和记录时间筛选已知结果，优先检索同一股票的历史经验](https://github.com/TauricResearch/TradingAgents/blob/1d94c9c3a81567987d56b14b093f98fa995b71cd/src/engine/memory.ts#L227-L253) |
| [LEAN](https://github.com/QuantConnect/Lean) | 23,040 | — | 8d37eb82 | [查看多根小周期线合成一根大周期线时如何处理开、高、低、收和成交量](https://github.com/QuantConnect/Lean/blob/8d37eb82315f2c806a82cf467a72e335c78bdda8/Common/Data/Consolidators/TradeBarConsolidator.cs#L95-L122) |

GitHub Release 附件单独计数。例如 [NautilusTrader v1.231.0](https://api.github.com/repos/nautechsystems/nautilus_trader/releases/tags/v1.231.0) 的 12 个 wheel 附件合计 1,370 次，[TradingAgents v1.0.3](https://api.github.com/repos/TauricResearch/TradingAgents/releases/tags/v1.0.3) 的 4 个平台二进制合计 469 次。两版发布时间和分发渠道不同，不与 PyPI 数量相加。

## 对现有模拟盘的启发

1. **先保证分钟行情完整。** [当前采集](../arena/live_feed.py#L58)每分钟取一次最新价和累计量，[历史回放](../arena/feeds.py#L23)只有开、收、量。要分析影线、突破或真实波幅，应先引入可校验的分钟 OHLCV，保存行情区间结束时间和实际接收时间。只使用决策时已经收到的完整区间，遇到缺口不编造高低价，午休前后分开聚合。参考 [NautilusTrader 数据聚合](https://nautilustrader.io/docs/latest/concepts/data/) 与 vn.py。
2. **保持 300 只股票的选择权。** 借鉴 Qlib 的相对特征和 vectorbt 的批量计算，候选字段为 5 分钟收益、15 分钟收益、相对 VWAP 偏离、相对成交量、日内区间位置和短期波动。字段使用固定单位并明确缺失值，按列定义一次。全池每 10 分钟发摘要，其余分钟关注持仓与模型自选。接入前重新测量实际报文长度，优先保留持仓计划。暂不引入整套框架。
3. **验证同一时刻的信息没有改变。** 参考 [Freqtrade 前视偏差检查](https://www.freqtrade.io/en/stable/lookahead-analysis/)，将 10:07 截止的数据与全日数据分别计算，再对比 10:07 可见的 K 线、特征及模型输入。即使修改 10:08 后的价格，前者也应完全不变。比较对象是确定性的输入，避免模型随机性干扰。
4. **交易量要约束成交数量。** [当前撮合](../arena/live.py#L73)要求决策后有更新报价及新增成交量，但数量上限尚未与新增量联动。参考 RQAlpha，为每一撮合区间设置可参与量，按整手规则处理剩余数量。先验证新增 100 股、委托 1,000 股时不会整笔成交。分钟快照之间的量差可能覆盖决策前时段，必须标明近似口径。
5. **复盘经验要能追溯。** 在现有[成交记忆](../arena/memory.py)和[每日复盘](../arena/review.py)之上，可以按股票查询历史计划、实际结果、总结和记录时间。持仓尚未结束的判断不能提前标成成功或失败。先限制每次检索条数，再验证对决策质量和费用的影响。

## 300 只股票的输入长度试验

使用 2026-12-15 本机缓存的 300 只收盘快照和 [ai.payload](../arena/ai.py#L122)。按现有全池检查口径合计系统提示词、紧凑 JSON 的 UTF-8 字节和 2,048 字节余量。下列数值用于测长度，新增指标、模拟持仓及计划均为占位样例。未调用付费模型。

| 构造样例 | 占用字节 | 相对 32,000 字节上限 |
|---|---:|---:|
| 空仓，原始报价字段 | 17,927 | 剩余 14,073 |
| 空仓，每股追加六个短整数 | 24,527 | 剩余 7,473 |
| 同上，另有 8 只持仓、各一笔长计划和上日关注事项 | 30,909 | 剩余 1,091 |
| 空仓，每股追加十个六位整数 | 38,927 | 超出 6,927 |

六个短整数的样例为 `[123,-45,136,562,55,92]`。第三组取收盘价最低的 8 只股票，各 100 股，每笔理由 60 个汉字，计划四项各 32 个汉字，另有 160 字上日关注要点。该组是在现有报文上追加样例，尚未加入新字段的说明文字。结果是本地字节检查，不能直接当作 token 数或 API 收费。建议预留字段说明和多笔成交记忆的空间，超长时优先减少次要特征。
