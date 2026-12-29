import test from 'node:test'
import assert from 'node:assert/strict'
import { amounts, money, validAt, describe } from '../journal/scenario.js'

const cents = {
  value: '600000', proceeds: '299700', fee: '300', uncertain: false,
  down: { hold: '-60000', reduce: '-30300', difference: '29700' },
  flat: { hold: '0', reduce: '-300', difference: '-300' },
  up: { hold: '60000', reduce: '29700', difference: '-30300' }
}

test('将后台返回的整数分转为金额，差额符号和大额尾数均保留', () => {
  const result = amounts({ ...cents, value: '99999999999899900000001' })
  assert.equal(money(result.value), '999,999,999,998,999,000,000.01')
  assert.equal(money(result.down.difference, true), '+297.00')
  assert.equal(money(result.up.difference, true), '−303.00')
  assert.equal(money(result.flat.hold, true), '0.00')
  assert.equal(money(result.proceeds), '2,997.00')
  assert.equal(money(-1n), '−0.01')
  assert.equal(money(1n, true), '+0.01')
})

test('不把缺失或非整数金额当作零', () => {
  for (const fee of ['', null, undefined, 0, '0.01', '12e3']) assert.throws(() => amounts({ ...cents, fee }))
})

test('勾选项采用东八区有效期，含首日和末日', () => {
  const start = new Date('2024-01-31T16:00:00Z')
  const end = new Date('2024-02-01T15:59:59Z')
  const asset = { valid_from: '2024-02-01', valid_to: '2024-02-01' }
  assert.equal(validAt(asset, start), true)
  assert.equal(validAt(asset, end), true)
  assert.equal(validAt(asset, new Date(start.getTime() - 1)), false)
  assert.equal(validAt(asset, new Date(end.getTime() + 1000)), false)
})

test('手记草稿包含账户版次、两个时点、允许卖出的假设以及三个情景', () => {
  const rows = [
    { name: '风屿', asset: { valid_from: '2022-01-01' }, quantity: 200, available: null,
      as_of: '2024-01-01T00:00:00Z', price: '20', sell: '100' },
    { name: '潮汐', asset: { valid_from: '2023-01-01' }, quantity: 1000, available: 1000,
      as_of: '2024-01-02T00:00:00Z', price: '2', sell: '500' }
  ]
  const account = { name: '虚构账户', version: 3, currency: 'CNY' }
  const text = describe(rows, '2024-01-03T00:00:00Z', account, '10', amounts({ ...cents, uncertain: true }), '假定持有数量未变。')
  assert.equal(text.match(/UTC[+−]\d\d:\d\d/g).length, 3)
  for (const content of ['虚构账户 · 第 3 次核对', '200 × 20', '可用 未知', '假定持有数量未变', '可用数量不全',
    '减持费用 3.00', '−600.00 / −303.00', '0.00 / −3.00', '+600.00 / +297.00']) assert.ok(text.includes(content))
})
