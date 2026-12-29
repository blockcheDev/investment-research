# 工具参数速查

[返回研究方法](SKILL.md)

每一行都以工具的 `action` 和 `data` 两个参数调用。例如 `invest_research` 接收 `{"action":"study.brief","data":{"asset_id":"A"}}`。大写的单字母、版本号和日期是演示占位符，实际使用前替换为本人实例的真实引用和时点。用查询找 ID，不按名称猜测。金额、价格、比例用十进制字符串，份额用整数。时间必须带时区。表中变更都要本人核对后另行确认，不能把整张表按顺序执行。

## invest_market

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `system.catalog` | `{}` | 当前可查询与可预演的动作 |
| `system.status` | `{}` | 最近的调度结果和确认动作 |
| `market.sources` | `{}` | 查看来源上次成功时间与错误类别 |
| `market.quote` | `{"asset_id":"A"}` | 最新可用报价 |
| `market.latest` | `{"asset_id":"A","kind":"report","at":"2026-04-30T16:00:00+08:00","recorded":true}` | 可用的财报。也支持 `valuation`、`holdings`、`quote` |
| `market.history` | `{"asset_id":"A","kind":"quote","limit":20}` | 含修订的倒序记录 |
| `market.overlap` | `{"asset_ids":["F","G"]}` | 对比两份同日披露，留意部分持仓 |
| `market.ingest` | `{"rows":[{"asset_id":"A","kind":"quote","as_of":"2026-04-30T15:00:00+08:00","available_at":"2026-04-30T15:05:00+08:00","session":"close","price":"20","source":"虚构报价单"}]}` | 仅录入已核实资料。盘中价填 `intraday` |

## invest_portfolio

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `portfolio.state` | `{}` | 标的与账户版本，持仓和现金各自时点 |
| `portfolio.history` | `{"account_id":"C"}` | 逐次余额与差异 |
| `portfolio.compare` | `{"account_id":"C","version":1,"quote_at":"2026-04-30T15:00:00+08:00","percent":"10","fees":"3","rows":[{"asset_id":"A","price":"20","sell":100}]}` | 共同涨跌时比较保持与减持 |
| `analysis.valuation` | `{"account_id":"C","stress_pct":"10"}` | 净值、比例、缺项与压力损失 |
| `analysis.snapshots` | `{"account_id":"C","limit":30}` | 每个有记录日的末次估值 |
| `execution.history` | `{"account_id":"C"}` | 委托、成交、资金流与待核项 |
| `portfolio.account` | `{"name":"练习账户","kind":"paper","currency":"CNY"}` | 新建账户，实盘事实记录用 `real` |
| `portfolio.asset` | `{"name":"风屿机电","market":"SH","code":"DEMO01","kind":"stock","currency":"CNY","valid_from":"2025-01-01"}` | 标的库支持股票 `stock`、场内基金 `etf`、指数 `index` |
| `portfolio.close` | `{"id":"A","valid_to":"2030-12-31"}` | 结束标的有效期，保留历史 |
| `portfolio.reconcile` | `{"account_id":"C","version":0,"as_of":"2026-04-30T15:00:00+08:00","source":"虚构结单","cash":"4000","positions":[{"asset_id":"A","quantity":200,"available":100}]}` | 首次核对版号为零，之后传当前版本 |
| `execution.hold` | `{"account_id":"C","name":"原仓对照"}` | 调整前锁定持仓和现金，取得对照 `hold_id` |
| `execution.order` | `{"account_id":"C","asset_id":"A","decision_id":"E","order_id":"O","source":"虚构回报","at":"2026-05-06T10:00:00+08:00","side":"sell","quantity":200,"limit_price":"20"}` | 既有委托。买入方向为 `buy` |
| `execution.fill` | `{"account_id":"C","order_id":"O","event_id":"F1","source":"虚构回报","at":"2026-05-06T10:01:00+08:00","quantity":100,"price":"20.1","fee":"1","reference_price":"20"}` | 每次成交用独立回报号，费用未知时省略 |
| `execution.cancel` | `{"account_id":"C","order_id":"O","event_id":"X1","source":"虚构回报","at":"2026-05-06T10:02:00+08:00","reason":"余量已撤"}` | 记录撤单回报 |
| `execution.reject` | `{"account_id":"C","order_id":"P","event_id":"X2","source":"虚构回报","at":"2026-05-06T10:03:00+08:00","reason":"委托被拒"}` | 另一笔未成交委托的拒单回报 |
| `execution.flow` | `{"account_id":"C","event_id":"D1","source":"虚构结单","at":"2026-05-06T10:05:00+08:00","amount":"500"}` | 外部净入金，出金用负数 |
| `execution.corporate` | `{"account_id":"C","event_id":"D2","source":"虚构结单","at":"2026-05-07T10:00:00+08:00","asset_id":"A","dividend_per_share":"0.1"}` | 每股净分红。拆并改填 `split_numerator`、`split_denominator` |

