import { constants } from 'node:fs'
import { lstat, mkdir, open } from 'node:fs/promises'
import { dirname, join } from 'node:path'

function ready(ctx, client, channel) {
  if (!channel() || ctx.imChat.room(client.key).data.proactive === false) return false
  const bots = ctx.get('satori')?.bots?.filter(bot => bot.id === client.bot)
  return bots?.length === 1 && bots[0].platform === 'qq' && bots[0].status === 1 &&
    !!bots[0].adapter?.sessionId && !!bots[0].selfId
}

// 在发送之前取得独占标记。若进程崩溃或平台结果不明，空文件保留给本人核对。
// 有 confirmed 标记但后台尚未登记时，只补交送达回执。文件不含消息或配对信息。
async function claim(directory, id) {
  await mkdir(directory, { mode: 0o700, recursive: true })
  const info = await lstat(directory)
  if (!info.isDirectory() || (process.getuid && (info.uid !== process.getuid() || info.mode & 0o077))) throw Error()
  const path = join(directory, id)
  try {
    return { file: await open(path, 'wx', 0o600) }
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
    const file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
    try {
      const state = await file.stat()
      return { confirmed: state.isFile() && state.size === 9 && await file.readFile('utf8') === 'confirmed' }
    } finally {
      await file.close()
    }
  }
}

async function publish(ctx, client, id, text) {
  let timer
  try {
    const timeout = new Promise(resolve => {
      timer = setTimeout(resolve, 30_000)
      timer.unref()
    })
    const result = await Promise.race([timeout, ctx.im.send(client.key, {
      type: 'text', attrs: { content: text }, children: [],
    }, { operationId: `invest-notify:${id}` })])
    return result?.status === 'confirmed' && !result.error && !result.dropped &&
      client.matches(result.message?.chat) && result.message.sender?.self === true && result.message.text === text
  } finally {
    clearTimeout(timer)
  }
}

export async function poll(ctx, client, path, signal, channel) {
  const permitted = () => !signal.aborted && ready(ctx, client, channel)
  if (!permitted()) return
  const pending = await client.pending()
  if (!pending.ok || !Array.isArray(pending.result?.items)) throw Error()
  for (const item of pending.result.items) {
    const { id, text } = item ?? {}
    if (!permitted()) return
    if (typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id) ||
        typeof text !== 'string' || !text.trim() || text.length > 1200) continue
    const { file, confirmed } = await claim(join(dirname(path), 'notification-claims'), id)
    if (!file && !confirmed) continue
    if (file) {
      try {
        if (!permitted()) return
        if (!await publish(ctx, client, id, text)) throw Error()
        await file.writeFile('confirmed')
        await file.sync()
      } finally {
        await file.close()
      }
    }
    if (!signal.aborted) {
      const ack = await client.delivered(id)
      if (!ack.ok || ack.result?.id !== id) throw Error()
    }
    // 每轮至多一条，下一轮重新向后台核对通知开关及待发状态。
    return
  }
}

export function startNotifications(ctx, client, path, signal, channel) {
  let timer, stopped = false
  async function check() {
    if (stopped || signal.aborted) return
    try {
      await poll(ctx, client, path, signal, channel)
    } catch {
      if (!stopped) ctx.logger.warn('投资提醒未取得完整回执。请核对私聊、收件箱和本机送达标记。')
    }
    if (!stopped && !signal.aborted) {
      timer = setTimeout(check, 60_000)
      timer.unref()
    }
  }
  const host = ctx.get('appReady')
  const off = host?.onReady(check)
  if (!host) void check()
  return () => {
    stopped = true
    off?.()
    clearTimeout(timer)
  }
}
