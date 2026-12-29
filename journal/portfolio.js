import { afterClose, icon } from './motion.js'

const kinds = { stock: '股票', etf: 'ETF', index: '指数' }
const markets = { SH: '沪市 SH', SZ: '深市 SZ', BJ: '北交所 BJ', HK: '港股 HK', US: '美股 US' }
const purposes = { real: '实盘记录', paper: '模拟账户', hold: '持有对照' }
const currencies = { CNY: '人民币 CNY', HKD: '港元 HKD', USD: '美元 USD' }
const changes = { missing: '遗漏 · 保留', unknown: '未知', new: '新增', changed: '变更', same: '相同', cleared: '清零' }

function el(tag, text = '', style = '') {
  const node = document.createElement(tag)
  node.className = style
  node.textContent = text
  return node
}

function group(style, ...children) {
  const node = el('div', '', style)
  node.append(...children)
  return node
}

function button(action, label, click, style = 'soft') {
  const node = el('button', label, style)
  node.type = 'button'
  node.dataset.action = action
  node.addEventListener('click', click)
  return node
}

function withIcon(node, name, size = 17) {
  node.prepend(icon(name, size))
  return node
}

function emblem(kind) {
  const badge = el('span', '', `pf-emblem pf-${kind}`)
  badge.append(icon({ stock: 'chart', etf: 'layers', index: 'activity', cash: 'wallet' }[kind], 21))
  return badge
}

function field(label, name, options = {}) {
  const node = el('label', label)
  const { choices, ...attributes } = options
  const control = el(choices ? 'select' : 'input')
  if (choices) for (const [value, text] of Object.entries(choices)) control.add(new Option(text, value))
  Object.assign(control, { name, required: true, ...attributes })
  node.append(control)
  return node
}

