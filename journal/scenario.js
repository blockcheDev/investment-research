import { icon } from './motion.js'

// 服务返回整数分的十进制字符串。直接转为 BigInt，避免大额数值在显示前丢失精度。
export function amounts(cents) {
  function read(value) {
    if (typeof value !== 'string' || !/^-?\d+$/.test(value)) throw new Error('金额格式异常，请重新比较。')
    return BigInt(value)
  }
  function outcome({ hold, reduce, difference }) {
    return { hold: read(hold), reduce: read(reduce), difference: read(difference) }
  }
  return {
    value: read(cents.value), proceeds: read(cents.proceeds), fee: read(cents.fee), uncertain: cents.uncertain,
    down: outcome(cents.down), flat: outcome(cents.flat), up: outcome(cents.up)
  }
}

export function money(cents, sign = false) {
  const value = cents < 0n ? -cents : cents
  const integer = (value / 100n).toLocaleString('en-US')
  const prefix = cents < 0n ? '−' : sign && cents > 0n ? '+' : ''
  return `${prefix}${integer}.${String(value % 100n).padStart(2, '0')}`
}

function el(tag, text, style) {
  const element = document.createElement(tag)
  if (text) element.textContent = text
  if (style) element.className = style
  return element
}

function time(instant) {
  const date = new Date(instant)
  const offset = -date.getTimezoneOffset()
  const local = new Date(date.getTime() + offset * 60000).toISOString().slice(0, 19).replace('T', ' ')
  const zone = String(Math.floor(Math.abs(offset) / 60)).padStart(2, '0') + ':' + String(Math.abs(offset) % 60).padStart(2, '0')
  return `${local} UTC${offset < 0 ? '−' : '+'}${zone}`
}

export function validAt(asset, date) {
  const day = new Date(date.getTime() + 8 * 3600000).toISOString().slice(0, 10)
  return asset.valid_from <= day && (!asset.valid_to || day <= asset.valid_to)
}

function input(parent, name, initial = '', mode = 'decimal') {
  const label = el('label', name)
  const field = el('input')
  if (mode === 'time') field.type = 'datetime-local'
  else field.inputMode = mode
  field.autocomplete = 'off'
  field.value = initial
  label.append(field)
  parent.append(label)
  return field
}

function panelHead(title, symbol, target, text) {
  const top = el('div', '', 'sc-panel-head')
  const heading = el('h2', title)
  heading.prepend(icon(symbol, 21))
  const jump = el('button', text, 'sc-jump')
  jump.type = 'button'
  jump.append(icon('arrow', 16))
  jump.onclick = () => {
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
  }
  top.append(heading, jump)
  return top
}

// 大数在窄屏优先从千位分隔符处折行，复制时仍是完整读数。
function amountText(tag, value, sign = false) {
  const parts = money(value, sign).split(',')
  const text = el(tag, parts.shift())
  for (const part of parts) text.append(',', el('wbr'), part)
  return text
}

const series = [['hold', '保持'], ['reduce', '减持'], ['difference', '减持 − 保持']]

// 三组柱用同一零轴和同一绝对值上限。只有绘图坐标使用浮点数，读数始终取服务端的整数分。
function column(key, value, scale) {
  const bar = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  bar.setAttribute('class', `sc-${key}`)
  bar.setAttribute('viewBox', '0 -100 24 200')
  bar.setAttribute('preserveAspectRatio', 'none')
  const extent = scale ? Number(value) / Number(scale) * 100 : 0
  const segment = document.createElementNS(bar.namespaceURI, 'rect')
  segment.setAttribute('x', 0)
  segment.setAttribute('y', Math.min(0, -extent))
  segment.setAttribute('width', 24)
  segment.setAttribute('height', Math.abs(extent))
  segment.setAttribute('rx', 3)
  bar.append(segment)
  return bar
}

function chart(currency, percent, data) {
  const outcomes = [data.down, data.flat, data.up]
  const scale = outcomes.flatMap(result => Object.values(result)).reduce((max, n) => {
    const abs = n < 0n ? -n : n
    return abs > max ? abs : max
  }, 0n)
  const table = el('table', '', 'sc-chart')
  const caption = el('caption', `相对参考价的净变动 · ${currency}`)
  table.append(caption)
  const head = table.createTHead().insertRow()
  for (const label of ['情景', `跌 ${percent}%`, '持平', `涨 ${percent}%`]) {
    const th = el('th', label)
    th.scope = 'col'
    head.append(th)
  }
  const plot = table.createTBody().insertRow()
  plot.className = 'sc-plot'
  plot.setAttribute('aria-hidden', 'true')
  const axis = el('div', '', 'sc-axis')
  const bound = scale ? money(scale) : ''
  const compact = bound.length > 8
  if (compact) caption.append(el('small', `纵轴范围 ±${bound}`))
  const axisTick = sign => scale ? sign + (compact ? '' : bound) : ''
  axis.append(el('span', axisTick('+')), el('span', '0'), el('span', axisTick('−')))
  plot.insertCell().append(axis)
  for (const result of outcomes) {
    const group = el('div', '', 'sc-bars')
    for (const [key] of series) group.append(column(key, result[key], scale))
    plot.insertCell().append(group)
  }
  const body = table.createTBody()
  for (const [key, label] of series) {
    const row = body.insertRow()
    row.className = `sc-${key}`
    const th = el('th', label)
    th.scope = 'row'
    row.append(th)
    for (const result of outcomes) row.append(amountText('td', result[key], true))
  }
  return table
}

