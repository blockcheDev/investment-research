import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { once } from 'node:events'
import { chmod, mkdtemp, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import * as plugin from '../plugin/src/index.mjs'
import { connect } from '../plugin/src/client.mjs'
import { poll } from '../plugin/src/notifications.mjs'

const root = fileURLToPath(new URL('../', import.meta.url))
const bot = 'qq:example', peer = 'example', token = 'T'.repeat(43)
const identity = { bot, peer, scope: 'private' }
const chatId = `user:${peer}`, key = `${bot}|${chatId}`
const ticket = 'a1'.repeat(12), noticeId = 'b2'.repeat(16)
const names = ['market', 'portfolio', 'research', 'decision', 'strategy', 'review', 'backtest', 'watch']

async function scratch(t) {
  const base = await realpath(tmpdir())
  const dir = await mkdtemp(join(base, 'investment-plugin-'))
  t.after(async () => {
    assert.equal(await realpath(dir), dir)
    assert.equal(dirname(dir), base)
    assert.ok(dir.startsWith(join(base, 'investment-plugin-')))
    await rm(dir, { recursive: true })
  })
  return dir
}

// 模拟 QQ 消息、按会话独立的 DSH Agent 和命令回执。没有网关或平台账号。
function fixture() {
  const listeners = {}, disposers = [], replies = [], notices = []
  const source = { id: 'inbox', bot, writable: true, chats: [chatId] }
  const chat = { key, bot, ref: { id: chatId, type: 'direct' }, source: source.id }
  const agent = { id: 'owner-session', status: 'running', session: { header: {} } }
  const host = { sessionId: agent.id, owner: source.id, chat: key }
  const room = { data: {} }
  const services = {
    cmdlineArgs: { get: () => [] },
    satori: { bots: [{ id: bot, selfId: 'sample', platform: 'qq', status: 1, adapter: { sessionId: 'test' } }] },
    appReady: { onReady(fn) { services.begin = fn } },
  }
  const content = text => ({ type: 'message', children: [{ type: 'p', children: [
    { type: 'text', attrs: { content: text }, children: [] },
  ] }] })
  function message(text = '查看目录') {
    return {
      key: `${bot}|sample`, chat, sender: { id: peer }, text, content: content(text),
      referrer: { chatType: 'direct', chatId, msg_id: 'sample' },
    }
  }
  const turn = { number: 1, messageId: 'question', trigger: message() }
  const claimed = { agent, turn: 1, message: { id: turn.messageId, source: { kind: 'im' } } }
  const ctx = {
    tools: { include(value) { ctx.catalog = value } },
    im: {
      sessions: { hosted: id => id === agent.id ? host : undefined },
      sources: { get: id => id === source.id ? source : undefined },
      chat: k => k === key ? chat : undefined,
      async send(k, node, opts) {
        notices.push({ k, node, opts })
        return { status: 'confirmed', message: { chat, text: node.attrs.content, sender: { self: true } } }
      },
    },
    imChat: { source: source.id, turns: new Map([[agent.id, turn]]), room: () => room },
    effect(setup) { disposers.push(setup()) },
    get: name => services[name],
    on(name, fn, opts) { listeners[name] = fn; if (name === 'im/message') assert.equal(opts.prepend, true) },
    logger: { warn() {} },
  }
  function command(text, overrides = {}) {
    const event = { message: { ...message(text), ...overrides }, source, async send(node) { replies.push(node.attrs.content); return { status: 'confirmed' } } }
    return listeners['im/message'](event, () => 'pass')
  }
  async function run(group, action, data = {}, extra = {}) {
    const tool = ctx.catalog.get(`invest_${group}`)
    const result = await tool.execute({ action, data, ...extra }, { agent, signal: AbortSignal.timeout(5000) })
    assert.deepEqual(tool.output.render({}, result), [{ type: 'text', text: result }])
    return JSON.parse(result)
  }
  const close = () => { while (disposers.length) disposers.pop()() }
  return { ctx, source, chat, agent, host, turn, claimed, services, listeners, room, notices, replies, message, command, run, close }
}

async function server(t, respond) {
  const dir = await scratch(t), calls = []
  const http = createServer(async (req, res) => {
    let raw = ''
    req.setEncoding('utf8')
    for await (const chunk of req) raw += chunk
    const body = JSON.parse(raw)
    calls.push({ path: req.url, body, method: req.method, headers: req.headers })
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    if (respond) return respond(req.url, res, body)
    const result = req.url === '/v1/preview' ? { ticket, action: body.action, effect: { warnings: ['公开前核对'] },
      expires_at: new Date(Date.now() + 900_000).toISOString(), data: body.data } : { id: 'formal' }
    res.end(JSON.stringify({ ok: true, result }))
  })
  http.listen(0, '127.0.0.1')
  await once(http, 'listening')
  t.after(() => new Promise(resolve => { http.close(resolve); http.closeAllConnections() }))
  const clientFile = join(dir, 'client.json')
  const account = { bot, peer, token, url: `http://127.0.0.1:${http.address().port}` }
  await writeFile(clientFile, JSON.stringify(account), { mode: 0o600 })
  return { dir, calls, account, clientFile }
}

async function mount(t, clientFile, opts = {}, bundle = plugin) {
  const f = fixture()
  t.after(f.close)
  await bundle.apply(f.ctx, { enabled: true, clientFile, ...opts })
  f.listeners['agent/inbox/claimed'](f.claimed)
  return f
}

test('默认关闭。检查模式不碰配对文件。拒绝重定向地址、符号链接和宽权限', async t => {
  const f = fixture()
  await plugin.apply(f.ctx)
  f.services.cmdlineArgs.get = () => ['--doctor']
  await plugin.apply(f.ctx, { enabled: true, notifications: true })
  assert.equal(f.ctx.catalog, undefined)
  const { account, dir, clientFile } = await server(t)
  const invalid = path => assert.rejects(plugin.apply(fixture().ctx, { enabled: true, clientFile: path }), /客户端文件/)
  await invalid('client.json')
  if (process.getuid) {
    const link = join(dir, 'link')
    await symlink(clientFile, link)
    await invalid(link)
    await chmod(clientFile, 0o644)
    await invalid(clientFile)
    await chmod(clientFile, 0o600)
  }
  for (const patch of [{ url: 'http://localhost:8787' }, { url: 'http://127.0.0.1:8787/a' }, { url: 'http://127.0.0.1:8787@other.invalid' },
    { url: 'http://127.0.0.1:65536' }, { token: 'short' }, { peer: 'group:other' }, { bot: 'other' }]) {
    await writeFile(clientFile, JSON.stringify({ ...account, ...patch }))
    await invalid(clientFile)
  }
})

test('原生八组工具只允许当前本人会话，撤下、子代理、人工注入、计划唤醒和旧触发均失效', async t => {
  const { clientFile, calls } = await server(t)
  const f = await mount(t, clientFile)
  const { agent, ctx, host, turn, listeners } = f
  const tools = ctx.catalog.getAll(agent)
  assert.deepEqual(tools.map(t => t.name), names.map(n => `invest_${n}`))
  assert.equal(f.services.begin, undefined)
  assert.equal(ctx.catalog.getAll({ ...agent }).length, 0)
  assert.equal(JSON.parse(await tools[0].execute({ action: 'system.status' }, {})).ok, false)
  for (const [obj, field, wrong] of [[agent.session.header, 'parentSession', 'parent'], [agent, 'status', 'idle'],
    [host, 'chat', 'group:other'], [host, 'owner', 'other'], [host, 'sessionId', 'other'], [turn, 'number', 2],
    [turn, 'messageId', 'old'], [turn.trigger.sender, 'id', 'other'], [turn.trigger.sender, 'isBot', true],
    [turn.trigger, 'via', 'self'], [turn.trigger, 'referrer', undefined], [f.chat.ref, 'type', 'group'],
    [f.chat, 'bot', 'qq:other'], [f.source, 'writable', false], [f.source, 'chats', ['group:other']]]) {
    const previous = obj[field]
    obj[field] = wrong
    assert.equal((await f.run('market', 'system.status')).ok, false, field)
    obj[field] = previous
  }
  for (const kind of ['schedule', 'agent-message', 'user']) {
    listeners['agent/inbox/claimed']({ ...f.claimed, message: { id: 'question', source: { kind } } })
    assert.equal(ctx.catalog.getAll(agent).length, 0)
    assert.equal((await f.run('market', 'system.status')).ok, false)
  }
  listeners['agent/inbox/claimed'](f.claimed)
  listeners['agent/status']({ agent, status: 'idle' })
  assert.equal(ctx.catalog.getAll(agent).length, 0)
  listeners['agent/inbox/claimed'](f.claimed)
  f.close()
  assert.equal((await f.run('market', 'system.status')).ok, false)
  assert.equal(calls.length, 0)
})

test('模型无法选择身份、实例、地址和确认路由。保留研究范围、持仓范围和嵌套业务字段', async t => {
  const { clientFile, calls } = await server(t)
  const f = await mount(t, clientFile)
  for (const action of ['confirm', 'watch.pending', 'watch.delivered', 'system.confirm', 'journal.choice', 'system.status/../confirm']) {
    assert.equal((await f.run('market', action)).ok, false)
  }
  for (const field of ['actor', 'peer', 'bot', 'scope', 'instance', 'base_url', 'url', 'confirm', 'ticket', 'token', 'clientFile', '__proto__']) {
    assert.equal((await f.run('market', 'system.status', {}, { [field]: 'x' })).ok, false)
    assert.equal((await f.run('market', 'market.ingest', { rows: [{ [field]: 'x' }] })).ok, false)
  }
  assert.equal((await f.run('market', 'market.ingest', { rows: [{ source: 'https://example.invalid' }] })).ok, false)
  assert.equal(calls.length, 0)
  const data = { rows: [{ kind: 'holdings', scope: 'partial', components: [{ weight: '1.23' }] }] }
  assert.equal((await f.run('market', 'market.ingest', data)).ok, true)
  assert.deepEqual(calls[0].body, { actor: identity, action: 'market.ingest', data })
  assert.equal((await f.run('strategy', 'study.trial', { scope: '只观察设备行业' })).ok, true)
  assert.equal((await f.run('strategy', 'research.activate', { id: 'new', version: 1 })).ok, true)
  assert.equal(calls.at(-1).body.data.confirm, '启用')
  const preview = await f.run('watch', 'publication.publish', { mode: 'notes' })
  assert.deepEqual(preview.result.effect.warnings, ['公开前核对'])
  for (const call of calls) {
    assert.equal(call.method, 'POST')
    assert.equal(call.path, '/v1/preview')
    assert.equal(call.headers.authorization, `Bearer ${token}`)
    assert.equal(call.headers.origin, undefined)
    assert.equal(call.headers['sec-fetch-site'], undefined)
  }
})

test('命令仅接受绑定本人新发的完整纯文本，引用、转发和伪造身份均无请求', async t => {
  const { clientFile, calls } = await server(t)
  const f = await mount(t, clientFile)
  const line = `/invest-confirm ${ticket}`
  for (const text of ['确认', `/invest-confirm ${ticket} 其他`, ` ${line}`, `${line}\n`, line.toUpperCase()]) {
    assert.equal(await f.command(text), 'pass')
  }
  for (const override of [{ sender: { id: 'other' } }, { sender: { id: peer, self: true } },
    { chat: { ...f.chat, ref: { type: 'group', id: chatId } } }, { quote: { id: 'q' } },
    { content: { type: 'forward' } }, { content: f.message('其他').content }, { key: 'invented' },
    { referrer: { chatType: 'group', chatId, msg_id: 'sample' } }]) await f.command(line, override)
  assert.equal(calls.length, 0)
  assert.deepEqual(f.replies, [])
  assert.equal((await f.command(line)).kind, 'handled')
  await f.command(`/invest-cancel ${ticket}`)
  assert.deepEqual(calls.map(c => c.path), ['/v1/confirm', '/v1/cancel'])
  for (const call of calls) assert.deepEqual(call.body, { actor: identity, ticket })
  assert.match(f.replies[0], /formal/)
  assert.match(f.replies[1], /已取消/)
})

test('预演已过期、回显内容不符或缺少影响时不展示确认命令', async t => {
  const changes = [{ expires_at: '2000-01-01T00:00:00Z' }, { data: { changed: true } }, { effect: null }]
  const { clientFile } = await server(t, (_, res, body) => {
    const result = { ticket, action: body.action, effect: {}, data: body.data,
      expires_at: new Date(Date.now() + 900_000).toISOString(), ...changes.shift() }
    res.end(JSON.stringify({ ok: true, result }))
  })
  const f = await mount(t, clientFile)
  for (let i = 0; i < 3; i++) {
    const reply = await f.run('decision', 'journal.choice', { words: '观察' })
    assert.equal(reply.ok, false)
    assert.equal(reply.commands, undefined)
  }
})

test('回环客户端拒绝重定向、异常响应和凭据回显', async t => {
  const { clientFile, calls } = await server(t, (_, res, body) => {
    switch (body.data.i) {
      case 1: res.writeHead(307, { Location: '/v1/confirm' }); break
      case 2: res.write('x'.repeat(2 * 1024 * 1024 + 1)); break
      case 3: res.write(JSON.stringify({ ok: true, result: { token } })); break
      case 4: res.writeHead(403); res.write(JSON.stringify({ ok: false, error: token })); break
      default: res.write('incomplete')
    }
    res.end()
  })
  const f = await mount(t, clientFile)
  for (const i of [0, 1, 2, 3, 4]) {
    const value = await f.run('market', 'system.status', { i })
    assert.equal(value.ok, false)
    assert.ok(!value.error.includes(token))
  }
  assert.deepEqual(calls.map(c => c.path), Array(5).fill('/v1/read'))
})

test('通知只送绑定私聊。关闭、离线或错配不发送，回执丢失只补登记，重启也不重复发', async t => {
  let item = { id: noticeId, text: '复查已到期' }, attempts = 0
  const { clientFile, calls } = await server(t, (path, res, body) => {
    if (path === '/v1/pending') return res.end(JSON.stringify({ ok: true, result: { items: item ? [item] : [] } }))
    if (attempts++ === 0) return res.end(JSON.stringify({ ok: false, error: '未登记' }))
    res.end(JSON.stringify({ ok: true, result: { id: body.id } }))
  })
  const f = await mount(t, clientFile, { notifications: true })
  assert.equal(typeof f.services.begin, 'function')
  const signal = new AbortController().signal
  const check = async (channel = true) => poll(f.ctx, await connect(clientFile, signal), clientFile, signal, () => channel)
  await check(false)
  f.room.data.proactive = false
  await check()
  f.room.data.proactive = true
  f.services.satori.bots[0].status = 0
  await check()
  f.services.satori.bots[0].status = 1
  assert.equal(calls.length, 0)
  await assert.rejects(check())
  assert.deepEqual(f.notices, [{ k: key, node: { type: 'text', attrs: { content: item.text }, children: [] },
    opts: { operationId: `invest-notify:${noticeId}` } }])
  await check()
  assert.equal(f.notices.length, 1)
  assert.deepEqual(calls.map(c => c.path), ['/v1/pending', '/v1/delivered', '/v1/pending', '/v1/delivered'])
  assert.deepEqual(calls[0].body, { actor: identity })
  assert.deepEqual(calls[1].body, { actor: identity, id: noticeId })
  item = null
  await check()
  assert.equal(f.notices.length, 1)
})

test('发送未确认、部分送达或渠道不符，均不自动重发或登记', async t => {
  const { dir } = await server(t)
  const f = fixture(), signal = new AbortController().signal
  let sent = 0
  for (const [i, status] of ['failed', 'uncertain', 'partial', 'confirmed'].entries()) {
    const client = {
      bot, key, matches: () => false,
      pending: async () => ({ ok: true, result: { items: [{ id: `${i}`.repeat(32), text: '模拟提示' }] } }),
      delivered: () => assert.fail('未送达不能登记'),
    }
    f.ctx.im.send = async () => { sent++; return { status } }
    const attempt = () => poll(f.ctx, client, join(dir, 'client.json'), signal, () => true)
    await assert.rejects(attempt())
    await attempt()
    assert.equal(sent, i + 1)
  }
})

function isolated(dir) {
  return {
    HOME: dir, PATH: process.env.PATH, TMPDIR: dir, PYTHONUTF8: '1',
    npm_config_cache: join(dir, 'cache'), npm_config_userconfig: join(dir, 'npmrc'),
    npm_config_globalconfig: join(dir, 'global-npmrc'), npm_config_update_notifier: 'false',
  }
}

async function backend(t) {
  const dir = await scratch(t)
  const data = join(dir, 'instance'), env = isolated(dir)
  const args = ['-B', '-m', 'backend']
  const cli = (action, extra = [], input = '') => execFileSync('python3', [...args, action, '--data-dir', data, ...extra], { cwd: root, env, input })
  cli('init')
  const server = spawn('python3', [...args, 'serve', '--data-dir', data, '--port', '0'], { cwd: root, env })
  t.after(async () => {
    if (server.exitCode === null) {
      const exit = once(server, 'exit')
      server.kill('SIGTERM')
      await exit
    }
    assert.equal(server.exitCode, 0)
  })
  const lines = createInterface({ input: server.stdout })
  const [first] = await once(lines, 'line', { signal: AbortSignal.timeout(8000) })
  lines.close()
  const port = /http:\/\/127\.0\.0\.1:(\d+)/.exec(first)?.[1]
  assert.ok(port)
  cli('pair', ['--port', port], JSON.stringify({ bot, peer }))
  return { cli, clientFile: join(data, 'client.json') }
}

test('直连临时 Python 实例，核对完整目录、预演、正式编号、重复确认、盲复盘、取消和吊销', async t => {
  const { cli, clientFile } = await backend(t)
  const f = await mount(t, clientFile)
  const { result } = await f.run('market', 'system.catalog')
  const echo = await server(t)
  const probe = await mount(t, echo.clientFile)
  const observed = { read: [], preview: [] }
  for (const tool of probe.ctx.catalog.getAll(probe.agent)) {
    for (const action of tool.parameters.properties.action.enum) {
      const value = await probe.run(tool.name.slice('invest_'.length), action)
      assert.equal(value.ok, true, action)
      const { path, body } = echo.calls.at(-1)
      assert.equal(body.action, action)
      observed[path.slice('/v1/'.length)].push(action)
    }
  }
  assert.deepEqual(observed.read.sort(), result.read)
  assert.deepEqual(observed.preview.sort(), result.preview)
  const data = { stage: 'hold', assets: ['示例设备'], words: '等待交付', materials: '周报缺少验收资料', check_date: '2000-01-01' }
  const draft = await f.run('decision', 'journal.choice', data)
  assert.equal(draft.result.effect.append.words, data.words)
  const entries = async () => (await f.run('decision', 'journal.entries')).result.entries
  assert.deepEqual(await entries(), [])
  await f.command(draft.commands[0])
  const [entry] = await entries()
  assert.match(f.replies[0], new RegExp(entry.id))
  await f.command(draft.commands[0])
  assert.match(f.replies[1], /未受理/)
  const blind = await f.run('review', 'journal.blind', { id: entry.id })
  assert.equal(blind.result.materials, data.materials)
  assert.ok(!('words' in blind.result))
  const second = await f.run('decision', 'journal.choice', data)
  await f.command(second.commands[1])
  await f.command(second.commands[0])
  assert.match(f.replies[2], /已取消/)
  assert.match(f.replies[3], /未受理/)
  assert.equal((await entries()).length, 1)
  const notify = await f.run('watch', 'watch.notify', { enabled: true })
  assert.equal((await f.run('watch', 'watch.list')).result.enabled, false)
  await f.command(notify.commands[0])
  assert.equal((await f.run('watch', 'watch.list')).result.enabled, true)
  cli('tick')
  const sender = await mount(t, clientFile, { notifications: true })
  await sender.services.begin()
  assert.equal(sender.notices.length, 1)
  assert.equal(sender.notices[0].k, key)
  const [notice] = (await f.run('watch', 'watch.inbox')).result.items
  assert.ok(notice.delivered_at)
  assert.equal(notice.acked_at, null)
  sender.close()

  const proposal = await f.run('strategy', 'research.propose', { title: '核查交付', statement: '只使用已验收的资料' })
  await f.command(proposal.commands[0])
  const { latest } = (await f.run('research', 'research.list')).result.rules[0]
  const rules = async () => (await f.run('research', 'research.state')).result.rules
  const activate = await f.run('strategy', 'research.activate', { id: latest.id, version: latest.version })
  assert.deepEqual(await rules(), [])
  await f.command(activate.commands[0])
  const [rule] = await rules()
  assert.equal(rule.id, latest.id)
  const disable = await f.run('strategy', 'research.disable', { id: rule.id, version: rule.version })
  await f.command(disable.commands[0])
  assert.deepEqual(await rules(), [])

  // 临时实例只开私有端口。验证确认前后独立摘要的整版替换，不向外部署。
  const notes = [{ kind: 'research', date: '2020-01-01', title: '设备交付', summary: '关注订单是否按期验收。' }]
  const publish = await f.run('watch', 'publication.publish', { version: 0, mode: 'notes', notes })
  assert.ok(publish.result.effect.warnings.length)
  const state = async () => (await f.run('watch', 'publication.state')).result
  assert.equal((await state()).snapshot.mode, 'off')
  await f.command(publish.commands[0])
  assert.deepEqual((await state()).snapshot.notes, notes)
  const withdraw = await f.run('watch', 'publication.withdraw', { version: (await state()).version })
  await f.command(withdraw.commands[0])
  assert.equal((await state()).snapshot.mode, 'off')
  cli('revoke')
  assert.equal((await f.run('market', 'system.status')).ok, false)
})

async function install(t) {
  const dir = await scratch(t), env = isolated(dir)
  const npm = (...args) => execFileSync('npm', [...args, '--ignore-scripts', '--offline', '--no-audit', '--no-fund'], { env, cwd: dir, encoding: 'utf8' })
  const [pack] = JSON.parse(npm('pack', join(root, 'plugin'), '--json'))
  const paths = pack.files.map(file => file.path)
  assert.ok(paths.includes('cordis.patch.yml'))
  assert.ok(paths.every(file => /^(package\.json|cordis\.patch\.yml|README\.md|LICENSE|src\/(?:client|index|notifications|tools)\.mjs)$/.test(file)))
  npm('install', join(dir, pack.filename), '--prefix', dir, '--no-package-lock')
  const local = createRequire(join(dir, 'entry.mjs'))
  const manifestPath = local.resolve('dsh-investment-research/package.json')
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'))
  const patch = await readFile(join(dirname(manifestPath), manifest.dsh.bundle.patch), 'utf8')
  assert.match(patch, /name: dsh-investment-research/)
  assert.match(patch, /enabled: false/)
  return import(pathToFileURL(local.resolve(manifest.name)))
}

test('本地离线打包、安装并从安装包加载原生入口', async t => {
  const bundle = await install(t)
  assert.deepEqual(bundle.inject, ['tools', 'im', 'imChat'])
  const { clientFile } = await server(t)
  const f = await mount(t, clientFile, {}, bundle)
  assert.equal((await f.run('market', 'system.catalog')).ok, true)
})

// 可选真实宿主 SDK。仅加载发行版中的 Cordis 和工具注册表，不启动任何用户 profile。
if (process.env.DSH_PLUGIN_TEST_SDK) test('Cordis 挂载、原生 ToolStep 首步截取、工具调用和卸载', async t => {
  const sdk = createRequire(join(process.env.DSH_PLUGIN_TEST_SDK, 'package.json'))
  const load = name => import(pathToFileURL(sdk.resolve(`@deepseek-ai/${name}`)))
  const { Context } = await load('cordis')
  const { scopeTarget } = await load('dsh-scope')
  const { default: Tools, assertObjectJsonSchema } = await load('dsh-tools')
  const { ToolStep } = await load('dsh-tools/pipeline')
  const ctx = new Context(), f = fixture()
  const { clientFile, calls } = await server(t)
  ctx.provide('systemPrompt', { tools() {}, section() {} })
  ctx.provide('im', f.ctx.im)
  ctx.provide('imChat', f.ctx.imChat)
  await ctx.plugin(Tools)
  await ctx.plugin(await load('dsh-tool-registry-native'))
  const bundle = await install(t)
  const mounted = await ctx.plugin(bundle, { enabled: true, clientFile })
  const { agent } = f
  f.ctx.imChat.turns.clear()
  assert.equal(ToolStep.capture(ctx.tools, agent).declarations.length, 0)
  ctx.emit(scopeTarget(agent, agent), 'agent/inbox/claimed', f.claimed)
  const toolStep = ToolStep.capture(ctx.tools, agent)
  assert.equal(toolStep.declarations.length, 8)
  for (const tool of toolStep.declarations) assertObjectJsonSchema(tool.parameters)
  f.ctx.imChat.turns.set(agent.id, f.turn)
  const output = await ctx.tools.execute({ agent, toolStep, signal: AbortSignal.timeout(3000),
    calls: [{ type: 'tool-call', id: 'probe', name: 'invest_market', arguments: '{"action":"system.status","data":{}}' }] })
  assert.equal(JSON.parse(output.results[0].result.value).ok, true)
  assert.equal(calls[0].path, '/v1/read')
  const args = { action: 'market.ingest', data: { rows: [{ kind: 'quote', session: 'close', price: '10.20' }] } }
  const preview = await ctx.tools.execute({ agent, toolStep, signal: AbortSignal.timeout(3000),
    calls: [{ type: 'tool-call', id: 'draft', name: 'invest_market', arguments: JSON.stringify(args) }] })
  const [command] = JSON.parse(preview.results[0].result.value).commands
  assert.deepEqual(calls[1].body.data, args.data)
  const event = { message: f.message(command), source: f.source, send: async () => ({ status: 'confirmed' }) }
  const outcome = await ctx.waterfall('im/message', event, async () => assert.fail('命令不可转交模型'))
  assert.equal(outcome.kind, 'handled')
  assert.equal(calls[2].path, '/v1/confirm')
  ctx.emit('agent/status', { agent, status: 'idle' })
  assert.equal(ToolStep.capture(ctx.tools, agent).declarations.length, 0)
  await mounted.dispose()
  assert.equal(ctx.tools.getAll().length, 0)
})

// 只离线解码合成网关帧，不构造 QQBot，也不启动任何网络连接。
if (process.env.DSH_PLUGIN_TEST_QQ) test('QQ 适配器解码后只接受本人 C2C 新消息', async t => {
  const sdk = createRequire(join(process.env.DSH_PLUGIN_TEST_QQ, 'package.json'))
  const { decodeDispatch } = await import(pathToFileURL(sdk.resolve('@deepseek-ai/cordis-plugin-im-adapter-qq')))
  const { clientFile, calls } = await server(t)
  const f = await mount(t, clientFile)
  const text = `/invest-confirm ${ticket}`
  const botStub = { id: bot, selfId: 'example-bot', session: data => data }
  async function command(type, extra = {}) {
    const data = { id: 'example-message', author: { id: peer, user_openid: peer }, content: text,
      timestamp: '2026-01-01T00:00:00Z', ...extra }
    const [event] = await decodeDispatch(botStub, { op: 0, t: type, s: 1, d: data })
    const m = event.message
    const chat = { bot, ref: m.chat, key: `${bot}|${m.chat.id}`, source: f.source.id }
    await f.command(text, { ...m, chat, key: `${bot}|${m.id}` })
  }
  await command('GROUP_AT_MESSAGE_CREATE', { group_openid: peer, author: { member_openid: peer } })
  await command('C2C_MESSAGE_CREATE', { message_scene: { ext: ['ref_msg_idx=quoted'] } })
  await command('C2C_MESSAGE_CREATE', { author: { id: 'stranger', user_openid: 'stranger' } })
  assert.equal(calls.length, 0)
  await command('C2C_MESSAGE_CREATE')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].path, '/v1/confirm')
  assert.deepEqual(calls[0].body, { actor: identity, ticket })
})
