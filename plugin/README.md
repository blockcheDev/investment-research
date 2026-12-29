# 投资研究手记 · DSH 原生插件

插件从绑定的 QQ 私聊读取请求，连接同机的投资研究后台。模型可查询、预演变更。账簿更新、策略启停、提醒开关、公开与撤回都需要本人单独发命令。插件不能向券商下单。

需要 DSH `0.4.0-rc.1`、原生工具注册表和可提供 `im`、`imChat` 的 QQ 会话适配器。适配器须按聊天隔离会话。发行包不包含 QQ 网关、后台、凭据或技能。宿主还需满足 DSH 自行声明的 Node 版本要求。

在仓库根目录执行 `dsh plugin --profile research add "file:$PWD/plugin"`，将 `research` 替换为已有专用配置名。若已经打包，可改为本地 `.tgz` 绝对路径。此包默认关闭。

先在后台所在机器执行 `python3 -B -m backend pair`，按项目的 `docs/plugin.md` 提供独立实例目录、固定端口及本人配对信息。把下面的配置合并到对应 profile 的 `cordis.patch.yml`，将示例路径换成后台生成的私有文件绝对路径。

```yaml
- id: investment-research
  config:
    enabled: true
    clientFile: /ABSOLUTE/PATH/client.json
    notifications: false
```

重载后在本人私聊中请求查看 `system.status`。核对预演后，另发一条纯文本 `/invest-confirm 票据` 或 `/invest-cancel 票据`，将占位词换成完整的 24 位编号。请勿引用消息或转发命令。预演有效期 15 分钟，正式编号见确认回执。

提醒需要同时开启插件的 `notifications` 和后台的 `watch.notify`。确认送达和本人已读分开记录。配对文件、数据库和聊天内容均应留在受信环境，模型和其他聊天会话不能获得读取配对文件或直接操作后台的权限。
