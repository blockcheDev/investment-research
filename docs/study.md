# 研究证据、规则试用与复盘

[研究簿](research.md) · [投资手记](journal.md) · [产品设计](design.md)

假设虚构项目按时交付，却没有签字验收。可以把交付周报和缺少签字的反例都挂在同一主题下。试用一条「等签字再调整」的规则，先约定观察期和核对办法，再记录本人、模型与研究助手各自的判断。即使最后主动决定不动，也能留下可复查的样本。

下文使用后台动作名和 `data` 对象。查询走 `read`，写入按 `preview`、本人核对、`confirm` 的顺序完成。示例中的 `A`、`T` 等字母要换成**确认后**返回的 `id`，预演标识仅供本次展示。示例资料、日期与判断均属虚构。写入的时间由后台提供。

## 先核对当时能看到的事实

在标的库选出 `A`，用 `research.topic` 新建主题 `T`。例如标题为「能否按期验收」，判断为「本周可能签字」。关联和更新时都提供主题当前的 `version`。下面两行分别是 `study.link` 和 `study.evidence` 的参数。

```json
{"topic_id":"T","version":1,"asset_id":"A","linked":true}
```

```json
{"topic_id":"T","version":1,"stance":"counter","source":"合成周报第 2 页","as_of":"2025-01-05T18:00:00+08:00","available_at":"2025-01-06T09:00:00+08:00","body":"交付单缺验收签字"}
```

- 一项主题可以关联多个标的。对同一标的重复操作时可以换成另一个主题。关联时核对东八区生效日期。`linked` 设为 `false` 可解除关联，历史保留。主题修订后原关联继续有效。
- 证据 `stance` 可填支持 `support`、反例 `counter` 或中性事实 `neutral`。记录可追溯的 `source` 和原文要点 `body`。更正时另交一条证据，用 `supersedes` 指向同主题下仍有效的旧证据 `id`。旧内容在演变记录中保留。
- 可选的 `as_of` 表示资料描述的时点，`available_at` 是资料实际可得时间，`recorded_at` 是本次入库时间。三个时点依次不得提前，均按带时区的时间解析并转为 UTC。补录旧周报只从入库时开始可见。来源与发布时间需自行核实。

| 查询 | 用法 | 返回内容 |
| --- | --- | --- |
| `study.map` | 可选 `asset_id`、`topic_id` | 截至查询时仍关联的 `links`，标的为建立关联时的快照 |
| `study.timeline` | `topic_id` | 历次主题 `versions`、关联变化 `links`、全部证据 `evidence` 和各方判断 `views` |
| `study.brief` | `asset_id` | 标的 `asset`、研究问题与有效证据 `topics`、当时已入库的公开资料 `market` 和四个思考角度 `questions` |

以上三项查询都可加 `as_of` 指定不晚于现在的回看时点。仅核对当前价值时先读 `study.brief`。它不读取账户、旧委托、个人盈亏、手记原话和各方旧判断。行情、财报、估值与披露持仓逐项取当时可见版本，缺失保留 `null`。自由文字不会自动脱敏，请避免把成本、旧卖价、私人身份或凭据写进主题标题、失效条件和公开证据。之后做执行方案时另行检查现金、数量、费用和交易限制。

## 提前约定如何验证

1. 用 `research.propose` 提出规则 `R`，写清做法、理由、反例与验证办法。`study.trial` 使用最新待启用提案的版号。下面的计划 `I` 约定两个自然日后核对结果。

   ```json
   {"rule_id":"R","version":1,"scope":"已发交付通知的项目","horizon_days":2,"benchmark":"以交付通知为准","criterion":"观察期内取得正式验收签字"}
   ```

   `scope` 可省略。若提案源自已完成的试用复盘，可加 `origin_sample_id` 指向那次样本。每版提案只能登记一次计划，`horizon_days` 为 1 到 3650 的整数，每天按 24 小时计。改变期限、对照 `benchmark` 或验证条件 `criterion` 时另提一版。

2. **在写手记前**，用 `study.view` 分别保存判断。下面是一份本人的预测 `P`。

   ```json
   {"topic_id":"T","version":1,"viewpoint":"person","judgment":"预计能签字","invalidation":"验收组取消到场","trial_id":"I","prediction":"met"}
   ```

   `viewpoint` 用 `person` 表示本人、`model` 表示模型、`research` 表示研究助手。只保存确实给出的判断，不代填缺席者。使用同一计划分别录入模型与研究助手的预测，可得 `M`、`H`。`met` 预期达成，`missed` 预期未达成，`uncertain` 表示暂不判断。每次会记录当时有效的证据编号。可以另填 `industry`、`fit`、`valuation`、`risk`，分别说明行业逻辑、标的匹配度、估值和当前风险。日常定性判断可以同时省略 `trial_id` 和 `prediction`。