function results(parent, currency, percent, data) {
  const amounts = el('div', '', money(data.value).length > 10 ? 'sc-amounts sc-large' : 'sc-amounts')
  for (const [name, value] of [['所选市值', data.value], ['减持后新增现金', data.proceeds]]) {
    const group = el('div')
    group.append(el('small', `${name} · ${currency}`), amountText('b', value))
    amounts.append(group)
  }
  const { down, up } = data
  const downText = down.difference > 0n ? `少亏 ${money(down.difference)}` :
    down.difference === 0n ? '两种方案相同' : `仍多亏 ${money(-down.difference)}`
  const upText = up.difference === 0n ? '两种方案相同' : `少赚 ${money(-up.difference)}`
  const explainer = el('p', '', 'sc-story')
  explainer.append(`一起跌 ${percent}% 时，减持后`, el('strong', downText), `。一起涨 ${percent}% 时，减持后`,
    el('strong', upText), `。已扣总费用 ${money(data.fee)}。`)
  parent.replaceChildren(amounts, chart(currency, percent, data), explainer)
  if (data.uncertain) parent.append(el('p', '有拟减项目没填可用数量。比较以能够卖出为前提。', 'sc-warn'))
}

export function describe(rows, quoteTime, account, percent, data, warning) {
  const lines = rows.map(item => `${item.name}（${item.asset.valid_from} 起） · ${item.quantity} × ${item.price}，拟减 ${item.sell}，可用 ${item.available ?? '未知'}，持仓时点 ${time(item.as_of)}`)
  const outcome = result => [result.hold, result.reduce].map(value => money(value, true)).join(' / ')
  return [
    `情景假设 · ${account.name} · 第 ${account.version} 次核对 · ${account.currency} · 手填价格时点 ${time(quoteTime)}`,
    ...lines,
    `减持费用 ${money(data.fee)}，按参考价成交，现金不计息。${warning}${data.uncertain ? '可用数量不全。' : ''}`,
    `保持 / 减持的净变动　同跌 ${percent}% 为 ${outcome(data.down)}，持平为 ${outcome(data.flat)}，同涨 ${percent}% 为 ${outcome(data.up)}。`
  ].join('\n')
}

