// 金额统一用分。两个方案均按第 0 日收盘价决策，期末持仓只估值。
globalThis.InvestmentCase = (() => {
  const assets = Object.freeze([
    Object.freeze({ name: '风屿机电', type: '股票', unit: '股', quantity: 200, price: 2000 }),
    Object.freeze({ name: '潮汐风电', type: 'ETF', unit: '份', quantity: 1000, price: 200 })
  ])
  const choices = Object.freeze({ hold: '主动持有', reduce: '减仓一半' })
  const endings = Object.freeze({
    original: Object.freeze([1840, 208]),
    alternate: Object.freeze([2160, 192])
  })
  const initial = assets.reduce((sum, item) => sum + item.quantity * item.price, 0)
  const charges = assets.map(item => Math.round(item.price * (item.quantity / 2) / 1000))
  const fee = charges.reduce((sum, amount) => sum + amount, 0)
  const cash = initial / 2 - fee

  function compare(prices) {
    if (!Array.isArray(prices) || prices.length !== assets.length) {
      throw new TypeError('请为每项资产提供期末单价')
    }
    let value = 0
    for (const [index, asset] of assets.entries()) {
      const price = prices[index]
      if (!Number.isSafeInteger(price) || price < 0) throw new RangeError('单价须为非负整数分')
      value += asset.quantity * price
      if (!Number.isSafeInteger(value)) throw new RangeError('合计市值超过整数分的精确计算范围')
    }
    const hold = value - initial
    const reduce = value / 2 + cash - initial
    return { hold, reduce, difference: hold - reduce }
  }

  function review(choice, note, ending = 'original') {
    if (typeof choice !== 'string' || !Object.hasOwn(choices, choice)) throw new Error('请先选择一种方案')
    if (typeof note !== 'string' || !note.trim()) throw new Error('请先写下当时的想法')
    if (typeof ending !== 'string' || !Object.hasOwn(endings, ending)) throw new Error('未知结局')
    const prices = endings[ending]
    const results = compare(prices)
    const other = choice === 'hold' ? 'reduce' : 'hold'
    return Object.freeze({
      choice, note: note.trim(), prices, ...results,
      opportunityCost: Math.max(0, results[other] - results[choice])
    })
  }

  return Object.freeze({ assets, choices, initial, fee, cash, compare, review })
})()
