import { constants } from 'node:fs'
import { open } from 'node:fs/promises'
import { request } from 'node:http'
import { isAbsolute } from 'node:path'

// 本地管理员提供文件位置。只在插件启动时装入一个实例，变更配对须重新加载。
async function credentials(path) {
  if (!isAbsolute(path)) throw Error()
  const file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size > 4096 || info.nlink !== 1) throw Error()
    if (process.getuid && (info.uid !== process.getuid() || ![0o400, 0o600].includes(info.mode & 0o777))) throw Error()
    const { url, token, bot, peer } = JSON.parse(await file.readFile('utf8'))
    if (![url, token, bot, peer].every(field => typeof field === 'string')) throw Error()
    const port = Number(/^http:\/\/127\.0\.0\.1:([1-9]\d{0,4})$/.exec(url)?.[1])
    if (!port || port > 65535 || !/^[A-Za-z0-9_-]{43}$/.test(token) ||
        !/^qq:[A-Za-z0-9_-]{1,196}$/.test(bot) || !/^[A-Za-z0-9_-]{1,200}$/.test(peer)) throw Error()
    return { port, token, bot, peer }
  } finally {
    await file.close()
  }
}

const MAX_RESPONSE = 2 * 1024 * 1024

// 只连 IPv4 回环，不经过全局代理，不跟随重定向，不重试可能已经生效的请求。
function post(port, token, path, payload, signal) {
  return new Promise((resolve, reject) => {
    const body = Buffer.from(JSON.stringify(payload))
    if (body.length > 1024 * 1024) throw Error()
    const req = request({
      method: 'POST', hostname: '127.0.0.1', port, path, agent: false, signal,
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'Content-Length': body.length },
    }, async response => {
      try {
        const status = response.statusCode
        if ((status !== 200 && (status < 400 || status >= 500)) ||
            !/^application\/json(?:;|$)/i.test(response.headers['content-type'] ?? '')) throw Error()
        const chunks = []
        let size = 0
        for await (const chunk of response) {
          if ((size += chunk.length) > MAX_RESPONSE) throw Error()
          chunks.push(chunk)
        }
        const value = JSON.parse(Buffer.concat(chunks).toString('utf8'))
        if (value?.ok === false && typeof value.error === 'string') {
          resolve({ ok: false, error: value.error.replaceAll(token, '[已隐藏]').slice(0, 500) })
        } else if (status === 200 && value?.ok === true && Object.hasOwn(value, 'result')) {
          if (JSON.stringify(value.result).includes(token)) throw Error()
          resolve({ ok: true, result: value.result })
        } else throw Error()
      } catch {
        response.destroy()
        reject(Error())
      }
    })
    req.on('error', reject)
    req.end(body)
  })
}

export async function connect(path, lifetime) {
  const { bot, peer, token, port } = await credentials(path).catch(() => {
    throw Error('请核对投资研究客户端文件的路径、权限和配对信息。')
  })
  const chatId = `user:${peer}`
  const key = `${bot}|${chatId}`
  const actor = { bot, peer, scope: 'private' }
  const call = (route, fields, signal = lifetime) => {
    const deadline = AbortSignal.any([lifetime, signal, AbortSignal.timeout(15_000)])
    deadline.throwIfAborted()
    return post(port, token, `/v1/${route}`, { actor, ...fields }, deadline)
  }
  return {
    bot, peer, key, chatId,
    matches: chat => chat?.key === key && chat.bot === bot && chat.ref?.type === 'direct' &&
      chat.ref.id === chatId && !chat.ref.parent,
    read: (action, data, signal) => call('read', { action, data }, signal),
    preview: (action, data, signal) => call('preview', { action, data }, signal),
    confirm: ticket => call('confirm', { ticket }),
    cancel: ticket => call('cancel', { ticket }),
    pending: () => call('pending', {}),
    delivered: id => call('delivered', { id }),
  }
}