function moment(iso) {
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

function today() {
  return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
}

function count(value) {
  if (value == null) return '未知'
  const [whole, fraction] = String(value).split('.')
  return Number(whole).toLocaleString('zh-CN') + (fraction ? `.${fraction}` : '')
}

function code(asset) {
  return `${asset.market} ${asset.code} · ${kinds[asset.kind]} · ${asset.currency}`
}

function range(asset) {
  return asset.valid_to ? `${asset.valid_from} 至 ${asset.valid_to}` : `${asset.valid_from} 起`
}

function origin(value) {
  return `${moment(value.as_of)} · ${value.source}`
}

function balance(label, value, unit) {
  const box = group('pf-balance', el('small', label))
  if (!value) box.append(el('strong', '未知'))
  else if (unit) box.append(el('strong', `${count(value.quantity)} ${unit}`), el('small', `可用 ${count(value.available)}`))
  else box.append(el('strong', count(value.amount)))
  if (value) box.append(el('small', origin(value)))
  return box
}

// 历史和预览用同一套差异展示，保留遗漏项原有的来源和时点。
function comparison(event, currency) {
  const body = group('pf-diff', el('strong', origin(event)),
    el('small', event.recorded_at ? `本地时间 · 写入于 ${moment(event.recorded_at)}` : '本地时间 · 尚未写入'))
  if (event.correction) body.append(el('p', '同一持仓时点的追加核对，原记录会保留。', 'pf-info'))
  const items = [...event.rows, event.cash]
  const missing = items.filter(item => item.status === 'missing').length
  if (missing) body.append(withIcon(el('p', `${missing} 项未填，沿用原值和原时点。请核对有无漏页。`, 'pf-alert'), 'info', 18))
  for (const item of items) {
    const asset = item.asset
    const unit = asset && (asset.kind === 'stock' ? '股' : '份')
    const tag = el('span', changes[item.status], ['cleared', 'missing'].includes(item.status) ? 'tag due' : 'tag')
    const identity = group('pf-identity', el('strong', asset?.name || `现金 · ${currency}`))
    if (asset) identity.append(el('small', `${code(asset)} · ${range(asset)}`))
    const row = group(`pf-item pf-${item.status}`, group('pf-between', emblem(asset?.kind || 'cash'), identity, tag))
    row.append(group('pf-pair', balance('原账', item.before, unit), icon('arrow'), balance('确认后', item.after, unit)))
    body.append(row)
  }
  return body
}

// 按持仓项数展示品种构成。账户里没有市价，图中不推算仓位或市值。
function positionCounts(assets) {
  const breakdown = group('pf-counts', el('small', '持仓构成 · 按项数'))
  const stock = assets.filter(item => item.kind === 'stock').length
  const split = stock / assets.length
  const ring = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  ring.setAttribute('viewBox', '0 0 64 64')
  ring.setAttribute('aria-hidden', 'true')
  for (const [kind, number] of [['stock', stock], ['etf', assets.length - stock]]) {
    if (!number) continue
    const label = el('span', kinds[kind], `pf-${kind}`)
    label.append(el('b', `${number} 项`))
    breakdown.append(label)
    const portion = document.createElementNS(ring.namespaceURI, 'circle')
    for (const [key, value] of Object.entries({ class: `pf-${kind}`, cx: 32, cy: 32, r: 26, pathLength: 1,
      'stroke-dasharray': `${number / assets.length} 1`, 'stroke-dashoffset': kind === 'stock' ? 0 : -split })) {
      portion.setAttribute(key, value)
    }
    ring.append(portion)
  }
  breakdown.prepend(ring)
  return breakdown
}

export function mountPortfolio(root, api, changed, compose) {
  let state, selected, busy = false, generation = 0
  const post = (action, data) => api(`portfolio/${action}`, data)
  const screen = group('pf-grid')
  const message = el('p', '', 'pf-info')
  message.setAttribute('role', 'status')
  message.tabIndex = -1
  const sheet = el('dialog')
  sheet.id = 'pf-sheet'
  sheet.setAttribute('aria-labelledby', 'pf-title')
  const error = el('p', '', 'error')
  error.setAttribute('role', 'alert')
  root.replaceChildren(message, screen, sheet)
  sheet.addEventListener('cancel', event => { if (busy) event.preventDefault() })
  afterClose(sheet, () => sheet.replaceChildren())

  function open(title, ...parts) {
    const heading = el('h2', title)
    heading.id = 'pf-title'
    heading.tabIndex = -1
    error.textContent = ''
    const close = withIcon(button('cancel', '关闭', () => { if (!busy) sheet.close() }), 'close')
    sheet.replaceChildren(group('line', heading, close), ...parts, error)
    if (!sheet.open) sheet.showModal()
    sheet.scrollTop = 0
    heading.focus({ preventScroll: true })
  }

  async function run(work) {
    if (busy) return
    busy = true
    error.textContent = ''
    const controls = [...sheet.querySelectorAll('button, input, select')].filter(item => !item.disabled)
    try {
      const pending = work()
      for (const item of controls) item.disabled = true
      await pending
    } catch (failure) {
      error.textContent = failure.message
      error.scrollIntoView({ block: 'nearest' })
    } finally {
      for (const item of controls) item.disabled = false
      busy = false
    }
  }

  function form(id, label, submit, ...fields) {
    const node = el('form')
    node.id = `pf-${id}`
    node.autocomplete = 'off'
    const action = el('button', label, id.startsWith('delete') ? 'primary destroy' : 'primary')
    action.type = 'submit'
    node.append(...fields, action)
    node.addEventListener('submit', event => {
      event.preventDefault()
      run(() => submit(Object.fromEntries(new FormData(node))))
    })
    return node
  }

  async function save(action, data, success) {
    const result = await post(action, data)
    if (action === 'account') selected = result.id
    sheet.close()
    message.textContent = success
    try {
      await Promise.all([refresh(), changed()])
    } catch {
      message.textContent += ' 列表未更新，请刷新后核对。'
    }
    if (!root.hidden) {
      message.focus({ preventScroll: true })
      message.scrollIntoView({ block: 'nearest' })
    }
  }

  function addAccount() {
    open('新建账户', form('account', '创建账户', data => save('account', data, '已创建独立账户。'),
      el('p', '使用自己的别名即可，请勿填写真实账号。这里创建的持有对照须手动核对。', 'pf-info'),
      field('账户别名', 'name', { maxLength: 40, placeholder: '例如，海风观察' }),
      group('pf-pair', field('用途', 'kind', { choices: purposes }), field('币种', 'currency', { choices: currencies })),
      el('small', '一个账户只记一种币种。其他币种请另建账户。')))
  }

  function addAsset() {
    const editor = form('asset', '保存标的', data => save('asset', data, '已加入标的库。'),
      field('标的名称', 'name', { maxLength: 40, placeholder: '例如，风屿机电' }),
      group('pf-pair', field('市场', 'market', { choices: markets }), field('品种', 'kind', { choices: kinds })),
      group('pf-pair', field('代码', 'code', { maxLength: 20, placeholder: '保留开头的 0' }),
        field('币种', 'currency', { choices: currencies })),
      group('pf-pair', field('生效日期', 'valid_from', { type: 'date' }),
        field('截止日期（选填）', 'valid_to', { type: 'date', required: false })),
      el('small', '按东八区日期计算，含首尾两天。同市场、品种和代码的日期不能重叠。指数仅供研究。'))
    const { market, currency } = editor.elements
    market.addEventListener('change', () => { currency.value = { US: 'USD', HK: 'HKD' }[market.value] || 'CNY' })
    open('新增标的', editor)
  }

  function closeAsset(asset) {
    const min = [today(), asset.valid_from].sort().at(-1)
    open('设置截止日', form('close', '确认截止日', data => save('close', { id: asset.id, ...data }, '已设置截止日。'),
      el('p', `${asset.name} · ${code(asset)} · ${range(asset)}`),
      el('p', '仅能设置一次。截止日当天仍有效，之后同代码的标的须另建。', 'pf-alert'),
      field('截止日期（东八区）', 'valid_to', { type: 'date', min }), field('输入“结束”确认', 'confirm', { pattern: '结束' })))
  }

  function remove(item, account = false) {
    const action = account ? 'delete-account' : 'delete-asset'
    const payload = account ? { account_id: item.id, version: item.version } : { id: item.id }
    const title = account ? '删除账户' : '删除标的'
    const copy = account ? `将永久删除「${item.name}」的全部持仓、现金和 ${item.version} 次核对记录。`
      : `将删除「${item.name} · ${code(item)} · ${range(item)}」。核对历史仍引用的标的无法删除。`
    open(title, form(action, `永久${title}`, data => save(action, { ...payload, ...data }, `已${title}。`),
      el('p', copy, 'pf-alert'), el('small', '无法撤销。已有手记中的快照、其他账户和导出副本仍会保留。'),
      field('输入“删除”确认', 'confirm', { pattern: '删除' })))
  }

  function catalog() {
    const title = withIcon(el('h2', '标的库'), 'layers', 21)
    const total = el('span', String(state.assets.length), 'pf-total')
    title.append(total)
    const box = group('paper pf-catalog', group('pf-between', title, withIcon(button('asset', '新增标的', addAsset), 'plus')))
    if (!state.assets.length) {
      box.append(group('pf-start', icon('layers', 30), el('h3', '登记第一只标的'),
        el('p', '先登记股票或 ETF，核对时直接选取。指数也可收入库中，供写手记时引用。', 'pf-hint')))
      return box
    }
    const search = el('input')
    search.type = 'search'
    search.placeholder = '查名称、市场或代码'
    search.setAttribute('aria-label', '在标的库中查找')
    search.autocomplete = 'off'
    const list = group('pf-library')
    const entries = new Map()
    let renderedDay
    const render = () => {
      list.replaceChildren()
      const query = search.value.trim().toUpperCase()
      const day = today()
      if (renderedDay !== day) {
        entries.clear()
        renderedDay = day
      }
      for (const asset of state.assets) {
        if (!`${asset.name} ${code(asset)}`.toUpperCase().includes(query)) continue
        if (entries.has(asset)) {
          list.append(entries.get(asset))
          continue
        }
        const details = el('details')
        const heading = el('summary')
        const identity = el('span', '', 'pf-identity')
        identity.append(el('strong', asset.name))
        const badge = asset.valid_to && asset.valid_to < day ? '已截止' : asset.valid_from > day ? '未生效'
          : asset.kind === 'index' ? '仅研究' : ''
        if (badge) identity.append(el('span', badge, 'tag due'))
        identity.append(el('small', code(asset)), el('small', range(asset)))
        heading.append(emblem(asset.kind), identity)
        const actions = group('pf-buttons', withIcon(button('compose', '记一笔', () => compose({ assetIds: [asset.id] })), 'edit'))
        if (!asset.valid_to) actions.append(button('close', '设截止日', () => closeAsset(asset)))
        actions.append(button('delete-asset', '删除标的', () => remove(asset), 'danger'))
        details.append(heading, group('pf-more', el('small', `标的 ID · ${asset.id}`), actions))
        entries.set(asset, details)
        list.append(details)
      }
      total.textContent = query ? `${list.childElementCount} / ${state.assets.length}` : String(state.assets.length)
      if (!list.childElementCount) list.append(el('small', '没有找到匹配的标的。', 'pf-none'))
    }
    search.addEventListener('input', render)
    render()
    box.append(group('pf-search', icon('search', 18), search), list, el('small', '日期按东八区计算。展开标的可查看独立 ID。'))
    return box
  }

  function check(account) {
    const assets = state.assets.filter(a => a.kind !== 'index' && a.currency === account.currency)
    const choices = { '': '选择标的' }
    for (const a of assets) choices[a.id] = `${a.name} · ${code(a)} · ${range(a)}`
    const rows = group('pf-rows')
    const add = withIcon(button('add-row', '添加一行', () => addRow().focus()), 'plus')
    add.disabled = !assets.length
    function addRow(previous) {
      const pick = field('标的', 'asset_id', { choices, value: previous?.asset_id || '', required: false })
      const amount = { required: false, inputMode: 'numeric', pattern: '[0-9]{1,12}', title: '请填写 12 位以内的非负整数' }
      const remove = button('remove-row', '移除本行', () => { row.remove(); add.focus() })
      const row = group('pf-entry', pick, group('pf-pair', field('持有数量', 'quantity', amount),
        field('可用数量（选填）', 'available', { ...amount, placeholder: '留空为未知' })))
      const hint = el('small')
      const selectedAsset = el('small', '', 'pf-selection')
      selectedAsset.setAttribute('aria-live', 'polite')
      pick.after(selectedAsset)
      const select = pick.querySelector('select')
      function prior() {
        const old = account.positions.find(p => p.asset_id === select.value)
        selectedAsset.textContent = select.value ? choices[select.value] : ''
        hint.textContent = old ? `原账 ${count(old.quantity)} · 可用 ${count(old.available)}` : '数量按股或份填写'
      }
      select.addEventListener('change', prior)
      prior()
      row.append(group('pf-between', hint, remove))
      rows.append(row)
      return select
    }
    if (account.positions.length) account.positions.forEach(addRow)
    else if (assets.length) addRow()
    const editor = form('check', '预览差异', async data => {
      const positions = []
      for (const row of rows.children) {
        const [asset_id, quantity, available] = [...row.querySelectorAll('select, input')].map(c => c.value.trim())
        if (!quantity && !available && (!asset_id || account.positions.some(p => p.asset_id === asset_id))) continue
        if (!quantity || !asset_id) throw new Error('请为每行选择标的并填写持有数量，或移除该行。')
        positions.push({ asset_id, quantity, available: available || null })
      }
      const payload = { account_id: account.id, version: account.version, source: data.source,
        as_of: new Date(data.as_of).toISOString(), positions }
      if (data.cash.trim()) payload.cash = data.cash.trim()
      const preview = await post('preview', payload)
      const back = withIcon(button('back', '返回修改', edit), 'back')
      const confirm = button('confirm', '确认写入', () => run(() => save('confirm',
        { ...payload, token: preview.token, confirm: '确认' }, `已完成第 ${preview.version} 次核对。`)), '')
      open(`核对差异 · ${account.name}`, comparison(preview, account.currency),
        el('small', `预览有效至 ${moment(preview.expires_at)}。确认只更新余额，不记录成交。`), group('actions', back, withIcon(confirm, 'check')))
    }, group('pf-pair', field('持仓时点（本地）', 'as_of', { type: 'datetime-local' }),
      field('来源', 'source', { maxLength: 120, placeholder: '例如，收盘对账单' })),
    field(`现金余额 · ${account.currency}（选填）`, 'cash', { inputMode: 'decimal', required: false,
      placeholder: account.cash == null ? '留空为未知' : `留空沿用 ${count(account.cash)}` }),
    el('p', '只填本次核实的行。整行留空或移除会保留原账，清仓须填 0。填了持有数量，可用数量留空就记为未知。', 'pf-info'),
    rows, assets.length ? add : el('small', '暂无同币种的股票或 ETF。可先核对现金，或关闭后新增标的。'))
    function edit() { open(`核对持仓 · ${account.name}`, editor) }
    edit()
  }

  function history(account) {
    open(`核对历史 · ${account.name}`, el('p', '正在读取记录…'))
    run(async () => {
      const events = await post('history', { account_id: account.id })
      const list = group('pf-history')
      for (const item of events.history) {
        const details = el('details')
        details.append(withIcon(el('summary', `第 ${item.version} 次 · ${origin(item)}`), 'history'))
        details.addEventListener('toggle', () => {
          if (details.open && details.childElementCount === 1) details.append(comparison(item, account.currency))
        })
        list.append(details)
      }
      if (list.firstChild) list.firstChild.open = true
      open(`核对历史 · ${account.name}`, list)
    })
  }

  function dashboard(account) {
    const create = button('account', '新建账户', addAccount, account ? 'soft' : '')
    const reload = button('refresh', '刷新', async () => {
      reload.disabled = true
      try {
        await refresh()
        message.textContent = '已刷新账户和标的库。'
        root.querySelector('[data-action=refresh]').focus()
      } catch (failure) {
        message.textContent = failure.message
        reload.disabled = false
      }
    }, 'pf-reload')
    const heading = group('pf-between', withIcon(el('h2', '我的账户'), 'wallet', 21),
      withIcon(reload, 'refresh'), withIcon(create, 'plus'))
    const box = group('paper pf-dashboard', heading)
    if (!account) {
      box.append(group('pf-start', icon('wallet', 30), el('h3', '按对账单核对一次余额'),
        el('p', '新建账户，选好用途和币种。添加标的后，填写核对时点、来源和数量，逐行看过差异再确认。', 'pf-hint')))
    } else {
      const picker = el('select')
      picker.id = 'pf-select'
      picker.setAttribute('aria-label', '选择账户')
      for (const a of state.accounts) picker.add(new Option(`${a.name} · ${purposes[a.kind]} · ${a.currency}`, a.id))
      picker.value = account.id
      picker.addEventListener('change', () => {
        selected = picker.value
        message.textContent = ''
        render()
        root.querySelector('#pf-select').focus()
      })
      const actions = group('pf-buttons')
      if (!account.automatic_hold) actions.append(withIcon(button('check', '核对持仓', () => check(account), ''), 'checkCircle'))
      if (account.positions.length) {
        const scenario = el('button', '比较情景', 'soft')
        scenario.type = 'button'
        scenario.dataset.scenario = account.id
        actions.append(withIcon(scenario, 'compare'))
      }
      if (account.version) actions.append(withIcon(button('history', `核对历史 · ${account.version}`, () => history(account)), 'history'))
      const cashText = count(account.cash)
      const cash = group('pf-cash', el('small', `现金余额 · ${account.currency}`),
        el('strong', cashText, cashText.length > 12 ? 'pf-long' : ''))
      if (account.cash_as_of) {
        cash.append(el('small', `${moment(account.cash_as_of)} · ${account.cash_source}`))
        if (account.cash_as_of !== account.as_of || account.cash_source !== account.source) {
          cash.append(el('span', '沿用原账', 'tag due'))
        }
      }
      const summary = group('pf-metrics', cash, group('pf-held', el('small', '已录持仓'),
        el('strong', account.version ? `${account.positions.length} 项` : '未核对')))
      const byId = new Map(state.assets.map(asset => [asset.id, asset]))
      const holdings = account.positions.map(pos => byId.get(pos.asset_id))
      if (holdings.length) summary.append(positionCounts(holdings))
      const last = el('small', '', 'pf-last')
      if (account.version) last.append(el('span', '最近变动（本地）'), el('span', origin(account)))
      else last.textContent = '尚未核对。请按实际持仓和现金填写。'
      box.append(picker, summary, actions, withIcon(last, 'clock', 15))
      if (account.automatic_hold) box.append(el('p', '自动持有对照只同步外部资金流和公司行动。原账户的交易不改变这份持仓。', 'pf-info'))
      for (const [i, pos] of account.positions.entries()) {
        const asset = holdings[i]
        const identity = group('pf-identity', el('strong', asset.name), el('small', code(asset)), el('small', origin(pos)))
        if (pos.as_of !== account.as_of || pos.source !== account.source) identity.append(el('span', '沿用原账', 'tag due'))
        if (asset.valid_to) identity.append(el('small', asset.valid_to < today()
          ? `标的已于 ${asset.valid_to} 截止` : `有效至 ${asset.valid_to}`))
        const amount = group('pf-amount', el('strong', `${count(pos.quantity)} ${asset.kind === 'stock' ? '股' : '份'}`),
          el('small', `可用 ${count(pos.available)}`))
        const composeButton = withIcon(button('compose', '记一笔', () => compose({ assetIds: [asset.id] })), 'edit', 16)
        const position = group('pf-position', emblem(asset.kind), identity, amount, composeButton)
        if (pos.source.length > 24 || pos.quantity >= 1000000) position.classList.add('pf-long')
        box.append(position)
      }
    }
    const footer = group('pf-between pf-privacy', withIcon(el('small', '仅本人可见 · 持仓明细不公开'), 'shield', 15))
    if (account && !account.automatic_hold) footer.append(button('delete-account', '删除账户', () => remove(account, true), 'danger'))
    box.append(footer)
    return box
  }

  function render() {
    const account = state.accounts.find(a => a.id === selected) || state.accounts[0]
    selected = account?.id
    screen.replaceChildren(dashboard(account), catalog())
  }

  async function refresh() {
    const current = ++generation
    const result = await post('state', {})
    if (current !== generation) return
    state = result
    render()
  }
  return refresh
}
