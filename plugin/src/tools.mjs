import { isDeepStrictEqual } from 'node:util'

// 每个动作只能属于一组，路由由本表决定。后台动作目录只供查询。
const groups = [
  {
    name: 'invest_market', about: '查后台状态、行情、财报、估值和基金重合。录入数据须附来源与可见时点。',
    read: ['system.catalog', 'system.status', 'market.quote', 'market.latest', 'market.history', 'market.overlap', 'market.sources'],
    preview: ['market.ingest'],
  },
  {
    name: 'invest_portfolio', about: '核对账户持仓，查估值、风险、流水和持有对照起点。只记录交易事实，不能下单。',
    read: ['portfolio.state', 'portfolio.history', 'portfolio.compare', 'execution.history', 'analysis.valuation', 'analysis.snapshots'],
    preview: ['portfolio.account', 'portfolio.asset', 'portfolio.close', 'portfolio.reconcile', 'execution.order', 'execution.fill',
      'execution.cancel', 'execution.reject', 'execution.flow', 'execution.corporate', 'execution.hold'],
  },
  {
    name: 'invest_research', about: '查主题和当前证据，保存主题版本、标的关系、证据与各方观点。',
    read: ['research.list', 'research.state', 'research.history', 'study.map', 'study.timeline', 'study.brief'],
    preview: ['research.topic', 'study.link', 'study.evidence', 'study.view'],
  },
  {
    name: 'invest_decision', about: '查看决定和更正，按本人要求记录意向、备选与决定。',
    read: ['journal.entries', 'journal.get'],
    preview: ['journal.choice', 'journal.correction'],
  },
  {
    name: 'invest_strategy', about: '管理规则提案、生效版本和试用样本，核对各次验证。',
    read: ['study.trials', 'study.performance'],
    preview: ['research.propose', 'research.activate', 'research.disable', 'study.trial', 'study.sample'],
  },
  {
    name: 'invest_review', about: '先用 journal.blind 隐藏原决定或用 study.review 分步复盘，再记录独立判断、执行和结果。',
    read: ['journal.blind', 'study.review'],
    preview: ['journal.review', 'study.rethink', 'study.assess'],
  },
  {
    name: 'invest_backtest', about: '运行历史回测，查询持有对照，锁定事前比较窗口。',
    read: ['analysis.comparison', 'analysis.windows', 'analysis.backtest'],
    preview: ['analysis.lock'],
  },
  {
    name: 'invest_watch', about: '管理观察条件、到期、通知和收件箱。公开或撤回摘要前完整展示公开内容和风险提示。',
    read: ['watch.list', 'watch.due', 'watch.inbox', 'publication.state'],
    preview: ['watch.add', 'watch.cancel', 'watch.notify', 'watch.ack', 'publication.publish', 'publication.withdraw'],
  },
]

const reserved = new Set([
  'actor', 'bot', 'botid', 'peer', 'peerid', 'sender', 'senderid', 'user', 'userid', 'openid', 'owner', 'identity',
  'chat', 'chatid', 'session', 'sessionid', 'instance', 'instanceid', 'profile', 'confirm', 'confirmation',
  'ticket', 'token', 'auth', 'authorization', 'bearer', 'clientfile', 'client', 'address', 'server',
  'endpoint', 'path', 'port', 'host', 'hostname', 'method', 'headers', 'route', 'proto', 'prototype', 'constructor',
])
const record = value => value !== null && typeof value === 'object' && !Array.isArray(value) &&
  [Object.prototype, null].includes(Object.getPrototypeOf(value))

