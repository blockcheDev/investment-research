import { mountPortfolio } from './portfolio.js'
import { mountResearch } from './research.js'
import { mountScenario } from './scenario.js'
import { drawCoast } from './coast.js'
import { afterClose, appear, icon } from './motion.js'

const $ = selector => document.querySelector(selector)
const sheet = $('#entry-sheet')
const formChoice = $('#choice')
const status = $('#status')
const stages = {
  thought: ['只是想法', '暂未决定，不推断为主动持有。'],
  hold: ['决定不动', '这是一次主动等待，可以单独复盘。'],
  intent: ['交易意向', '计划交易，尚未确认下达委托。'],
  order: ['已下委托 · 成交未知', '只记录已下委托，不推断成交。']
}
const awareness = { known: '已知结果', unknown: '未知结果', unsure: '知情情况不确定' }
let entries = []
let lesson = null
let selected = null
let saving = false

// 地址栏不保留启动链接。当前标签页刷新时只需恢复本次启动的访问码。
let key = location.hash.slice(1)
history.replaceState(null, '', '/')
try {
  if (key) sessionStorage.setItem('journal', key)
  else key = sessionStorage.getItem('journal') || ''
} catch { /* 禁用会话存储时，刷新后需重新打开链接。 */ }

async function api(action, data = {}) {
  let response
  try {
    response = await fetch(`/api/${action}`, {
      method: 'POST', mode: 'same-origin', credentials: 'omit', redirect: 'error',
      headers: { 'Content-Type': 'application/json', 'X-Journal-Key': key },
      body: JSON.stringify(data)
    })
  } catch {
    throw new Error('无法连接本机手记。请核对服务是否运行，刷新确认已保存的内容。')
  }
  const result = await response.json()
  if (!response.ok) throw new Error(result.error)
  return result
}

function node(tag, text, className = '') {
  const el = document.createElement(tag)
  el.textContent = text
  el.className = className
  return el
}

function button(text, action, style = 'soft') {
  const el = node('button', text, style)
  el.type = 'button'
  el.onclick = action
  return el
}

function moment(iso) {
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

function localDay() {
  const now = new Date()
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10)
}

const sections = {
  write: ['决策手记'], read: ['决策手记'],
  research: ['研究簿', '追踪证据和个人规则的变化'],
  portfolio: ['持仓核对', '核对份额和现金，确认后写入'],
  scenario: ['情景比较', '比较保持与减持的净变动']
}
const narrow = matchMedia('(max-width: 760px)')
const journalPage = name => name === 'read' || name === 'write'
const tabName = name => name === 'scenario' ? 'portfolio' : name === 'read' && !narrow.matches ? 'write' : name
const today = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'short' })

function heading(name) {
  const [title, text] = sections[name]
  $('#page-title').textContent = title
  $('#today').replaceChildren(icon('calendar', 15), today.format(new Date()))
  $('#today').hidden = !!lesson
  const head = $('#subhead')
  if (text) {
    head.textContent = text
    return
  }
  const planned = entries.filter(entry => plan(entry.events.at(-1))).length
  const reviewed = entries.filter(entry => entry.events.some(e => e.kind === 'review')).length
  head.replaceChildren()
  for (const [amount, label] of [[entries.length, '笔记录'], [planned, '笔待复查'], [reviewed, '笔已复盘']]) {
    const stat = node('span', '')
    stat.append(node('b', amount), label)
    head.append(stat)
  }
}

function view(name, animate = true) {
  const previous = document.body.dataset.view
  const focused = document.activeElement
  const changed = previous !== name && (narrow.matches || !(journalPage(previous) && journalPage(name)))
  document.body.dataset.view = name
  $('#journal').hidden = !journalPage(name)
  for (const area of ['portfolio', 'research', 'scenario']) $(`#${area}`).hidden = area !== name
  const tabs = [...$('#workspace').children]
  const active = tabName(name)
  for (const tab of tabs) tab.setAttribute('aria-pressed', tab.id === `${active}-tab`)
  heading(name)
  if (animate && changed) {
    // 试算、返回等入口会随原页面隐藏，键盘从新标题继续向下操作。
    if (focused?.matches('#try-example, [data-scenario], #scenario button, #first')) {
      $('#page-title').focus({ preventScroll: true })
    }
    const order = Object.keys(sections)
    const direction = Math.sign(order.indexOf(name) - order.indexOf(previous))
    const area = journalPage(name) ? $('#journal') : $(`#${name}`)
    appear(area, (narrow.matches ? 8 : 16) * direction, 10, 410)
    if (sections[previous][0] !== sections[name][0]) {
      appear($('#page-title'), 0, 9, 390)
      appear($('#subhead'), 0, 8, 360, 35)
    }
  }
  window.scrollTo(0, 0)
}
narrow.onchange = () => view(document.body.dataset.view, false)

