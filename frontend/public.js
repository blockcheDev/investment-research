const groups = { stock: '股票', etf: 'ETF', cash: '现金' }
const categories = { research: '研究', strategy: '策略', review: '复盘' }
const covers = { ratio: '组合占比', notes: '研究时间线', both: '组合与研究' }

function exact(value, ...fields) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === fields.length && fields.every(key => Object.hasOwn(value, key))
}

function day(value, latest = '9999-12-31') {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value) ||
      value < '0001-01-01' || value > latest) return false
  const date = new Date(`${value}T00:00:00Z`)
  return Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value
}

function text(value, limit) {
  return typeof value === 'string' && value.trim() && [...value].length <= limit &&
    !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(value)
}

// 浏览器只接受完整、已脱敏的版本。发布侧另在生成和读取时校验白名单。
export function valid(summary) {
  const mode = summary?.mode
  if (mode === 'off') return exact(summary, 'mode')
  if (typeof mode !== 'string' || !Object.hasOwn(covers, mode)) return false
  const fields = ['mode', 'published_on']
  if (mode !== 'notes') fields.push('portfolio')
  if (mode !== 'ratio') fields.push('notes')
  if (!exact(summary, ...fields) || !day(summary.published_on)) return false
  if (mode !== 'notes') {
    const pie = summary.portfolio
    if (!exact(pie, 'weights', 'positions_on', 'quoted_on', 'conditional') ||
        !exact(pie.weights, ...Object.keys(groups)) || !day(pie.positions_on, summary.published_on) ||
        typeof pie.conditional !== 'boolean') return false
    const parts = Object.values(pie.weights)
    if (!parts.every(v => Number.isInteger(v) && v >= 0 && v <= 100) ||
        parts.reduce((a, b) => a + b) !== 100) return false
    if (pie.quoted_on === null) {
      if (pie.weights.cash !== 100) return false
    } else if (!day(pie.quoted_on, summary.published_on) ||
        (pie.quoted_on !== pie.positions_on && !pie.conditional)) return false
  }
  if (mode === 'ratio') return true
  const notes = summary.notes
  return Array.isArray(notes) && notes.length > 0 && notes.length <= 24 && notes.every(note =>
    exact(note, 'kind', 'date', 'title', 'summary') && typeof note.kind === 'string' &&
    Object.hasOwn(categories, note.kind) && day(note.date, summary.published_on) &&
    text(note.title, 48) && text(note.summary, 240))
}

export function timeline(notes, kind, newest) {
  return notes.filter(entry => kind === 'all' || entry.kind === kind)
    .sort((a, b) => (newest ? -1 : 1) * a.date.localeCompare(b.date))
}

export function arcs(weights) {
  let offset = 0
  return Object.entries(groups).map(([key, label]) => {
    const value = weights[key]
    const arc = { key, label, value, offset }
    offset += value
    return arc
  })
}

const get = selector => document.querySelector(selector)
const element = (tag, content) => {
  const node = document.createElement(tag)
  if (content !== undefined) node.textContent = content
  return node
}
const displayDay = date => date.replaceAll('-', '.')

function allocation(pie) {
  const portions = arcs(pie.weights)
  const ring = get('#ring')
  const legend = get('#legend')
  let selected = portions.reduce((a, b) => a.value >= b.value ? a : b)
  ring.replaceChildren()
  legend.replaceChildren()
  function highlight(active) {
    get('.focus-value strong').textContent = `${active.value}%`
    get('.focus-value span').textContent = active.label
    for (const p of portions) {
      p.segment?.classList.toggle('highlight', p === active)
      p.button.setAttribute('aria-pressed', String(p === selected))
    }
  }
  for (const p of portions) {
    if (p.value > 0) {
      const arc = document.createElementNS('http://www.w3.org/2000/svg', 'circle')
      const attrs = { cx: 100, cy: 100, r: 83, pathLength: 100, transform: 'rotate(-90 100 100)',
        'stroke-dasharray': `${p.value} ${100 - p.value}`, 'stroke-dashoffset': -p.offset }
      for (const [key, value] of Object.entries(attrs)) arc.setAttribute(key, value)
      arc.classList.add(p.key)
      arc.onpointerenter = () => highlight(p)
      arc.onpointerleave = () => highlight(selected)
      arc.onclick = () => {
        selected = p
        highlight(p)
      }
      p.segment = arc
      ring.append(arc)
    }
    const button = element('button')
    button.type = 'button'
    button.className = p.key
    button.append(element('span', p.label), element('strong', `${p.value}%`))
    button.onclick = () => {
      selected = p
      highlight(p)
    }
    button.onpointerenter = () => highlight(p)
    button.onpointerleave = () => highlight(selected)
    p.button = button
    legend.append(button)
  }
  highlight(selected)
  get('#held').textContent = displayDay(pie.positions_on)
  get('#quoted').textContent = pie.quoted_on ? displayDay(pie.quoted_on) : '纯现金'
  get('.caution').hidden = !pie.conditional
  get('#allocation').hidden = false
}

