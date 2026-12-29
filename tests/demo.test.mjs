import { test } from 'node:test'
import assert from 'node:assert/strict'
import '../demo/core.js'

const { assets, initial, fee, cash, compare, review } = globalThis.InvestmentCase

test('各卖一半，扣除两笔卖出费用后保留现金', () => {
  assert.deepEqual(assets.map(item => item.quantity / 2), [100, 500])
  assert.equal(initial, 600000)
  assert.equal(fee, 300)
  assert.equal(cash, 299700)
  assert.deepEqual(compare([2000, 200]), { hold: 0, reduce: -300, difference: 300 })
})

test('同涨 10% 时减仓少赚 303 元，同跌 10% 时持有多亏 297 元', () => {
  assert.deepEqual(compare([2200, 220]), { hold: 60000, reduce: 29700, difference: 30300 })
  assert.deepEqual(compare([1800, 180]), { hold: -60000, reduce: -30300, difference: -29700 })
})

test('资产归零时仍保留现金，缺价、负价与小数分不参与估值', () => {
  assert.equal(compare([0, 0]).reduce, -300300)
  for (const invalid of [[1000], [0, -1], [1.2, 2], [NaN, 0]]) {
    assert.throws(() => compare(invalid))
  }
})

test('单价合法但合计金额超出精确范围时拒绝估算', () => {
  assert.throws(() => compare([Number.MAX_SAFE_INTEGER, 0]), /精确计算范围/)
  assert.throws(() => compare([1, Math.floor(Number.MAX_SAFE_INTEGER / 1000) + 1]), /精确计算范围/)
})

test('缺少有效决定或理由时不返回复盘结果', () => {
  assert.throws(() => review('', '交付时间未知'), /选择/)
  assert.throws(() => review('constructor', '测试'), /选择/)
  assert.throws(() => review(['hold'], '交付时间未知'), /选择/)
  assert.throws(() => review('hold', '交付时间未知', ['original']), /未知结局/)
  assert.throws(() => review('hold', '  \n'), /想法/)
})

test('同一组收盘价独立比较两条路径，保留当时的判断', () => {
  const hold = review('hold', '  仍看好交付  ')
  const reduce = review('reduce', '交付日期未定')
  assert.equal(hold.note, '仍看好交付')
  assert.ok(Object.isFrozen(hold))
  assert.deepEqual(hold.prices, reduce.prices)
  assert.equal(hold.hold, -24000)
  assert.equal(reduce.reduce, -12300)
  assert.equal(hold.opportunityCost, 11700)
  assert.equal(reduce.opportunityCost, 0)
})

test('用股数、份额和净现金独立核对两种结局的期末资产与机会成本', () => {
  const examples = [
    { ending: 'original', stock: 1840, etf: 208, holdCost: 11700, reduceCost: 0 },
    { ending: 'alternate', stock: 2160, etf: 192, holdCost: 0, reduceCost: 12300 }
  ]
  const netCash = 100 * 2000 - 200 + 500 * 200 - 100
  for (const { ending, stock, etf, holdCost, reduceCost } of examples) {
    const fullValue = 200 * stock + 1000 * etf
    const reducedValue = 100 * stock + 500 * etf + netCash
    for (const choice of ['hold', 'reduce']) {
      const result = review(choice, '交付有变数', ending)
      assert.deepEqual(result.prices, [stock, etf])
      assert.equal(result.hold + 600000, fullValue)
      assert.equal(result.reduce + 600000, reducedValue)
      assert.equal(result.difference, fullValue - reducedValue)
      assert.equal(result.opportunityCost, choice === 'hold' ? holdCost : reduceCost)
    }
  }
  assert.throws(() => review('hold', '交付有变数', 'missing'), /未知结局/)
})
