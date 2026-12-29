# 在本人 QQ 私聊使用投资研究手记

[项目首页](../README.md) · [插件源码](../plugin/) · [隔离测试](../tests/plugin.test.mjs)

插件把八组工具接到同机的独立后台。本人可以查资料、核对预演，再决定是否记录。聊到「考虑卖出」不会自动新增成交。插件没有券商下单能力。

## 部署前核对

- 插件是 DSH `0.4.0-rc.1` 的 Cordis 组合包，入口为 `plugin/src/index.mjs`。宿主需加载 `@deepseek-ai/dsh-tools` 和 `@deepseek-ai/dsh-tool-registry-native`。如有工具白名单，加入下表的八个名称。插件自身可在 Node 22 运行测试，该版 DSH CLI 要求 Node `^24.22.3 || >=26.13.1`。
- 需要另行安装可信的 QQ 适配器，提供 `im` 和 `imChat` 服务。它须为每个聊天分配独立会话，并向 `im/message` 提供原始私聊事件和 QQ 回复上下文。仅安装 DSH 基础包不能连接 QQ。缺少所需服务时插件不会接管聊天。
- 选用专用 profile，限制模型、群聊和其他会话的文件与命令权限。实例目录和配对文件应位于模型工作区外。若允许模型任意读取宿主文件、执行系统命令或修改插件，模型也可能绕过这里的工具限制。请关闭此类权限，隔离管理终端，选用可信插件与模型提供方。
- 私聊内容、查询结果和预演会经过 QQ、DSH 和所选模型服务。请按私有资料保护聊天历史与日志。公开页只读取单独授权的摘要。

## 安装与配对

以下命令从仓库根目录执行。示例使用虚构的配对值和专用 profile `research`，请替换成本机实际选定的值。首次使用空目录时执行 `init`，已有独立实例省略这一步。端口应同后台启动时一致。

```sh
DATA_DIR="$HOME/investment-data"
python3 -B -m backend init --data-dir "$DATA_DIR"
printf '%s' '{"bot":"qq:example","peer":"example"}' | python3 -B -m backend pair --data-dir "$DATA_DIR" --port 8787
python3 -B -m backend serve --data-dir "$DATA_DIR" --port 8787
```

`bot` 来自适配器的机器人标识，格式为 `qq:` 加应用标识。`peer` 使用该应用下本人的 `user_openid` 原值，不加 `user:`。示例私聊键为 `qq:example|user:example`。请从本机受信的 QQ 接入管理界面核对，不能用群号、昵称或聊天文字认定身份。凭据只交给同机插件。

配对会在实例目录中创建 `client.json`，包含回环地址、访问凭据和以上两项标识。POSIX 系统要求文件归宿主进程用户所有，权限 `0600` 或 `0400`，目录应为 `0700`。使用普通文件，勿用链接或通过聊天传输。插件启动时加载一次，不把凭据填进 DSH 配置或模型参数。

另开终端，在已配置好 QQ 的专用 profile 安装。DSH 的 `plugin` 命令需要能使用 pnpm。

```sh
dsh plugin --profile research add "file:$PWD/plugin"
```

也可执行 `npm pack ./plugin --ignore-scripts --offline`，再用 `dsh plugin --profile research add` 安装生成的本地 `.tgz`。工作目录中的打包文件勿提交到仓库。安装默认不开启私聊和通知。

把下列覆盖项合并到该 profile 的 `cordis.patch.yml`。`clientFile` 换成实际绝对路径。覆盖项替换整段 `config`，请保留所需字段。

```yaml
- id: investment-research
  config:
    enabled: true
    clientFile: /ABSOLUTE/PATH/client.json
    notifications: false
```

重载 profile，未启用热更新时重启宿主。将仓库的 `skills/investment-research` 目录安装到该宿主的技能根目录，或将 `skills` 的绝对路径加入已有 `@deepseek-ai/dsh-skill-filesystem` 的 `customSkillDirs`。默认用户技能目录是 `$DSH_HOME/skills`。技能只提供研究方法，工具权限由宿主和后台分别核验。

## 先试一次不写账的查询

在绑定的 QQ 私聊中发「查看投资手记后台和当前配对状态」。`invest_market` 调用 `system.status`，应收到 `paired` 为真的响应。再发「帮我预演一条手记，示例设备暂时不动，等下次交付数据」。对应的 `invest_decision` 参数如下。

```json
{
  "action": "journal.choice",
  "data": {
    "stage": "hold",
    "assets": ["示例设备"],
    "words": "暂时不动，等下次交付数据"
  }
}
```

核对动作、业务输入、变更前后差异、风险提示和过期时间。若只想练习，复制预演里的取消命令，另发一条新消息。确认或取消都要把下面的占位词换成该次返回的完整 24 位小写十六进制票据，只发其中一行。

```text
/invest-confirm 票据
/invest-cancel 票据
```

票据 15 分钟有效。引用、转发、图片、其他账号、群聊、自身回显或「确认」等普通文字不会授权写入。后台按原票据重新检查记录版本和差异。正式编号和时间以确认后的回执为准。若回执不明，先查询记录，避免重复提交。实例管理终端生成的票据不能在 QQ 中确认。

## 原生工具与动作