function entries(notes) {
  let kind = 'all'
  let newest = true
  const filters = get('#filters')
  const order = get('#order')
  filters.replaceChildren()
  function show() {
    const list = timeline(notes, kind, newest)
    for (const button of filters.children) {
      button.setAttribute('aria-pressed', String(button.value === kind))
    }
    const sortLabel = newest ? '最新在前' : '最早在前'
    order.querySelector('span').textContent = sortLabel
    order.classList.toggle('ascending', !newest)
    order.setAttribute('aria-label', `${sortLabel}，切换日期顺序`)
    order.hidden = list.length < 2
    get('#report').textContent = `${categories[kind] || '全部'}共 ${list.length} 则，${sortLabel}`
    get('#entries').replaceChildren(...list.map(note => {
      const row = element('li')
      row.className = note.kind
      const meta = element('div')
      const date = element('time', displayDay(note.date))
      date.dateTime = note.date
      meta.append(date, element('span', categories[note.kind]))
      row.append(meta, element('h3', note.title), element('p', note.summary))
      return row
    }))
  }
  order.onclick = () => {
    newest = !newest
    show()
  }
  for (const [key, label] of Object.entries({ all: '全部', ...categories })) {
    const count = key === 'all' ? notes.length : notes.filter(n => n.kind === key).length
    if (!count) continue
    const button = element('button', label)
    button.type = 'button'
    button.value = key
    button.append(element('span', count))
    button.setAttribute('aria-controls', 'entries')
    button.onclick = () => {
      kind = key
      show()
    }
    filters.append(button)
  }
  filters.hidden = filters.children.length <= 2
  show()
  get('#timeline').hidden = false
}

function status(title, message, retry = false) {
  get('#status h2').textContent = title
  get('#status p').textContent = message
  get('#status').hidden = false
  get('#retry').hidden = !retry
}

function render(summary) {
  if (!valid(summary)) throw new Error('无法识别公开摘要')
  const { mode, notes, portfolio } = summary
  if (mode === 'off') {
    status('暂无公开内容', '有新的公开摘要时，会在这里展示。')
    return
  }
  if (portfolio) allocation(portfolio)
  if (notes) entries(notes)
  get('nav').hidden = mode !== 'both'
  get('main').dataset.mode = mode
  get('h1').textContent = covers[mode]
  const stamp = get('#stamp time')
  stamp.dateTime = summary.published_on
  stamp.textContent = displayDay(summary.published_on)
  get('#stamp').hidden = false
  const deck = get('#deck')
  if (notes) {
    for (const [key, label] of Object.entries(categories)) {
      const count = notes.filter(n => n.kind === key).length
      if (count) {
        const item = element('span', ` 则${label}`)
        item.prepend(element('strong', count))
        deck.append(item)
      }
    }
  } else {
    deck.textContent = '单账户资产配置 · 按类别汇总'
  }
  deck.hidden = false
  get('#status').hidden = true
}

async function load() {
  status('读取公开摘要中', '')
  try {
    const response = await fetch('./summary.json', {
      cache: 'no-store', mode: 'same-origin', credentials: 'omit', redirect: 'error'
    })
    if (!response.ok) throw new Error()
    render(await response.json())
  } catch {
    status('暂时无法读取摘要', '请稍后重试。', true)
  }
}

if (typeof document !== 'undefined') {
  get('#retry').onclick = load
  window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload()
  })
  load()
}