function hint(form) {
  form.querySelector('.stage-hint').textContent = stages[form.elements.stage.value][1]
}

for (const name of ['identity', 'next']) {
  for (const slot of document.querySelectorAll(`.${name}`)) {
    slot.append($(`#${name}`).content.cloneNode(true))
  }
}
for (const element of document.querySelectorAll('[data-icon]')) {
  element.prepend(icon(element.dataset.icon, element.matches('h2,.choices label') ? 20 : 17))
}
drawCoast($('.coast'))
// 只补偿当前设备滚动条真正占用的宽度，避免弹窗开关时背景横移。
function measureScrollbar() {
  const html = document.documentElement
  if (!document.querySelector('dialog[open]')) {
    html.style.setProperty('--scrollbar', `${window.innerWidth - html.clientWidth}px`)
  }
}
measureScrollbar()
window.addEventListener('resize', measureScrollbar)
for (const form of [$('#choice'), $('#correction')]) {
  hint(form)
  form.querySelector('.choices').onchange = () => hint(form)
}

function assetKind(asset) {
  return { stock: '股票', etf: 'ETF', index: '指数' }[asset.kind] || asset.kind
}

function assetTitle(asset) {
  return `${asset.name} · ${asset.market} ${asset.code} · ${assetKind(asset)} ${asset.currency}`
}

function assetRange(asset) {
  return `${asset.valid_from} 起${asset.valid_to ? `，截至 ${asset.valid_to}` : '，未设截止日'}（东八区）`
}

function referenceTitle(ref) {
  return `${ref.kind === 'rule' ? '规则' : '主题'} · ${ref.title} · 第 ${ref.version} 版`
}

function refKey(ref) {
  return `${ref.kind}/${ref.id}/${ref.version}`
}

// 草稿保存用户实际选中的 ID 和版号。目录刷新后不替换已选项。
let instruments = []
let references = []
const linked = new Map([[formChoice, []], [$('#correction'), []]])
let attached = []
let latestOptions

function picker(slot, options, chosen, keyFor, title, describe, change, placeholder, selectedTitle = title) {
  slot.hidden = !options.length && !chosen.length
  const select = slot.querySelector('.add')
  const list = slot.querySelector('.selected-links')
  list.replaceChildren()
  select.replaceChildren(new Option(placeholder, ''))
  for (const option of options) {
    if (!chosen.some(item => keyFor(item) === keyFor(option))) {
      select.add(new Option(title(option), keyFor(option)))
    }
  }
  select.onchange = () => {
    const target = options.find(item => keyFor(item) === select.value)
    if (target) change([...chosen, target])
  }
  for (const item of chosen) {
    const present = options.find(other => keyFor(other) === keyFor(item))
    const row = node('div', '', present ? '' : 'stale')
    const label = node('div', selectedTitle(item))
    const text = present ? describe(present) : '已失效或有更新，请移除后重新选择，标的也可改为手填。'
    if (text.length > 96 || text.split('\n').length > 2) {
      const details = node('details', '')
      details.append(node('summary', '核对引用内容'), node('small', text))
      label.append(details)
    } else label.append(node('small', text))
    const remove = button('移除', () => {
      change(chosen.filter(other => other !== item))
      select.focus()
    })
    remove.setAttribute('aria-label', `移除${title(item)}`)
    row.append(label, remove)
    list.append(row)
  }
}

function chooseAssets(form, values = linked.get(form)) {
  linked.set(form, values)
  form.elements.assets.required = !values.length
  form.querySelector('.field-name').textContent = values.length ? '其他手填标的（选填）' : instruments.length ? '或手填标的' : '标的'
  picker(form.querySelector('.asset-picker'), instruments, values, item => item.id,
    item => `${assetTitle(item)} · ${item.valid_from}`, assetRange, next => chooseAssets(form, next), '添加标的…', assetTitle)
}