## invest_research

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `research.list` | `{}` | 最新主题、最新规则提案与生效版本 |
| `research.state` | `{}` | 手记可引用的当前版本 |
| `research.history` | `{"id":"T","version":2}` | 按最新版本查完整变更史 |
| `study.map` | `{"asset_id":"A"}` | 标的所属主题，也可按 `topic_id` 反查 |
| `study.timeline` | `{"topic_id":"T"}` | 证据、关联记录和各方判断的时间线 |
| `study.brief` | `{"asset_id":"A"}` | 第一轮独立判断所用事实，可传 `as_of` |
| `research.topic` | `{"title":"设备交付","judgment":"交付节奏待核实","counter":"验收推迟","invalidation":"取消订单","check_date":"2026-06-01"}` | 修订时另加原 `id` 和 `version` |
| `study.link` | `{"topic_id":"T","version":1,"asset_id":"A","linked":true}` | 同主题可关联多只标的，解除填 `false` |
| `study.evidence` | `{"topic_id":"T","version":1,"stance":"counter","source":"虚构周报","available_at":"2026-04-30T16:00:00+08:00","body":"验收单缺失"}` | 立场可为 `support`、`counter`、`neutral`。修订可带 `supersedes` |
| `study.view` | `{"topic_id":"T","version":1,"viewpoint":"research","judgment":"继续观察","invalidation":"完成验收","trial_id":"I","prediction":"uncertain"}` | 另可选 `person`、`model`。参与试用才填后两项，预测可为 `met`、`missed`、`uncertain` |

## invest_decision

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `journal.entries` | `{}` | 私人手记列表，含后续结果，盲复盘前避免读取 |
| `journal.get` | `{"id":"E"}` | 一笔决定及全部追加事件 |
| `journal.choice` | `{"stage":"hold","asset_ids":["A","F"],"words":"等验收","alternatives":"减少持仓","refs":[{"kind":"topic","id":"T","version":1}]}` | 可用 `assets` 存手填标签，补记用 `occurred_at` 且不引用当前版本 |
| `journal.correction` | `{"id":"E","version":1,"asset_ids":["A","F"],"stage":"intent","note":"原意是计划调整"}` | 必须明确更正后的标的、主题和阶段 |

## invest_strategy

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `study.trials` | `{}` | 全部试用和样本进度，可按 `rule_id` 筛选 |
| `study.performance` | `{"trial_id":"I"}` | 过程、执行、结果、共同样本和排除原因 |
| `research.propose` | `{"title":"交付延期","statement":"重新核对集中度","reason":"重仓重叠","counter":"基金换仓","test":"期末净值对照"}` | 初次提案，后续版本带 `id`、`version` |
| `research.activate` | `{"id":"R","version":1}` | 启用最新提案，插件补固定校验字样 |
| `research.disable` | `{"id":"R","version":2}` | 停用时同样先核对最新版本 |
| `study.trial` | `{"rule_id":"R","version":1,"horizon_days":30,"benchmark":"保持原仓","criterion":"期末差额为正"}` | 从待启用版本开始试用，可带 `origin_sample_id` |
| `study.sample` | `{"trial_id":"I","entry_id":"E","views":["V","W"]}` | 绑定首次决定前已登记的各来源最新预测 |

