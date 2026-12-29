'use strict'

const $ = selector => document.querySelector(selector)
const sheet = $('dialog')
const stages = {
  thought: ['只是想法', '暂未决定，不推断为主动持有。'],
  hold: ['决定不动', '这是一次主动等待，可以单独复盘。'],
  intent: ['交易意向', '计划交易，尚未确认下达委托。'],
  order: ['已下委托 · 成交未知', '只记录已下委托，不推断成交。']
}
const awareness = { known: '已知结果', unknown: '未知结果', unsure: '知情情况不确定' }
let entries = []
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

function view(name) {
  document.body.dataset.view = name
  for (const tab of ['read', 'write']) $(`#${tab}-tab`).setAttribute('aria-pressed', tab === name)
  window.scrollTo(0, 0)
}

function hint(form) {
  form.querySelector('.stage-hint').textContent = stages[form.elements.stage.value][1]
}

for (const name of ['identity', 'next']) {
  for (const slot of document.querySelectorAll(`.${name}`)) {
    slot.append($(`#${name}`).content.cloneNode(true))
  }
}
for (const form of [$('#choice'), $('#correction')]) {
  hint(form)
  form.querySelector('fieldset').onchange = () => hint(form)
}
$('#late').onchange = () => {
  const input = $('#choice').elements.occurred_at
  input.required = $('#late').checked
  input.disabled = $('#when').hidden = !input.required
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

function card(entry) {
  const { current, last, reviews, due } = summary(entry)
  const first = entry.events[0]
  const wrap = node('article', '', 'paper')
  const meta = [moment(first.occurred_at)]
  if (first.occurred_at !== first.recorded_at) meta.push('补记')
  if (reviews) meta.push(`已复盘 ${reviews} 次`)
  if (entry.events.length > reviews + 1) meta.push('有更正')
  wrap.append(node('small', meta.join(' · ')), node('h3', current.assets.join('、')))
  const tags = node('div', '', 'tags')
  if (!$('#mask').checked) tags.append(node('span', stages[current.stage][0], 'tag'))
  for (const label of current.topics) tags.append(node('span', label, 'tag topic'))
  if (due) tags.append(node('span', '已到复查日', 'tag due'))
  wrap.append(tags)
  if (!$('#mask').checked) {
    wrap.append(node('blockquote', first.words))
    if (plan(last)) wrap.append(node('p', `下次复查　${plan(last)}`, 'plan'))
  }
  const actions = node('div', '', 'actions')
  actions.append(button('查看详情', () => detail(entry)), button('定性复盘', () => review(entry), ''))
  wrap.append(actions)
  return wrap
}

function render() {
  const shown = entries.filter(entry => {
    const { current, last, reviews, due } = summary(entry)
    const progress = { '': true, due, pending: plan(last), reviewed: reviews }
    return (!$('#topic').value || current.topics.includes($('#topic').value)) &&
      (!$('#asset').value || current.assets.includes($('#asset').value)) && progress[$('#progress').value]
  })
  $('#count').textContent = `${shown.length} / ${entries.length} 笔`
  $('#empty').hidden = entries.length > 0
  $('#records').replaceChildren(...shown.map(card))
  if (entries.length && !shown.length) {
    $('#records').append(node('p', '没有符合条件的记录。'), button('清除筛选', () => filters(true)))
  }
}

function filters(reset) {
  for (const [name, all] of [['topic', '全部主题'], ['asset', '全部标的']]) {
    const select = $(`#${name}`)
    const previous = select.value
    const values = new Set(entries.flatMap(entry => summary(entry).current[`${name}s`]))
    select.replaceChildren(new Option(all, ''))
    const list = $(`#${name}s`)
    list.replaceChildren()
    for (const value of values) {
      select.add(new Option(value, value))
      list.append(new Option(value, value))
    }
    if (!reset && values.has(previous)) select.value = previous
  }
  if (reset) $('#progress').value = ''
  render()
}

function openPanel(id, title, entry = null) {
  selected = entry
  for (const part of sheet.querySelectorAll('section, form, #saved')) part.hidden = part.id !== id
  $('#title').textContent = title
  $('dialog .error').textContent = ''
  if (!sheet.open) sheet.showModal()
  sheet.scrollTop = 0
  $('#close').focus()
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
    line(block, stages[item.stage][0], item.assets.join('、'))
    line(block, '主题', item.topics.join('、'))
    if (item.kind === 'choice') {
      const when = item.occurred_at !== item.recorded_at ? '事后补记，发生于' : '发生于'
      line(block, `我的原话 · ${when} ${moment(item.occurred_at)}`, item.words)
      line(block, '当时的备选', item.alternatives)
      line(block, '公开资料摘录', item.materials)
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
  $('#before').hidden = false
  $('#after').hidden = true
  const context = $('#context')
  context.replaceChildren(node('h3', first.assets.join('、')), node('small', moment(first.occurred_at)))
  if (first.occurred_at === first.recorded_at) {
    line(context, '当时的备选', first.alternatives || '未记录')
    line(context, '公开资料摘录', first.materials || '未记录')
  } else {
    context.append(node('p', '这是事后补记，补充资料不作事前依据。'))
  }
  openPanel('review', '先重新判断', entry)
}

$('#reveal').onclick = () => {
  const { awareness: known, rethink } = $('#review').elements
  if (!known.reportValidity() || !rethink.reportValidity()) return
  if (!rethink.value.trim()) {
    $('dialog .error').textContent = '请写下重新判断，不能只含空白。'
    return rethink.focus()
  }
  $('dialog .error').textContent = ''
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
}

$('#amend').onclick = () => {
  const form = $('#correction')
  form.reset()
  const { current, last } = summary(selected)
  form.elements.stage.value = current.stage
  for (const name of ['assets', 'topics']) form.elements[name].value = current[name].join('、')
  for (const name of ['next_check', 'check_date']) form.elements[name].value = last[name]
  hint(form)
  openPanel('correction', '追加更正', selected)
}
$('#remove').onclick = () => {
  $('#delete').reset()
  const first = selected.events[0]
  $('#warning').textContent = `将永久删除 ${moment(first.occurred_at)}「${summary(selected).current.assets.join('、')}」的记录及全部更正、复盘。已导出的副本仍会保留。`
  openPanel('delete', '确认删除', selected)
}

async function load({ reset = false, opening = false } = {}) {
  entries = (await api('entries')).entries
  // 初次绘制旧记录前就收起原决定，避免复盘前短暂显示答案。
  if (opening) $('#mask').checked = entries.length > 0
  filters(reset)
  $('#choice button').disabled = false
  $('#export').disabled = !entries.length
}

async function submit(event) {
  event.preventDefault()
  if (saving) return
  const form = event.target
  const action = form.id
  const error = action === 'choice' ? $('#choice .error') : $('dialog .error')
  const data = Object.fromEntries(new FormData(form))
  $('#status').textContent = ''
  error.textContent = ''
  if (selected && action !== 'choice') {
    data.id = selected.id
    data.version = selected.events.length
  }
  if (data.assets !== undefined) {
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
      $('#saved').textContent = `已导出 ${result.count} 笔记录。文件保存在\n${result.file}`
      openPanel('saved', '导出完成')
      return
    }
    await api(action, data)
  } catch (failure) {
    error.textContent = failure.message
    return
  } finally {
    saving = submitter.disabled = false
  }
  if (sheet.open) sheet.close()
  selected = null
  form.reset()
  if (action === 'choice') {
    $('#late').onchange()
    $('#choice details').open = false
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

for (const form of document.forms) form.onsubmit = submit
for (const select of document.querySelectorAll('.filters select, #mask')) select.onchange = render
$('#close').onclick = () => { if (!saving) sheet.close() }
sheet.oncancel = event => { if (saving) event.preventDefault() }
sheet.onclose = () => {
  if (sheet.open) return
  selected = null
  for (const el of sheet.querySelectorAll('#events, #context, #compare, #warning, #saved')) el.replaceChildren()
  for (const form of sheet.querySelectorAll('form')) form.reset()
}
$('#again').onclick = () => review(selected)
$('#export').onclick = () => openPanel('backup', '导出所有记录')
$('#read-tab').onclick = () => view('read')
$('#write-tab').onclick = $('#first').onclick = () => view('write')
load({ opening: true }).then(() => view(entries.length ? 'read' : 'write')).catch(error => {
  $('#status').textContent = error.message
})