function chooseRefs(values = attached) {
  attached = values
  const late = $('#late').checked
  picker($('#references'), references, values, refKey, referenceTitle, item => item.summary, chooseRefs, '引用主题或已启用的规则…')
  $('#references').hidden = !attached.length && (late || !references.length)
  $('#references select').disabled = late
  $('.late-note').hidden = !late
}

function refreshOptions() {
  // 重叠刷新共用最新结果，较慢的请求不会撤销刚刚带入的资料。
  const pending = Promise.all([api('portfolio/state'), api('research/state')]).then(([portfolio, research]) => {
    if (pending !== latestOptions) return latestOptions
    instruments = portfolio.assets
    references = [...research.topics, ...research.rules]
    for (const form of linked.keys()) chooseAssets(form)
    chooseRefs()
    return true
  }).catch(error => {
    if (pending !== latestOptions) return latestOptions
    status.textContent = `可引用资料未刷新。${error.message}`
    return false
  })
  latestOptions = pending
  return pending
}

async function compose({ assetIds = [], refs = [], comparison = '' }) {
  const from = document.body.dataset.view
  if (saving || !await refreshOptions() || saving || document.body.dataset.view !== from) return false
  const assets = assetIds.map(id => instruments.find(item => item.id === id))
  const chosen = refs.map(ref => references.find(item => refKey(item) === refKey(ref)))
  if (assets.includes(undefined) || chosen.includes(undefined)) {
    status.textContent = '资料已变化，请刷新后选择当前版本。'
    return false
  }
  const field = formChoice.elements.alternatives
  const combined = [field.value, comparison].filter(Boolean).join('\n\n')
  if (combined.length > field.maxLength || ($('#late').checked && (refs.length || comparison))) {
    status.textContent = '请先完成手记中的补记，或精简备选内容至 4000 字以内。'
    return false
  }
  const existing = linked.get(formChoice)
  const nextAssets = [...existing, ...assets.filter(item => !existing.some(x => x.id === item.id))]
  const nextRefs = [...attached, ...chosen.filter(ref => !attached.some(x => refKey(x) === refKey(ref)))]
  if (nextAssets.length > 20 || nextRefs.length > 10) {
    status.textContent = '请先精简原草稿。每笔最多 20 个标的、10 份研究或规则。'
    return false
  }
  chooseAssets(formChoice, nextAssets)
  chooseRefs(nextRefs)
  if (comparison) {
    field.value = combined
    field.rows = 6
    $('#choice > details').open = true
  }
  view('write')
  status.textContent = '已加入当前草稿。核对内容、写下自己的想法后再保存。'
  formChoice.elements[formChoice.elements.assets.required ? 'assets' : 'words'].focus({ preventScroll: true })
  return true
}

$('#late').onchange = () => {
  const input = $('#choice').elements.occurred_at
  input.required = $('#late').checked
  input.disabled = $('#when').hidden = !input.required
  chooseRefs()
}

// 标的、主题和阶段沿用最近的更正。每次复盘也可以重新安排或结束复查。
function summary(entry) {
  const events = entry.events
  const current = events.findLast(item => item.kind !== 'review')
  const reviews = events.filter(item => item.kind === 'review').length
  const last = events.at(-1)
  const due = last.check_date && last.check_date <= localDay()
  return { current, last, reviews, due }
}

function plan(item) {
  return [item.check_date, item.next_check].filter(Boolean).join(' · ')
}

function assetNames(item) {
  return [...(item.instruments || []).map(assetTitle), ...item.assets].join('、')
}

function researchLines(parent, first) {
  for (const ref of first.research || []) line(parent, referenceTitle(ref), ref.summary)
}

function filterItems(entry, name) {
  const { current } = summary(entry)
  const items = current[`${name}s`].map(value => [value, value, true])
  // 手填标签不允许换行。用独立的值区分同名的结构化标的和研究主题。
  if (name === 'asset') {
    for (const asset of current.instruments || []) items.push([`id\n${asset.id}`, `${assetTitle(asset)} · ${asset.valid_from}`])
  } else {
    for (const ref of entry.events[0].research || []) {
      if (ref.kind === 'topic') items.push([`id\n${ref.id}`, `研究簿 · ${ref.title}`])
    }
  }
  return items
}

