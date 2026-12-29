import { afterClose, appear, icon } from './motion.js'

// 研究簿只通过主页面提供的本机接口读写。用户原文始终用 textContent 展示。
const topicFields = [
  ['judgment', '我的判断', '预计什么时候能看到什么变化？'],
  ['evidence', '支持证据', '当时看到的事实、出处和日期'],
  ['counter', '反例', '哪些事实支持另一种解释？'],
  ['invalidation', '失效条件', '出现什么情况，我会放弃原判断？'],
  ['check_date', '复查日期']
]
const ruleFields = [
  ['statement', '适用情形和做法', '遇到什么情况，我打算怎么做？'],
  ['reason', '缘由', '这条规则来自哪次复盘？为什么要改？'],
  ['counter', '反例与例外', '什么情况下不适用？'],
  ['test', '如何验证', '下次记录哪些事实，能看出是否有用？']
]
const actions = { topic: '判断', propose: '提案', activate: '启用', disable: '停用' }
const fieldIcons = {
  evidence: 'checkCircle', counter: 'compare', invalidation: 'shield', check_date: 'calendar',
  reason: 'document', test: 'target'
}
const actionIcons = { 'new-topic': 'plus', 'new-rule': 'plus', refresh: 'refresh', history: 'history',
  compose: 'note', activate: 'check', restore: 'back', close: 'close' }

function el(tag, text = '', className = '') {
  const node = document.createElement(tag)
  node.textContent = text
  node.className = className
  return node
}

function button(action, text, click, style = 'soft') {
  const node = el('button', text, style)
  node.type = 'button'
  node.dataset.action = action
  if (actionIcons[action]) node.prepend(icon(actionIcons[action], 17))
  node.addEventListener('click', click)
  return node
}

function today() {
  const now = new Date()
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10)
}

function moment(item) {
  return new Date(item.recorded_at).toLocaleString('zh-CN', { hour12: false })
}

function ref({ id, version }) {
  return { id, version }
}

function fields(kind) {
  return kind === 'topic' ? topicFields : ruleFields
}

function content(item, compact = false) {
  const block = el('div', '', `rb-text rb-${item.kind}-text`)
  block.append(el('h3', item.title))
  const facts = el('div', '', 'rb-facts')
  for (const [key, label] of fields(item.kind)) {
    if (!item[key] || (compact && key === 'check_date')) continue
    let group = block
    if (fieldIcons[key]) {
      group = el('div', '', `rb-${key}`)
      const heading = el('small', label)
      heading.prepend(icon(fieldIcons[key], 16))
      group.append(heading)
      facts.append(group)
    }
    const value = el('p', item[key])
    if (compact && (item[key].length > 140 || item[key].split('\n').length > 5)) {
      const more = el('details')
      const summary = el('summary', '展开全文')
      more.append(summary, value)
      more.addEventListener('toggle', () => { summary.textContent = more.open ? '收起全文' : '展开全文' })
      const preview = [...item[key]].slice(0, 95).join('').split('\n').slice(0, 3).join('\n')
      group.append(el('p', preview + '…', 'rb-excerpt'), more)
    } else group.append(value)
  }
  if (facts.childElementCount) block.append(facts)
  return block
}