## invest_review

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `journal.blind` | `{"id":"E"}` | 只读原始材料。传 `{}` 可按首次记录查编号，不含决定和评价。默认 20 条，`limit` 可设 1 至 50，下一页用返回的 `before`，为空时结束 |
| `study.review` | `{"sample_id":"S"}` | 按当前阶段取试用样本复盘材料 |
| `journal.review` | `{"id":"E","version":1,"awareness":"known","rethink":"继续观察","execution":"未委托","conclusion":"跟踪验收"}` | 普通定性复盘，可设下次复查日 |
| `study.rethink` | `{"sample_id":"S","awareness":"unknown","rethink":"等到验收"}` | 到期后先保存独立判断，再看执行 |
| `study.assess` | `{"sample_id":"S","execution":"部分成交","conclusion":"样本太少","adherence":"followed","result":"met","basis":"虚构结算单"}` | 追加复盘。未知结果填 `unknown`，不达标填 `missed` |

## invest_backtest

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `analysis.windows` | `{"account_id":"C"}` | 查询锁定的观察窗 |
| `analysis.comparison` | `{"window_id":"L"}` | 固定窗口的可比性、净额差与回撤。仅有 `hold_id` 时只看现状 |
| `analysis.backtest` | `{"asset_id":"A","benchmark_id":"B","start_at":"2026-04-01T00:00:00Z","end_at":"2026-04-30T08:00:00Z","capital":"10000","fee_bps":1,"slippage_bps":2,"lot":100,"rule":"ma","lookback":5,"recorded":true}` | 均线样本窗口按日计，买入持有用 `buy_hold` 并移除 `lookback` |
| `analysis.lock` | `{"hold_id":"H","decision_id":"E","alternative":"保持原仓","price_rule":"收盘估值","end_at":"2030-04-30T16:00:00+08:00"}` | 调整前锁定，另可选 `最新可见价` |

## invest_watch

| 动作 | data 示例 | 用途 |
| --- | --- | --- |
| `watch.list` | `{}` | 已设观察点、实质触发依据和启用状态 |
| `watch.due` | `{}` | 已到复查日的手记、主题和试用样本 |
| `watch.inbox` | `{}` | 本人提醒记录和回执 |
| `publication.state` | `{}` | 当前整版授权和版本号 |
| `watch.add` | `{"asset_id":"A","field":"price","op":"lte","value":"18","max_age_hours":24,"expires_at":"2030-04-30T16:00:00+08:00"}` | 单次触发。向上用 `gte` |
| `watch.cancel` | `{"id":"Q"}` | 撤销观察点 |
| `watch.notify` | `{"enabled":true}` | 本人明确同意后才启用，关闭填 `false` |
| `watch.ack` | `{"id":"N"}` | 本人已阅标记，与平台送达回执分开 |
| `publication.publish` | `{"version":0,"mode":"ratio","portfolio":{"account_id":"C","version":1}}` | 只公开比例。仅文字时改为 `mode=notes`，去掉 `portfolio` 并提供 `notes`。合并时用 `both` |
| `publication.withdraw` | `{"version":1}` | 撤回当前在线摘要 |

`notes` 内每条都是单独写给访客的对象，例如 `{"kind":"research","date":"2026-04-30","title":"跟踪交付","summary":"等待项目验收公告。"}`。类别也可用 `strategy` 或 `review`。每次确认替换整版，不能把当前私有记录直接拼接进去。