function card(entry) {
  const { current, last, reviews, due } = summary(entry)
  const first = entry.events[0]
  const wrap = node('article', '', 'paper')
  const meta = [moment(first.occurred_at)]
  if (first.occurred_at !== first.recorded_at) meta.push('补记')
  if (reviews) meta.push(`已复盘 ${reviews} 次`)
  if (entry.events.length > reviews + 1) meta.push('有更正')
  const stamp = node('small', meta.join(' · '), 'stamp')
  stamp.prepend(icon('clock', 15))
  const assets = current.instruments || []
  wrap.append(stamp, node('h3', [...assets.map(item => item.name), ...current.assets].join('、')))
  for (const item of assets) {
    const row = node('p', '', 'instrument')
    row.append(node('b', item.name), node('span', `${item.market} ${item.code}`),
      node('span', `${assetKind(item)} · ${item.currency}`), node('span', `${item.valid_from} 起`))
    wrap.append(row)
  }
  const tags = node('div', '', 'tags')
  if (!$('#mask').checked) tags.append(node('span', stages[current.stage][0], 'tag'))
  for (const label of current.topics) tags.append(node('span', label, 'tag topic'))
  for (const ref of first.research || []) {
    if (ref.kind === 'topic') tags.append(node('span', `${ref.title} · v${ref.version}`, 'tag topic'))
  }
  if (due) tags.append(node('span', '已到复查日', 'tag due'))
  wrap.append(tags)
  if (!$('#mask').checked) {
    wrap.append(node('blockquote', first.words))
    if (plan(last)) {
      const reminder = node('div', '', 'reminder')
      reminder.append(icon('calendar', 16), node('p', `下次复查　${plan(last)}`, 'plan'))
      wrap.append(reminder)
    }
  }
  const actions = node('div', '', 'actions')
  const start = button('定性复盘', () => review(entry), '')
  start.append(icon('arrow', 16))
  actions.append(button('查看详情', () => detail(entry)), start)
  wrap.append(actions)
  return wrap
}

function render(animate = false) {
  const shown = entries.filter(entry => {
    const { current, last, reviews, due } = summary(entry)
    const progress = { '': true, due, pending: plan(last), reviewed: reviews }
    return ['topic', 'asset'].every(name => {
      const value = $(`#${name}`).value
      return !value || filterItems(entry, name).some(([id]) => id === value)
    }) && progress[$('#progress').value]
  })
  $('#count').textContent = `${shown.length} / ${entries.length} 笔`
  $('#empty').hidden = entries.length > 0
  $('#records').replaceChildren(...shown.map(card))
  if (entries.length && !shown.length) {
    $('#records').append(node('p', '没有符合条件的记录。'), button('清除筛选', () => filters(true)))
  }
  if (animate) {
    for (const [i, record] of [...$('#records').children].slice(0, 5).entries()) {
      appear(record, 0, 9, 245, i * 26)
    }
  }
}

function filters(reset) {
  for (const [name, all] of [['topic', '全部主题'], ['asset', '全部标的']]) {
    const select = $(`#${name}`)
    const previous = select.value
    const values = new Set()
    select.replaceChildren(new Option(all, ''))
    const list = $(`#${name}s`)
    list.replaceChildren()
    for (const [value, label, manual] of entries.flatMap(entry => filterItems(entry, name))) {
      if (values.has(value)) continue
      values.add(value)
      select.add(new Option(label, value))
      if (manual) list.append(new Option(label, value))
    }
    if (!reset && values.has(previous)) select.value = previous
  }
  if (reset) $('#progress').value = ''
  render(reset)
}

function openPanel(id, title, entry = null) {
  const changing = sheet.open
  selected = entry
  for (const part of sheet.querySelectorAll('section, form, #saved')) part.hidden = part.id !== id
  $('#title').textContent = title
  sheet.querySelector('.error').textContent = ''
  if (!sheet.open) sheet.showModal()
  sheet.scrollTop = 0
  $('#close').focus()
  if (changing) appear($(`#${id}`), 12, 0)
}

function line(parent, label, value) {
  if (value) parent.append(node('small', label), node('p', value))
}

