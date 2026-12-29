(() => {
  const { assets, choices, initial, cash, fee, compare, review } = globalThis.InvestmentCase
  const element = id => document.getElementById(id)
  const money = amount => (amount / 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
  const signed = amount => `${amount > 0 ? '+' : ''}${money(amount)}`

  function addRow(id, ...values) {
    const row = element(id).insertRow()
    for (const value of values) row.insertCell().textContent = value
    return row
  }

  element('total').textContent = `共 ${money(initial)} 元`
  for (const item of assets) {
    const row = addRow('assets', item.name, `${item.quantity} ${item.unit}`,
      money(item.price), money(item.quantity * item.price))
    const tag = document.createElement('span')
    tag.textContent = item.type
    row.cells[0].append(tag)
  }

  function scenario(change, name) {
    const prices = assets.map(item => Math.round(item.price * (100 + change) / 100))
    const result = compare(prices)
    addRow('scenarios', name, signed(result.hold), signed(result.reduce))
    return money(Math.abs(result.difference))
  }

  const up = scenario(10, '同涨 10%')
  const down = scenario(-10, '同跌 10%')
  element('gap').textContent = `上涨时减仓少赚 ${up} 元，下跌时持有多亏 ${down} 元。`
  const sold = assets.map(item => `${item.type} ${item.quantity / 2} ${item.unit}`).join('、')
  element('trade').textContent = `持有即保留全部仓位。减仓即卖出${sold}，扣除 0.1% 费用共 ${money(fee)} 元，留下现金 ${money(cash)} 元。`

  const form = element('decision')
  const note = element('note')
  let original
  let alternateShown = false
  form.reset()
  note.addEventListener('input', () => note.setCustomValidity(''))
  form.addEventListener('submit', event => {
    event.preventDefault()
    if (!note.value.trim()) {
      note.setCustomValidity('请先写下当时的想法')
      note.reportValidity()
      return
    }
    original = review(form.elements.choice.value, note.value)
    element('record').textContent = `第 0 日的想法 · ${choices[original.choice]}`
    element('thought').textContent = original.note
    form.hidden = true
    element('review').hidden = false
    showEnding(false)
  })

  function showEnding(alternate) {
    alternateShown = alternate
    const result = alternate ? review(original.choice, original.note, 'alternate') : original
    element('ending').textContent = alternate ? '假设结局二' : '假设结局一'
    element('switch').textContent = alternate ? '返回原结局' : '查看另一种结局'
    element('prices').replaceChildren()
    element('outcomes').replaceChildren()
    assets.forEach((item, index) => {
      const price = result.prices[index]
      const pct = Math.round((price / item.price - 1) * 100)
      const line = document.createElement('span')
      line.textContent = `${item.type} ${money(price)} 元（${pct > 0 ? '+' : ''}${pct}%）`
      element('prices').append(line)
    })
    for (const [key, name] of Object.entries(choices)) {
      const row = document.createElement('div')
      row.textContent = name
      if (result.choice === key) {
        row.className = 'chosen'
        row.append(' · 你的选择')
      }
      const value = document.createElement('strong')
      value.textContent = `${signed(result[key])} 元`
      row.append(value)
      element('outcomes').append(row)
    }
    element('settlement').textContent = `减仓已扣费 ${money(fee)} 元，期末现金 ${money(cash)} 元。`
    const gap = money(Math.abs(result.difference))
    const change = result.difference > 0 ? '多赚' : '多亏'
    element('cost').textContent = `持有比减仓${change} ${gap} 元。你选择${choices[result.choice]}，机会成本为 ${money(result.opportunityCost)} 元。`
    element('end').focus()
    element('end').scrollIntoView({ block: 'nearest' })
  }

  element('switch').addEventListener('click', () => showEnding(!alternateShown))
  element('reset').addEventListener('click', () => {
    original = undefined
    form.reset()
    element('review').hidden = true
    for (const id of ['prices', 'outcomes', 'settlement', 'cost', 'thought', 'record', 'ending', 'switch']) element(id).replaceChildren()
    form.hidden = false
    element('start').focus()
  })
})()
