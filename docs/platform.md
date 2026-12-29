# 独立后台与部署

[项目首页](../README.md) · [整体架构](design.md#整体架构) · [私聊插件](plugin.md) · [公开范围](public.md)

实例包含一本 SQLite 账、一个定时工作进程和一套本人授权。只运行后台也可以采集、估值和检查条件。DSH 和网页可以分别停止。所有命令都从仓库根目录执行，使用 Linux 和带 SQLite 的 Python 3.10 或更高版本。下文的目录、端口均为示例。

## 先跑一次，不留资料

```sh
python3 -B -m backend demo --once
python3 -B -m backend demo
```

第一条用模拟时钟走过上周一至周三，把标准 JSON 放入临时实例的 `feeds/`，由定时器使用的同一采集器读入。经过建账、研究、三方预测、规则试用、锁定对照、两次成交、撤单、共同资金流和公司行动，最后分步复盘，回放 ETF 与指数的三个共同样本日。练习在隔离库中自动预演并确认预置内容。不会连接 QQ、真实券商或外部数据源。

第二条再启动三种本机端口。用终端的访客地址核对股票 36%、ETF 9%、现金 55%。打开临时手记核对两份账户和旧版证据，试算再次各减一半。下跌 10% 时所选持仓减仓方案少亏 222 元。首次调整实际少亏 97 元，两次比较的数量和价格不同。停止后临时库清理，异常断电可能留下临时文件。

## 新建独立实例

```sh
INSTANCE="$HOME/.local/share/investment-research/main"
python3 -B -m backend init --data-dir "$INSTANCE"
python3 -B -m backend tick --data-dir "$INSTANCE"
python3 -B -m backend status --data-dir "$INSTANCE"
python3 -B -m backend serve --data-dir "$INSTANCE" --port 8787 --interval 60
```

`init` 只接受源码目录外的全新或空目录。新建目录权限为 `0700`，数据库为 `0600`。如需保留一份有资料的虚构练习，请用另一个新目录运行 `init --sample`。演练的本地采集文件和示例公开版会留在该目录。真实实例请用空白库。

`serve` 只监听 `127.0.0.1`。私有 API 使用 8787，正式实例默认关闭访客端口。`--port 0` 自动选择空闲端口，固定配对时选择固定端口。第一轮立即开始，以后在每轮结束后等待指定间隔，范围为 1 到 86400 秒。使用 `Ctrl+C` 或 `SIGTERM` 停止。使用同一目录重启，旧版次、预演有效期、来源尝试时间、已命中的规则和回执都会保留。每个目录只需一个常驻调度器。

如需本机编辑，另开终端，设置相同的 `INSTANCE` 后运行下列命令。可写地址带临时访问码，仅限本人使用，不要代理到公网。后台写入后，刷新本机页面再继续核对。

```sh
python3 -B -m journal --data-dir "$INSTANCE" --port 0
```

### 三个可选入口

| 需求 | 设置 | 如何核实 |
| --- | --- | --- |
| 使用本人 QQ 私聊 | 按[配对说明](plugin.md)设置同机端口、机器人、用户，安装插件和[研究方法](../skills/investment-research/SKILL.md) | `system.status` 返回已配对，预演一条手记再取消，列表保持不变 |
| 自动更新资料 | 按[行情格式](market.md)配置 `feeds.json` 与 `feeds/` 下的本地文件或可公开读取的 HTTPS JSON | 运行 `tick`，核对 `market.sources` 和实际 `as_of`、`available_at`、`recorded_at` |
| 开放访客只读页 | 启动时另加 `--public-port 8788`，用 `publication.publish` 预演并确认完整公开稿 | 浏览器打开 `http://127.0.0.1:8788/`，检查 `/summary.json`。未发布或撤回后只返回 `{"mode":"off"}` |

采集器读取约定格式，不附带行情订阅、私有数据商凭据或交易日历。请核实数据授权和频率，必要时在本机将提供方的导出转换为标准 JSON。每轮先采集，再为各账户更新当天最后一份[估值](analysis.md)，最后检查[观察条件和复查日期](market.md)。失败阶段会在 `status` 中标记，其他阶段仍会尝试。`tick` 有未完成阶段时返回非零状态。检查依赖当时可见的数据，可能错过两次采样之间的短暂变化。没有新报价时不会虚构行情。已触发的条件不会因重启而重复入箱。

消息默认静默。主动提醒要求本人确认 `watch.notify`，插件另行开启 `notifications`，还要有平台允许的主动消息权限和在线通道。`watch.inbox` 中个人已读与平台送达分别记录。平台结果不明时保留本地状态，避免自动重发。

## 本机操作与预览

```sh
python3 -B -m backend read system.catalog --data-dir "$INSTANCE"
python3 -B -m backend read portfolio.state --data-dir "$INSTANCE"
python3 -B -m backend preview journal.choice --data-dir "$INSTANCE" --stdin <<'JSON'
{"stage":"thought","assets":["练习设备"],"words":"等产品验收后再判断。"}
JSON
```

最后一条会返回 `ticket`、`action`、`data`、`effect`、`expires_at`。预演在 SQLite 保存点内试写并回滚，保留限时请求，业务账本保持原样。请本人核对返回字段和影响，决定后只执行下面一条。这里的 `TICKET` 取自刚才的本机预演。

```sh
python3 -B -m backend confirm "$TICKET" --data-dir "$INSTANCE"
python3 -B -m backend cancel "$TICKET" --data-dir "$INSTANCE"
```

预演有效期 15 分钟，一个实例最多保留 128 项待处理请求。确认时按原始参数和当前版本重新运行，成功提交后同一票据不能重复使用。新增编号和写入时间以正式回执为准。任何其他确认、本机编辑或相关行情、观察记录变化都可能使旧请求失效。公开内容还须与原预览逐字段一致。过期或记录改变后重新预演。回执不明时先读账核对，尤其不要把同一成交换一个回报号再记一次。

动作、字段和示例见[参数速查](../skills/investment-research/actions.md)。本机命令只传示例的 `data`，无需参数时省略 `--stdin`。三个沿用编辑器的动作在本机另需旧版校验字样，`portfolio.close` 加 `"confirm":"结束"`，`research.activate` 加 `"confirm":"启用"`，`research.disable` 加 `"confirm":"停用"`。QQ 插件会自动补齐这三个字样，仍须本人按票据明确确认。

### 私有 HTTP 合同

同机受信插件通过 `Authorization: Bearer …` 和 JSON POST 调用。每次由宿主构造 `actor`，含 `bot`、`peer` 和 `scope`，只接受与实例绑定一致的 `private`。后台拒绝来自浏览器的 Origin 请求，没有跨域许可。请求上限 1 MiB，插件接受的响应上限 2 MiB。成功返回 `{"ok":true,"result":...}`，失败返回 `{"ok":false,"error":"说明"}`。

| 路径 | 除 actor 外的字段 | 谁使用 |
| --- | --- | --- |
| `/v1/read` | `action`、`data` | 私聊工具，只读事务 |
| `/v1/preview` | `action`、`data` | 私聊工具，检查参数和变化 |
| `/v1/confirm`、`/v1/cancel` | `ticket` | 宿主处理本人独立命令，不向模型开放 |
| `/v1/pending`、`/v1/delivered` | 前者无，后者 `id` | 通知投递与送达回执，独立于用户已读 |

后台信任持有本机凭据的插件对 QQ 消息的验证，不能自行向 QQ 验证远端自然人。模型和其他会话不应得到凭据、数据库、任意文件或终端权限。管理终端能直接操作实例，须妥善隔离。若配对失效，运行 `python3 -B -m backend revoke --data-dir "$INSTANCE"` 立即吊销，随后重新配对并重载插件。本机和 QQ 的票据不能互用。撤销配对不会自动撤下已授权公开稿，需要另外执行 `publication.withdraw`。

## 常驻运行和多实例

可以直接用进程管理器运行 `serve`。仓库还提供 [systemd 用户服务](../deploy/investment-research@.service)和[实例配置示例](../deploy/instance.conf.example)。模板假设代码位于 `~/opt/investment-research`，`/usr/bin/python3` 符合版本要求。下面的命令针对刚才已初始化的 `main` 目录。先停掉手工启动的同一后台，已有同名配置时保留本人设置。

```sh
mkdir -p "$HOME/.config/systemd/user" "$HOME/.config/investment-research"
cp -n deploy/investment-research@.service "$HOME/.config/systemd/user/"
cp -n deploy/instance.conf.example "$HOME/.config/investment-research/main.conf"
systemctl --user daemon-reload
systemctl --user enable --now investment-research@main.service
systemctl --user status investment-research@main.service
```

需要退出登录后仍运行时，由管理员按本机策略配置用户服务驻留。停止并取消自启用 `systemctl --user disable --now investment-research@main.service`。更改端口后重启该服务并同步配对配置。

第二份实例可叫 `lab`，先用 `$HOME/.local/share/investment-research/lab` 初始化，再建 `lab.conf` 并设置不同的端口。分别使用 `investment-research@main` 和 `investment-research@lab`。每份实例拥有单独的数据库、配对、配置、观察、回执与公开版。每个插件实例使用独立的 DSH profile。不同使用者应使用不同系统用户和私有目录。同一系统用户下的目录隔离不能防止该用户直接读其他库。

### 只转发访客端口

[Caddy 示例](../deploy/Caddyfile)默认将本机 `8790` 转发到访客端口 `8788`。只允许页面、三个静态资源和 `/summary.json` 的 GET 与 HEAD。先在本机运行 `caddy validate --config deploy/Caddyfile --adapter caddyfile`。站点运营者如需公网访问，另行配置自己的域名、TLS、访问日志与流量限制。`RESEARCH_SITE` 设为域名，`RESEARCH_BIND` 设为该站监听地址，`RESEARCH_PUBLIC_PORT` 只填访客端口。不要代理私有 API 或编辑页，不要把源码或实例目录作为站点根目录。

也可以用 `export-site` 把授权快照与静态资源导出到全新目录，单独托管。更新和撤下时必须替换已分发的静态副本。已被访客保存的内容无法追回。完整流程见[只读网站](public.md)。

## 升级、备份与回退

从 0.2 或 0.3 手记升级时，先停旧版写入，保留原目录。使用原本机目录作为来源，将实例复制到新的空目录。原记录和引用版本原样保留。既有手记缺少当时的资料边界，不能事后补登记为前瞻试用样本。

```sh
OLD_DIR="$HOME/.investment-research"
NEW_DIR="$HOME/.local/share/investment-research/upgraded"
python3 -B -m backend init --from-dir "$OLD_DIR" --data-dir "$NEW_DIR"
python3 -B -m backend read journal.entries --data-dir "$NEW_DIR"
python3 -B -m backend read portfolio.state --data-dir "$NEW_DIR"
```

日常备份使用 SQLite 一致性副本，检查数据库和外键完整性，不覆盖已有目录。备份前另存受信的采集配置和必要原始资料。下例分别使用新目录，使用前请核实 `INSTANCE` 指向正确实例。

```sh
BACKUP="$HOME/research-backup-01"
RESTORED="$HOME/.local/share/investment-research/restored"
python3 -B -m backend backup --data-dir "$INSTANCE" --to-dir "$BACKUP"
python3 -B -m backend init --from-dir "$BACKUP" --data-dir "$RESTORED"
python3 -B -m backend status --data-dir "$RESTORED"
python3 -B -m backend read publication.state --data-dir "$RESTORED"
```

备份只含数据库，清除配对与待确认请求。它仍包含私有业务记录和备份时的公开摘要，须限制读取并使用受保护的存储。当前版本的后台和编辑页都拒绝直接启动备份。使用 `init --from-dir` 恢复后，新实例关闭通知、撤下当前公开版、抑制旧待发提醒，采集配置和配对需要重新设置。只复制自己信任的本地库，不接受陌生数据库或外部 SQL。

切换版本前记录旧代码版本、数据库、启用的数据源和端口。验证新实例的账户版次、研究历史、待核项与公开状态后再切换。需要回退时先停止新版，恢复旧代码和与它匹配的原目录，重新核对配置。切换后新增的内容要在新版中另行核对保留，不能把新版数据库直接覆盖到旧版。网页手记的 JSON 导出只覆盖其自身模块。