function businessData(value, action, depth = 0) {
  if (depth > 20) return false
  if (typeof value === 'string') return !/(?:^\s*\/\/|:\/\/|\b(?:file|mailto|data):)/i.test(value)
  if (typeof value === 'number') return Number.isFinite(value) && (!Number.isInteger(value) || Number.isSafeInteger(value))
  if (value === null || typeof value === 'boolean') return true
  if (Array.isArray(value)) return value.every(v => businessData(v, action, depth + 1))
  if (!record(value)) return false
  return Object.entries(value).every(([key, v]) => {
    const field = key.toLowerCase().replaceAll(/[_-]/g, '')
    // 仅在基金持仓披露和规则试用中保留业务范围，绝不参与请求级别的身份构造。
    if (field === 'scope') {
      if (action === 'study.trial' && depth === 0) return typeof v === 'string' && businessData(v, action, 1)
      return action === 'market.ingest' && depth === 2 && value.kind === 'holdings' && ['partial', 'full'].includes(v)
    }
    if (field === 'session') return action === 'market.ingest' && depth === 2 && value.kind === 'quote' && ['intraday', 'close'].includes(v)
    return !reserved.has(field) && !field.endsWith('url') && businessData(v, action, depth + 1)
  })
}

const legacy = new Map([['portfolio.close', '结束'], ['research.activate', '启用'], ['research.disable', '停用']])
const failure = error => JSON.stringify({ ok: false, error })

async function invoke(client, group, args, signal) {
  if (!record(args) || Object.keys(args).some(k => k !== 'action' && k !== 'data')) return failure('请只提供 action 和 data。')
  const { action, data = {} } = args
  if (!group.read.includes(action) && !group.preview.includes(action)) return failure('本工具不支持该动作。')
  if (!record(data) || !businessData(data, action)) return failure('请只填写业务字段，不含身份、地址或确认参数。')
  if (group.read.includes(action)) return JSON.stringify(await client.read(action, data, signal))

  // 旧版手记校验的固定字样只随预演提交，模型不能设置或覆盖。
  const input = legacy.has(action) ? { ...data, confirm: legacy.get(action) } : data
  const reply = await client.preview(action, input, signal)
  if (!reply.ok) return JSON.stringify(reply)
  const { ticket, action: returned, data: echoed, effect, expires_at } = reply.result ?? {}
  if (returned !== action || typeof ticket !== 'string' || !/^[0-9a-f]{24}$/.test(ticket) || !record(effect) ||
      !isDeepStrictEqual(echoed, JSON.parse(JSON.stringify(input))) || !(Date.parse(expires_at) > Date.now())) {
    return failure('预演已失效或与提交内容不符，请重新核对。')
  }
  return JSON.stringify({ ...reply,
    notice: '仅预演。向本人展示输入、影响、风险和有效期。新编号和时间以确认回执为准。请本人单独发送一条纯文本命令。',
    commands: [`/invest-confirm ${ticket}`, `/invest-cancel ${ticket}`],
  })
}

export function registry(client, { visible, allowed }) {
  const tools = groups.map(group => ({
    name: group.name,
    description: `${group.about}仅本人 QQ 私聊可用。变更只生成预演，确认须由本人发命令。`,
    host: 'independent',
    parameters: {
      type: 'object', required: ['action'], additionalProperties: false,
      properties: {
        action: { type: 'string', enum: [...group.read, ...group.preview], description: `仅预演的动作有 ${group.preview.join('、')}` },
        data: { type: 'object', additionalProperties: true, description: '业务参数对象，空参数可省略。金额用十进制字符串。' },
      },
    },
    output: { schema: { type: 'string' }, render: (_, text) => [{ type: 'text', text }] },
    async execute(args, exec) {
      try {
        if (!exec?.agent || !allowed(exec.agent)) return failure('请在绑定的本人 QQ 私聊中操作。')
        const result = await invoke(client, group, args, exec.signal)
        return allowed(exec.agent) ? result : failure('当前私聊已结束。')
      } catch {
        return failure('未取得后台结果，请检查服务状态。')
      }
    },
  }))
  // DSH 可在无作用域下列出目录，执行时仍须核验当前 Agent。
  const catalog = agent => agent === undefined || visible(agent)
  return {
    getAll: agent => catalog(agent) ? tools : [],
    get: (name, agent) => catalog(agent) ? tools.find(tool => tool.name === name) : undefined,
  }
}
