import { connect } from './client.mjs'
import { registry } from './tools.mjs'
import { startNotifications } from './notifications.mjs'

export const name = 'investment-research'
export const inject = ['tools', 'im', 'imChat']

const admitted = (list, value) => list === undefined || (Array.isArray(list) && (!list.length || list.includes(value)))

function ownerChannel(ctx, client, chat) {
  const sourceId = ctx.imChat.inputSource ?? ctx.imChat.source
  if (!sourceId || !client.matches(chat) || chat.source !== sourceId) return false
  const source = ctx.im.sources.get(sourceId)
  return source?.id === sourceId && source.writable === true && [client.bot, '*'].includes(source.bot) &&
    admitted(source.chats, client.chatId) && admitted(source.users, client.peer)
}

function fromOwner(ctx, client, message) {
  const { chat, sender, via, referrer } = message ?? {}
  return ownerChannel(ctx, client, chat) && via !== 'self' && sender?.id === client.peer && !sender.self && !sender.isBot &&
    referrer?.chatType === 'direct' && referrer.chatId === client.chatId && !!referrer.msg_id &&
    message.key === `${client.bot}|${referrer.msg_id}`
}

function bindTurns(ctx, client, lifetime) {
  // DSH 在 inbox/claimed 之后、pre-step 之前截取工具列表。QQ 会话插件到
  // pre-step 才会给本轮绑定 trigger。先按收件箱与独立会话筛选，执行时核对原消息。
  const active = new WeakMap()
  ctx.on('agent/inbox/claimed', ({ agent, turn, message }) => {
    if (message.source?.kind === 'im') active.set(agent, { turn, messageId: message.id })
    else active.delete(agent)
  })
  ctx.on('agent/status', ({ agent, status }) => { if (status === 'idle') active.delete(agent) })
  ctx.on('agent/disposed', ({ agent }) => { active.delete(agent) })
  const visible = agent => {
    if (!active.get(agent)?.messageId || lifetime.aborted || agent.status !== 'running' ||
        !agent.session?.header || agent.session.header.parentSession) return false
    const host = ctx.im.sessions.hosted(agent.id)
    return host?.sessionId === agent.id && host.owner === ctx.imChat.source && host.chat === client.key
  }
  const allowed = agent => {
    if (!visible(agent)) return false
    const step = active.get(agent)
    const current = ctx.imChat.turns.get(agent.id)
    return current?.number === step.turn && current.messageId === step.messageId && fromOwner(ctx, client, current.trigger)
  }
  return { visible, allowed }
}

function plainText(node) {
  if (node?.type === 'text' && !node.children?.length) return node.attrs?.content
  if (['message', 'p'].includes(node?.type) && node.children?.length === 1) return plainText(node.children[0])
}

function receipt(verb, reply) {
  if (!reply.ok) return `后台未受理。${reply.error}`
  if (verb === 'cancel') return '本次预演已取消。'
  const text = JSON.stringify(reply.result)
  if (text.length <= 1200) return `已确认。请以本次回执的正式编号为准。\n${text}`
  const ids = Object.entries(reply.result ?? {}).filter(([key, value]) =>
    /^(?:[a-z_]+_)?(?:id|version)$/.test(key) && ['string', 'number'].includes(typeof value))
  return `已确认。请另行查询完整记录。\n${JSON.stringify(Object.fromEntries(ids)).slice(0, 1000)}`
}

function bindCommands(ctx, client, lifetime) {
  ctx.on('im/message', async (event, next) => {
    const message = event.message
    const match = /^\/invest-(confirm|cancel) ([0-9a-f]{24})$/.exec(message?.text)
    if (!match) return next()
    const handled = { kind: 'handled', by: name }
    if (lifetime.aborted || !fromOwner(ctx, client, message) || event.source?.writable !== true ||
        event.source.id !== message.chat.source || ![client.bot, '*'].includes(event.source.bot) ||
        message.quote || plainText(message.content) !== message.text) return handled

    const [, verb, ticket] = match
    let text
    try {
      const reply = await (verb === 'confirm' ? client.confirm(ticket) : client.cancel(ticket))
      text = receipt(verb, reply)
    } catch {
      text = '未能核实操作结果。请先查询记录，避免重复提交。'
    }
    try {
      if (!lifetime.aborted && fromOwner(ctx, client, message)) {
        const result = await event.send({ type: 'text', attrs: { content: text }, children: [] }, {
          referrer: message.referrer, operationId: `invest-reply:${message.key}`,
        })
        if (result?.status !== 'confirmed') throw Error()
      }
    } catch {
      ctx.logger.warn('投资研究回执发送结果不明。请在本人私聊中重新查询记录。')
    }
    return handled
  }, { prepend: true })
}

export async function apply(ctx, config = {}) {
  if (config.enabled !== true || ctx.get('cmdlineArgs')?.get().includes('--doctor')) return
  const lifetime = new AbortController()
  ctx.effect(() => () => lifetime.abort())
  const client = await connect(config.clientFile, lifetime.signal)
  const access = bindTurns(ctx, client, lifetime.signal)
  ctx.tools.include(registry(client, access))
  bindCommands(ctx, client, lifetime.signal)
  if (config.notifications === true) {
    ctx.effect(() => startNotifications(ctx, client, config.clientFile, lifetime.signal,
      () => ownerChannel(ctx, client, ctx.im.chat(client.key))))
  }
}