export function mountScenario(root, api, compose, back) {
  let generation = 0
  return async (id, lesson = null) => {
    const current = ++generation
    const close = el('button', '返回持仓', 'soft')
    close.prepend(icon('back'))
    close.onclick = back
    const header = el('div', '', 'sc-head')
    const notice = el('p', '正在读取已确认持仓…')
    notice.setAttribute('role', 'status')
    header.append(close, notice)
    root.replaceChildren(header)
    try {
      const state = await api('portfolio/state')
      if (current !== generation) return
      const account = state.accounts.find(item => item.id === id)
      if (lesson && account?.version !== (lesson.version ?? 1)) throw new Error('练习持仓已修改。请从持仓页用当前数据比较，或重新启动练习。')
      if (!account?.positions.length) throw new Error('没有可比较的持仓，请先核对账户。')
      const unit = account.currency
      notice.replaceChildren(el('strong', `${account.name} · ${unit}`),
        el('span', '仅比较勾选项目的净变动。手填参考价，原有现金和其他持仓不计入。'))
      const columns = el('div', '', 'sc-columns')
      const edit = el('section', '', 'paper sc-edit')
      const output = el('section', '', 'paper sc-output')
      edit.tabIndex = output.tabIndex = -1
      edit.append(panelHead('比较假设', 'filter', output, '查看结果'))
      const factors = el('div', '', 'sc-fields')
      const at = input(edit, '参考价时点（本地）', '', 'time')
      const move = input(factors, '共同涨跌幅（%）', '10')
      const fees = input(factors, `减持总费用（${unit}）`)
      if (lesson) {
        const instant = new Date(lesson.at)
        at.value = new Date(instant.getTime() - instant.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
        fees.value = '3'
      }
      fees.placeholder = '须填写，免收填 0'
      edit.append(factors, el('small', '拟减数量按股或份填写。只想比较其中几项时，取消勾选其他项目。'))
      const byId = new Map(state.assets.map(asset => [asset.id, asset]))
      const rows = account.positions.map(pos => {
        const asset = byId.get(pos.asset_id)
        if (!asset || !['stock', 'etf'].includes(asset.kind) || asset.currency !== unit) {
          throw new Error('存在无法核对的品种或币种，请检查账户及标的库。')
        }
        const name = `${asset.name} · ${asset.market} ${asset.code} ${asset.kind === 'etf' ? 'ETF' : '股票'}`
        const row = el('div', '', 'sc-row')
        const label = el('label', '', 'tick')
        const enabled = el('input')
        enabled.type = 'checkbox'
        enabled.checked = validAt(asset, new Date())
        enabled.disabled = !enabled.checked
        label.append(enabled, el('b', asset.name), el('span', `· ${asset.market} ${asset.code}`),
          el('span', asset.kind === 'etf' ? 'ETF' : '股票', `sc-kind sc-${asset.kind}`))
        const meta = el('small', `持有 ${pos.quantity}，可用 ${pos.available ?? '未知'} `)
        const stamp = el('span', time(pos.as_of), 'sc-time')
        stamp.prepend(icon('clock', 13))
        meta.append(stamp)
        if (pos.as_of !== account.as_of || pos.source !== account.source) meta.append(el('strong', ' · 本次未更新', 'sc-warn'))
        const period = el('small', `东八区 ${asset.valid_from} 起${asset.valid_to ? `，至 ${asset.valid_to}` : ''}`)
        if (enabled.disabled) period.append(el('strong', ' · 当前无效，已排除', 'sc-warn'))
        const numbers = el('div', '', 'sc-fields')
        const sample = lesson?.presets[asset.id]
        const price = input(numbers, '每股或每份参考价', sample?.price)
        const sell = input(numbers, '拟减数量', sample?.sell || '0', 'numeric')
        enabled.oninput = () => { sell.disabled = price.disabled = !enabled.checked }
        enabled.oninput()
        row.append(label, meta, period, numbers)
        edit.append(row)
        return { enabled, price, sell, asset, name }
      })
      const report = el('div', '', 'sc-report')
      report.setAttribute('aria-live', 'polite')
      const save = el('button', '把比较写入手记草稿', 'primary')
      save.prepend(icon('note'))
      const issue = el('p', '', 'error')
      issue.setAttribute('role', 'alert')
      output.append(panelHead('保持还是减持？', 'chart', edit, '调整假设'), report,
        el('small', '假设按参考价立即减持，剩余持仓同时涨跌。现金不计息，期末不卖出。费用由你估计，不校验交易时段、整手或实际成交条件。'),
        save, issue, el('small', '带入标的、账户别名和可编辑的比较文字。不会修改持仓或产生交易。'))
      columns.append(edit, output)
      root.append(columns)
      let revision = 0
      let timer
      async function update(request) {
        if (current !== generation) return
        const active = rows.filter(item => item.enabled.checked)
        const inputs = active.map(({ asset, price, sell }) => ({ asset_id: asset.id, price: price.value.trim(), sell: sell.value.trim() }))
        const percent = move.value.trim()
        try {
          if (!active.length) throw new Error('请至少选择一项当前有效的持仓。')
          if (!at.value || !fees.value.trim() || inputs.some(item => !item.price || !item.sell)) {
            throw new Error('请填写价格时点、各项参考价、总费用和拟减数量。')
          }
          const date = new Date(at.value)
          if (!Number.isFinite(date.getTime())) throw new Error('请检查价格时点。')
          const result = await api('portfolio/compare', {
            account_id: id, version: account.version, quote_at: date.toISOString(), percent, fees: fees.value.trim(), rows: inputs
          })
          if (request !== revision || current !== generation) return
          const data = amounts(result.cents)
          const warning = result.warning
          results(report, unit, percent, data)
          if (warning) report.append(el('p', warning, 'sc-warn'))
          if (active.length > 20) {
            issue.textContent = '单笔手记最多关联 20 个标的。请缩小比较范围后再写入草稿。'
            save.disabled = true
            return
          }
          const selected = result.rows.map((row, i) => ({ ...row, name: active[i].name, asset: active[i].asset }))
          const comparison = describe(selected, result.quote_at, account, percent, data, warning)
          if (!edit.inert) save.disabled = false
          return { assetIds: selected.map(item => item.asset_id), comparison }
        } catch (error) {
          if (request !== revision || current !== generation) return
          save.disabled = true
          const prompt = el('p', error.message, 'sc-prompt')
          prompt.prepend(icon('info', 21))
          report.replaceChildren(prompt)
        }
      }
      // 修改输入就撤下旧结果。只展示最后一次请求，写入草稿前再次取同版余额核算。
      edit.oninput = () => {
        clearTimeout(timer)
        save.disabled = true
        issue.textContent = ''
        if (!report.querySelector('.sc-pending')) {
          const pending = el('p', '正在核对假设…', 'sc-pending')
          if (report.querySelector('.sc-chart')) pending.classList.add('sc-recalculate')
          report.replaceChildren(pending)
        }
        timer = setTimeout(update, 120, ++revision)
      }
      save.onclick = async () => {
        save.disabled = true
        edit.inert = true
        let draft
        try {
          draft = await update(++revision)
          if (draft && !root.hidden) await compose(draft)
        } catch (error) { issue.textContent = error.message }
        finally { save.disabled = !draft; edit.inert = false }
      }
      save.disabled = true
      await update(++revision)
    } catch (error) { notice.textContent = error.message }
  }
}