function entryEvent(item) {
  const block = node('article', '', 'event')
  const names = { choice: '首次记录', correction: '追加更正', review: '定性复盘' }
  block.append(node('h3', names[item.kind]), node('small', `写入于 ${moment(item.recorded_at)}`))
  if (item.kind === 'review') {
    line(block, awareness[item.awareness], item.rethink)
    line(block, '实际执行（自述）', item.execution || '未知')
    line(block, '复盘结论', item.conclusion)
  } else {
    line(block, stages[item.stage][0], assetNames(item))
    for (const asset of item.instruments || []) line(block, `${asset.market} ${asset.code} 有效期`, assetRange(asset))
    line(block, '主题', item.topics.join('、'))
    if (item.kind === 'choice') {
      const when = item.occurred_at !== item.recorded_at ? '事后补记，发生于' : '发生于'
      line(block, `我的原话 · ${when} ${moment(item.occurred_at)}`, item.words)
      line(block, '当时的备选', item.alternatives)
      line(block, '公开资料摘录', item.materials)
      researchLines(block, item)
      line(block, '整理建议', item.suggestion)
    } else line(block, '更正说明', item.note)
  }
  line(block, '下次复查', plan(item) || '未安排')
  return block
}

function detail(entry) {
  $('#events').replaceChildren(...entry.events.map(entryEvent))
  openPanel('detail', '记录详情', entry)
}

function review(entry) {
  const first = entry.events[0]
  $('#review').reset()
  $('#compare').replaceChildren()
  $('#before').hidden = false
  $('#after').hidden = true
  const context = $('#context')
  context.replaceChildren(node('h3', assetNames(first)), node('small', moment(first.occurred_at)))
  if (first.occurred_at === first.recorded_at) {
    line(context, '当时的备选', first.alternatives || '未记录')
    line(context, '公开资料摘录', first.materials || '未记录')
    researchLines(context, first)
  } else {
    context.append(node('p', '这是事后补记，补充资料不作事前依据。'))
  }
  openPanel('review', '先重新判断', entry)
}

$('#reveal').onclick = () => {
  const { awareness: known, rethink } = $('#review').elements
  if (!known.reportValidity() || !rethink.reportValidity()) return
  if (!rethink.value.trim()) {
    sheet.querySelector('.error').textContent = '请写下重新判断，不能只含空白。'
    return rethink.focus()
  }
  sheet.querySelector('.error').textContent = ''
  $('#before').hidden = true
  $('#after').hidden = false
  $('#title').textContent = '对照与复盘'
  const compare = $('#compare')
  compare.replaceChildren()
  line(compare, `重新判断 · ${awareness[known.value]}`, rethink.value)
  for (const item of selected.events) {
    if (item.kind !== 'review') compare.append(entryEvent(item))
  }
  const last = selected.events.at(-1)
  if (last.kind === 'review') line(compare, '上次复查计划', plan(last) || '未安排')
  sheet.scrollTop = 0
  $('#close').focus()
  appear($('#after'), 12, 0)
}

$('#amend').onclick = () => {
  const form = $('#correction')
  form.reset()
  const { current, last } = summary(selected)
  chooseAssets(form, current.instruments || [])
  form.elements.stage.value = current.stage
  for (const name of ['assets', 'topics']) form.elements[name].value = current[name].join('、')
  for (const name of ['next_check', 'check_date']) form.elements[name].value = last[name]
  hint(form)
  openPanel('correction', '追加更正', selected)
}
$('#remove').onclick = () => {
  $('#delete').reset()
  const first = selected.events[0]
  $('#warning').textContent = `将永久删除 ${moment(first.occurred_at)}「${assetNames(summary(selected).current)}」的记录及全部更正、复盘。独立的研究簿、持仓与已导出的副本仍会保留。`
  openPanel('delete', '确认删除', selected)
}

async function load({ reset = false, opening = false } = {}) {
  const data = await api('entries')
  entries = data.entries
  lesson = data.practice
  $('#practice').hidden = !lesson
  $('#try-example').hidden = !lesson
  $('#export').hidden = !!lesson
  // 初次绘制旧记录前就收起原决定，避免复盘前短暂显示答案。
  if (opening) $('#mask').checked = entries.length > 0
  filters(reset)
  heading(document.body.dataset.view)
  $('#choice [type=submit]').disabled = false
  $('#export').disabled = false
}