export function mountResearch(root, api, changed, compose) {
  const tools = el('div', '', 'rb-tools')
  const search = el('input')
  search.type = 'search'
  search.autocomplete = 'off'
  search.placeholder = '搜索当前的标题、判断或证据'
  search.setAttribute('aria-label', '搜索研究主题和个人规则')
  const searchBox = el('div', '', 'rb-search')
  searchBox.append(icon('search', 19), search)
  const matches = el('small', '', 'rb-matches')
  matches.setAttribute('role', 'status')
  tools.append(searchBox, matches, button('refresh', '刷新', () => refresh()))
  const tabs = el('div', '', 'rb-tabs')
  const columns = el('div', '', 'rb-columns')
  const status = el('p', '', 'rb-status')
  status.setAttribute('role', 'status')
  const error = el('p', '', 'error')
  error.setAttribute('role', 'alert')
  const dialog = el('dialog')
  dialog.setAttribute('aria-labelledby', 'rb-heading')
  root.replaceChildren(tools, status, error, tabs, columns, dialog)
  let data = { topics: [], rules: [] }
  let sequence = 0
  let saving = false

  function switchTo(kind) {
    status.textContent = ''
    if (columns.dataset.show && kind !== columns.dataset.show && matchMedia('(max-width: 760px)').matches) {
      appear(columns, kind === 'topic' ? -12 : 12, 0, 230)
    }
    columns.dataset.show = kind
    for (const tab of tabs.children) tab.setAttribute('aria-pressed', tab.dataset.action === kind)
  }

  function lane(kind, label, add) {
    const tab = button(kind, label, () => switchTo(kind))
    tabs.append(tab)
    const section = el('section', '', `rb-${kind}`)
    const top = el('div', '', 'line')
    const title = el('h2', label)
    const count = el('span')
    title.prepend(icon(kind === 'topic' ? 'target' : 'shield', 21))
    title.append(count)
    top.append(title, button(`new-${kind}`, add, () => edit(kind)))
    const list = el('div', '', 'rb-list')
    section.append(top, list)
    columns.append(section)
    return { list, update(n) { count.textContent = ` ${n}`; tab.textContent = `${label} ${n}` } }
  }

  const topics = lane('topic', '研究主题', '新建主题')
  const rules = lane('rule', '个人规则', '提出规则')
  switchTo('topic')
  search.addEventListener('input', () => {
    status.textContent = ''
    render()
  })
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault() })
  afterClose(dialog, () => dialog.replaceChildren())

  function open(title, body) {
    const bar = el('div', '', 'line')
    const heading = el('h2', title)
    heading.id = 'rb-heading'
    heading.tabIndex = -1
    bar.append(heading, button('close', '关闭', () => { if (!saving) dialog.close() }))
    dialog.replaceChildren(bar, body)
    if (!dialog.open) dialog.showModal()
    heading.focus()
    dialog.scrollTop = 0
  }

  function formFor(action, base, submitText, message) {
    const form = el('form')
    form.autocomplete = 'off'
    form.method = 'dialog'
    const inputs = el('fieldset')
    const issue = el('p', '', 'error')
    issue.setAttribute('role', 'alert')
    const submit = el('button', submitText, action === 'disable' ? 'primary destroy' : 'primary')
    submit.type = 'submit'
    form.dataset.action = action
    form.append(inputs, issue, submit)
    form.addEventListener('submit', async event => {
      event.preventDefault()
      if (saving) return
      const payload = { ...base, ...Object.fromEntries(new FormData(form)) }
      saving = submit.disabled = inputs.disabled = true
      issue.textContent = ''
      let result
      try {
        result = await api(`research/${action}`, payload)
      } catch (failure) {
        issue.textContent = failure.message
        return
      } finally {
        saving = submit.disabled = inputs.disabled = false
      }
      dialog.close()
      search.value = ''
      switchTo(action === 'topic' ? 'topic' : 'rule')
      status.textContent = message
      await refresh(result.id)
      try { await changed() } catch { error.textContent = '已写入本机，手记选项更新失败。请刷新页面。' }
    })
    return { form, inputs }
  }

  function edit(kind, latest, source = latest) {
    const topic = kind === 'topic'
    const { form, inputs } = formFor(topic ? 'topic' : 'propose', latest ? ref(latest) : {},
      topic ? (latest ? '保存新版判断' : '保存主题') : '保存提案',
      topic ? '研究主题已保存。' : '提案已保存，核对并确认后才启用。')
    if (source) inputs.append(el('small', `沿用第 ${source.version} 版内容，保存后新增一版，旧版保留。`))
    if (!topic) inputs.append(el('small', '保存只会留下提案，启用需要另行确认。'))
    const title = ['title', topic ? '研究主题' : '规则名称', topic ? '例如，海风项目能否按期交付？' : '例如，等交付日确定再调整']
    for (const [key, label, hint] of [title, ...fields(kind)]) {
      const wrap = el('label', label)
      const input = el(['title', 'check_date'].includes(key) ? 'input' : 'textarea')
      input.name = key
      input.required = ['title', 'judgment', 'statement'].includes(key)
      if (!input.required) wrap.append(el('span', ' 选填'))
      if (key === 'check_date') {
        input.type = 'date'
        input.max = '9999-12-31'
        wrap.className = 'date'
      } else {
        input.placeholder = hint
        input.maxLength = key === 'title' ? 80 : 4000
        if (key !== 'title') input.rows = 2
      }
      input.value = source?.[key] || ''
      wrap.append(input)
      inputs.append(wrap)
    }
    const proposal = latest?.action === 'propose' ? '修改提案' : '再提一版'
    open(topic ? (latest ? '更新判断' : '新建主题') : (latest ? proposal : '提出规则'), form)
    form.elements.namedItem('title').focus()
  }

  function confirmRule(latest, active, enable) {
    const word = enable ? '启用' : '停用'
    const { form, inputs } = formFor(enable ? 'activate' : 'disable', { ...ref(latest), confirm: word },
      `确认${word}`, `规则已${word}，以前的手记仍保留当时的版本。`)
    if (active) inputs.append(el('small', `使用中 · 第 ${active.version} 版`), content(active))
    if (enable) {
      inputs.append(el('small', `待确认 · 第 ${latest.version} 版`), content(latest))
      inputs.append(el('p', active ? '确认后用这份提案替换现行规则。' : '确认后，新手记就可以引用这条规则。', 'rb-note'))
    } else {
      const pending = latest.action === 'propose' ? `第 ${latest.version} 版提案也会收进历史。` : ''
      inputs.append(el('p', `停用后，新手记不能再引用这条规则。${pending}以往的手记不受影响。`, 'rb-note'))
    }
    open(`核对并${word}规则`, form)
  }

  async function history(latest) {
    const list = el('div', '正在读取…', 'rb-history')
    open('历次版本', list)
    try {
      const { versions } = await api('research/history', ref(latest))
      list.replaceChildren()
      for (const item of versions.reverse()) {
        const detail = el('details')
        detail.open = item.version === latest.version
        const from = item.from_version ? `第 ${item.from_version} 版` : ''
        const heading = el('summary')
        heading.append(el('strong', `第 ${item.version} 版 · ${actions[item.action]}${from}`), el('small', moment(item)))
        detail.append(heading, content(item))
        if (!detail.open) detail.append(button('restore', item.kind === 'topic' ? '用这版更新判断' : '用这版另提方案',
          () => edit(item.kind, latest, item)))
        list.append(detail)
      }
    } catch (failure) { list.replaceChildren(el('p', failure.message, 'error')) }
  }

  function card(latest, active) {
    const block = el('article', '', 'paper')
    block.dataset.id = latest.id
    block.tabIndex = -1
    const topic = latest.kind === 'topic'
    const pending = latest.action === 'propose'
    const item = active || latest
    const tags = el('div', '', 'rb-meta')
    const state = active ? '使用中' : pending ? '待确认' : '已停用'
    if (!topic) {
      const badge = el('span', state, `tag ${active ? '' : pending ? 'due' : 'rb-off'}`)
      badge.prepend(icon(active ? 'checkCircle' : pending ? 'clock' : 'pause', 14))
      tags.append(badge)
    }
    if (topic && item.check_date) {
      const due = item.check_date <= today()
      const badge = el('span', `${due ? '待复查' : '复查'} ${item.check_date}`, due ? 'tag due' : 'tag topic')
      badge.prepend(icon('calendar', 15))
      tags.append(badge)
    }
    tags.append(el('small', `第 ${item.version} 版 · ${moment(item)}`))
    const links = el('div', '', 'actions')
    links.append(button('history', '历次版本', () => history(latest)))
    if (active) links.append(button('disable', '停用', () => confirmRule(latest, active, false), 'danger'))
    if (topic || !pending) {
      links.append(button('edit', topic ? '更新判断' : '再提一版', () => edit(latest.kind, latest)))
    }
    if (topic || active) links.append(button('compose', '带入手记', async () => {
      try { await compose({ refs: [{ kind: item.kind, ...ref(item) }] }) }
      catch (failure) { error.textContent = failure.message }
    }, ''))
    block.append(tags, content(item, true), links)
    if (pending) {
      const controls = active ? el('div', '', 'actions') : links
      if (active) {
        const proposal = el('div', '', 'rb-pending')
        proposal.append(el('span', `待确认 · 第 ${latest.version} 版`, 'tag due'), content(latest, true), controls)
        block.append(proposal)
      }
      controls.append(button('edit', '修改提案', () => edit('rule', latest)),
        button('activate', '核对启用', () => confirmRule(latest, active, true), ''))
    }
    return block
  }

  // 同一次读取中搜索只筛选卡片，沿用展开状态。刷新返回的新对象和跨日的复查标记重新渲染。
  let cards = new WeakMap()
  let renderedDay
  function currentCard(latest, active) {
    if (!cards.has(latest)) cards.set(latest, card(latest, active))
    return cards.get(latest)
  }

  function render() {
    const query = search.value.trim().toLowerCase()
    const match = item => item && `${item.title}\n${item.summary}`.toLowerCase().includes(query)
    const selectedTopics = data.topics.filter(match)
    const selectedRules = data.rules.filter(({ latest, active }) => match(latest) || match(active))
    const day = today()
    if (day !== renderedDay) {
      cards = new WeakMap()
      renderedDay = day
    }
    const due = item => Boolean(item.check_date && item.check_date <= day)
    selectedTopics.sort((a, b) => Number(due(b)) - Number(due(a)))
    matches.textContent = query ? `找到 ${selectedTopics.length} 个主题、${selectedRules.length} 条规则` : ''
    topics.update(selectedTopics.length)
    rules.update(selectedRules.length)
    topics.list.replaceChildren(...selectedTopics.map(item => currentCard(item)))
    rules.list.replaceChildren(...selectedRules.map(({ latest, active }) => currentCard(latest, active)))
    for (const [lane, message] of [[topics, '写下一个可以检验的判断。到复查日，再对照当初的证据和反例。'],
      [rules, '把复盘中的经验写成提案。亲自确认启用后，才可带入新手记。']]) {
      if (!lane.list.childElementCount) {
        const empty = el('div', '', 'paper rb-empty')
        empty.append(icon(query ? 'search' : lane === topics ? 'target' : 'shield', 32),
          el('p', query ? '没有匹配的记录。' : message))
        lane.list.append(empty)
      }
    }
  }

  async function refresh(focusId) {
    const request = ++sequence
    error.textContent = ''
    if (!focusId) status.textContent = ''
    try {
      const result = await api('research/list', {})
      if (sequence !== request) return
      data = result
      render()
      if (focusId && !root.hidden && !dialog.open) {
        columns.querySelector(`[data-id="${focusId}"]`)?.focus()
      }
    } catch (failure) {
      if (sequence === request) error.textContent = failure.message
    }
  }
  return () => refresh()
}