3. 用 `journal.choice` 登记决定 `E`。必须在原决定中引用预测对应的主题版本。主动等待可写成下面这样。

   ```json
   {"stage":"hold","asset_ids":["A"],"refs":[{"kind":"topic","id":"T","version":1}],"words":"等验收签字","alternatives":"依据交付通知调整"}
   ```

4. 紧接着用 `study.sample` 关联原手记与预测，取得样本 `S` 和到期时间 `due_at`。

   ```json
   {"trial_id":"I","entry_id":"E","views":["P","M","H"]}
   ```

   仅收同一计划、同一主题版本下，每个来源在决定前最后一份尚未使用的预测。已有的来源都要列出，只有本人判断时就传一个编号。每份预测只能绑定一次。同一计划下，一次决定涉及多个标的或多次成交仍只计一次。

   样本须在第一次更正、第一次复盘和观察期满之前登记。想法、事后补记、旧库中缺少当时资料范围的决定都不能参与。即使时间戳相同，决定入库后补写的预测、研究证据和行情也不能进入当时的材料。关联样本后原手记受删除保护，仍可追加更正。

试用保留原有现行规则。只有本人另外确认 `research.activate` 才启用提案。启用、另提一版或停用后，旧试用停止接收新预测和新样本。已登记样本继续按原提案、原期限与原对照复盘。用 `study.trials` 查询计划和样本进度，可用 `rule_id` 筛选。`watch.due` 会列出到期未完成的样本，通知需要另行开启。

## 到期后分步复盘

1. `study.review` 传 `{"sample_id":"S"}`。第一步 `phase` 为 `blind`。先看当时的标的、备选、资料、引用的研究和原试用提案。原决定、来源预测、后续更正和执行回报在这一步隐藏。其他本人查询入口仍可查阅这些信息，已知结果时请如实记录。
2. 到期后用 `study.rethink` 固定重新判断。`awareness` 可为已知 `known`、未知 `unknown` 或不确定 `unsure`。

   ```json
   {"sample_id":"S","awareness":"unknown","rethink":"按当时信息仍应等待签字"}
   ```

3. 再查 `study.review`。`phase` 为 `execution` 时显示原决定、各方预测、更正与按手记关联的执行事实。回报为空时执行情况仍待核实。核对执行偏差和结果后提交 `study.assess`。

   ```json
   {"sample_id":"S","execution":"已核对，按原计划等待","adherence":"followed","result":"met","basis":"合成验收单的签字日","conclusion":"交付后第二天签字，下次仍核对两份日期"}
   ```

   `adherence` 可填按计划 `followed`、有偏差 `deviated` 或未知 `unknown`，省略按未知处理。`result` 指事前标准达成 `met`、未达成 `missed` 或无法确定 `unknown`。`execution` 与结果依据 `basis` 允许留空，结论必填。后台不会从涨跌推断结果，也不会生成成交。

4. 完成后 `phase` 为 `complete`，原手记同步追加一笔 `review`，已有的复查安排保留。重新判断和结论均只能提交一次。之后需要说明新事实时，在原手记追加复盘。

## 如何看来源表现

`study.performance` 传 `{"trial_id":"I"}`，一次只看一版试用。先看 `registered`、`completed`、`overdue`，分别为已登记、已完成和到期未完成的样本数。`process` 统计知情状态，`adherence` 统计执行情况，`results` 统计人工核对的结果。

`eligible` 只保留尚未知晓结果时重新判断、执行按计划且有记录、结果明确且有依据、标的全部关联该主题、各方预测引用的研究证据与决定时相同的样本。同一计划中只要观察期相交，含端点重合，相关样本全部排除。`exclusions` 中一笔样本可以有多个排除原因。排除后仍可定性回看。

`sources` 分来源记录未绑定的预测 `unbound`、缺席 `absent`、弃权 `uncertain` 和明确预测 `directional`。`agree` 与 `disagree` 分别统计在可核对样本中与结果相符和不符的次数。各方覆盖面可能不同。跨来源比较时只看三方都提前给出明确预测的同一批 `paired` 样本和各自的 `paired_agree`、`paired_disagree`。一个样本仍只算一次。

这些次数受人工录入、选择性登记、信息共享、重叠行情及小样本影响。相同证据编号不能保证各方完全独立，也不能验证外部信息是否一致。这里只提供核对次数，不计算综合评分、胜率和排名。

## 离线验证

在仓库根目录使用 Python 3.10 或更新版本。测试在独立临时目录中创建虚构手记和数据库，无需网络或账户。

```sh
python3 -B -m unittest discover -s tests -p 'test_study.py'
```