async function submit(event) {
  event.preventDefault()
  if (saving) return
  const form = event.target
  const action = form.id
  const error = action === 'choice' ? $('#choice .error') : sheet.querySelector('.error')
  const data = Object.fromEntries(new FormData(form))
  $('#status').textContent = ''
  error.textContent = ''
  if (selected && action !== 'choice') {
    data.id = selected.id
    data.version = selected.events.length
  }
  if (data.assets !== undefined) {
    data.asset_ids = linked.get(form).map(item => item.id)
    if (action === 'choice') data.refs = attached.map(({ kind, id, version }) => ({ kind, id, version }))
    for (const name of ['assets', 'topics']) {
      data[name] = data[name].split(/[,，、]/).map(value => value.trim()).filter(Boolean)
    }
  }
  if (data.occurred_at) {
    const when = new Date(data.occurred_at)
    if (Number.isNaN(when.getTime())) {
      error.textContent = '请检查发生时间。'
      return
    }
    data.occurred_at = when.toISOString()
  }
  const submitter = form.querySelector('[type="submit"]')
  saving = submitter.disabled = true
  try {
    if (action === 'backup') {
      const result = await api('export')
      $('#saved').textContent = `已导出 ${result.count} 笔手记，以及研究簿、标的库和账户记录。文件保存在\n${result.file}`
      openPanel('saved', '导出完成')
      return
    }
    await api(action, data)
  } catch (failure) {
    error.textContent = failure.message
    if (action === 'choice' || action === 'correction') await refreshOptions()
    return
  } finally {
    saving = submitter.disabled = false
  }
  if (sheet.open) sheet.close()
  selected = null
  form.reset()
  if (action === 'choice') {
    chooseAssets(form, [])
    chooseRefs([])
    $('#late').onchange()
    formChoice.elements.alternatives.rows = 2
    $('#choice > details').open = false
    hint(form)
  }
  const messages = { choice: '已保存到本机。', correction: '已追加更正。', review: '已追加复盘。', delete: '已删除这笔记录。' }
  $('#status').textContent = messages[action]
  view('read')
  try {
    await load({ reset: action === 'choice' || action === 'correction' })
  } catch {
    $('#status').textContent += ' 列表更新失败，请刷新页面核对。'
  }
}

for (const form of [formChoice, ...sheet.querySelectorAll('form')]) form.onsubmit = submit
for (const select of document.querySelectorAll('#read .filters select, #mask')) select.onchange = () => render(true)
$('#close').onclick = () => { if (!saving) sheet.close() }
sheet.oncancel = event => { if (saving) event.preventDefault() }
afterClose(sheet, () => {
  selected = null
  for (const el of sheet.querySelectorAll('#events, #context, #compare, #warning, #saved')) el.replaceChildren()
  for (const form of sheet.querySelectorAll('form')) form.reset()
})
$('#again').onclick = () => review(selected)
$('#export').onclick = () => openPanel('backup', '导出所有记录')
const pages = {
  portfolio: mountPortfolio($('#portfolio'), api, refreshOptions, compose),
  research: mountResearch($('#research'), api, refreshOptions, compose)
}
async function navigate(name) {
  if (saving) return
  status.textContent = ''
  view(name)
  if (pages[name]) {
    try { await pages[name]() } catch (error) {
      status.textContent = error.message
    }
  } else if (name === 'write') await refreshOptions()
}
const scenario = mountScenario($('#scenario'), api, compose, () => navigate('portfolio'))
$('#try-example').onclick = async () => {
  if (!lesson || saving) return
  await navigate('scenario')
  await scenario(lesson.account, lesson)
}
$('#portfolio').addEventListener('click', async event => {
  const target = event.target.closest('[data-scenario]')
  if (target) {
    await navigate('scenario')
    await scenario(target.dataset.scenario)
  }
})
for (const tab of $('#workspace').children) tab.onclick = () => navigate(tab.id.replace('-tab', ''))
$('#first').onclick = () => navigate('write')
try {
  await load({ opening: true })
  if (document.body.dataset.view === 'write') view(entries.length ? 'read' : 'write', false)
  await refreshOptions()
} catch (error) {
  status.textContent = error.message
}