只接受 `action` 和可省略的 `data` 对象。表中每个动作都使用完整的 `模块.动作` 名称，具体字段见[动作示例](../skills/investment-research/actions.md)。`system.catalog` 提供本实例目录，插件独立维护允许使用的动作。新增后台动作不会自动授权给模型。

| 工具 | 查询 | 预演 |
| --- | --- | --- |
| `invest_market` | `system.status` `system.catalog` `market.quote` `market.latest` `market.history` `market.overlap` `market.sources` | `market.ingest` |
| `invest_portfolio` | `portfolio.state` `portfolio.history` `portfolio.compare` `execution.history` `analysis.valuation` `analysis.snapshots` | `portfolio.account` `portfolio.asset` `portfolio.close` `portfolio.reconcile` `execution.order` `execution.fill` `execution.cancel` `execution.reject` `execution.flow` `execution.corporate` `execution.hold` |
| `invest_research` | `research.list` `research.state` `research.history` `study.map` `study.timeline` `study.brief` | `research.topic` `study.link` `study.evidence` `study.view` |
| `invest_decision` | `journal.entries` `journal.get` | `journal.choice` `journal.correction` |
| `invest_strategy` | `study.trials` `study.performance` | `research.propose` `research.activate` `research.disable` `study.trial` `study.sample` |
| `invest_review` | `journal.blind` `study.review` | `journal.review` `study.rethink` `study.assess` |
| `invest_backtest` | `analysis.comparison` `analysis.windows` `analysis.backtest` | `analysis.lock` |
| `invest_watch` | `watch.list` `watch.due` `watch.inbox` `publication.state` | `watch.add` `watch.cancel` `watch.notify` `watch.ack` `publication.publish` `publication.withdraw` |

业务字段可包含数组与嵌套对象，金额用十进制字符串。请用来源名称或资料编号，插件不接收网址。`study.view` 的判断来源使用 `viewpoint`。行情 `session` 只描述盘中或收盘，基金持仓及试用的 `scope` 只表示业务范围。结束标的、启用和停用规则的旧版固定校验文字由插件补入预演，模型不能提供确认字段。

## 提醒与回执

提醒默认关闭。本人先核对观察条件，再按需开启下列两项。

1. 在专用 profile 中把 `notifications` 改为 `true`，重载插件。须有 QQ 主动消息权限、可写的本人私聊和在线的对应机器人。私聊明确禁止主动发送时插件不发送。
2. 在本人私聊中请求 `watch.notify`，参数为 `{"enabled":true}`，核对预演并发确认命令。需要关闭时按同样流程提交 `false`。本机插件不会自行替后台打开开关。

插件在就绪后查询一次，之后每次完成再等 60 秒，每轮最多发一条。只发往绑定的私聊，平台确认目标和正文无误后才登记送达。个人已读由 `watch.ack` 另行确认。待发和送达接口均不向模型开放。关停前已经开始的发送可能仍会到达。

为防止状态不明时重复发送，插件在配对文件旁的 `notification-claims` 目录按消息编号保存本机标记。空标记表示发送结果待本人核对，`confirmed` 表示收到完整平台回执。若只是后台回执丢失，下一轮仅补登记。未确认的消息请在 `watch.inbox` 和本人私聊核实，必要时手动标为已读，不要靠删除标记批量重发。

## 停用和排查

- 立即撤销配对可在本机运行 `python3 -B -m backend revoke --data-dir "$DATA_DIR"`。这也会清除待确认项并关闭后台提醒。轮换凭据请重新配对并重载插件。
- 没有工具时，检查 QQ 适配器提供的 `im.sessions.hosted`、`im.sources.get`、`imChat.turns` 和原生工具白名单。宿主在 `agent/inbox/claimed` 后截取工具列表。执行时还核对会话归属、当前轮次、原始消息编号、发送者、私聊键与回复上下文。子代理、定时唤醒和普通终端不具备本人私聊权限。
- 客户端只向 `127.0.0.1` 的固定端口发 HTTP POST，不跟随重定向。请求请保持在 1 MiB 内，响应上限 2 MiB，超时 15 秒。返回过大时缩小查询范围。不要把后台私有端口或凭据交给网页。

## 离线验收

在仓库根目录运行 `node --test tests/plugin.test.mjs`。需要 Node 22、npm 和 Python 3。测试使用临时目录，创建合成实例和模拟 QQ 事件，离线打包安装，逐个核对 `system.catalog` 的读写分组，检查确认、取消、吊销、通知去重和送达登记。

可将 `DSH_PLUGIN_TEST_SDK` 指向**可信的 DSH 安装根目录**，例如包含 `node_modules/@deepseek-ai/dsh-tools` 的目录，再执行同一命令。附加用例通过真实 Cordis、原生注册表、`ToolStep` 和 `ctx.tools.execute` 挂载并卸载打包后的插件。IM 服务、QQ 回复和模型上下文仍为模拟，测试不启动用户 profile，不向 QQ 发送真实消息。

若另有 QQ 适配器，可把 `DSH_PLUGIN_TEST_QQ` 指向包含 `node_modules/@deepseek-ai/cordis-plugin-im-adapter-qq` 的可信安装目录。附加用例使用适配器 `4.1.0` 的 `decodeDispatch` 离线解码合成的私聊、群聊和引用消息，不启动网关。
