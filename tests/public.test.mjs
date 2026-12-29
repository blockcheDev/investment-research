import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { arcs, timeline, valid } from '../frontend/public.js'

const day = '2025-02-15'
const notes = [
  { kind: 'strategy', date: '2025-02-11', title: '分散观察', summary: '先核对敞口。' },
  { kind: 'research', date: '2025-02-13', title: '本周跟踪', summary: '检查开工时间。' },
  { kind: 'review', date: '2025-02-13', title: '证据变化', summary: '项目如期开工。' },
  { kind: 'research', date: '2025-02-12', title: '调整假设', summary: '工期有望缩短。' }
]
const portfolio = {
  weights: { stock: 42, etf: 38, cash: 20 },
  positions_on: '2025-02-12', quoted_on: day, conditional: true
}
const summary = { mode: 'both', published_on: day, portfolio, notes }

test('仅显示当前模式下完整授权的字段', () => {
  for (const data of [summary, { mode: 'off' }, { mode: 'ratio', portfolio, published_on: day },
    { mode: 'notes', published_on: day, notes }]) {
    assert.equal(valid(data), true)
  }
  for (const input of [null, [], 0, {}, { mode: 'off', notes }, { mode: 'off', version: 2 },
    { ...summary, mode: 'ratio' }, { ...summary, mode: 'notes' }, { ...summary, mode: 'toString' },
    { ...summary, account_id: 'hidden' }, { ...summary, notes: [] }, { ...summary, published_on: '2025-02-29' },
    { ...summary, notes: Array(25).fill(notes[0]) }, { ...summary, published_on: '2025-01-01' }]) {
    assert.equal(valid(input), false)
  }
})

test('缺少报价、非法日期、比例尾差与附带的个人字段均不显示', () => {
  const cash = { ...portfolio, quoted_on: null, weights: { stock: 0, etf: 0, cash: 100 } }
  assert.equal(valid({ ...summary, portfolio: cash }), true)
  for (const patch of [{ conditional: 1 }, { conditional: false }, { quoted_on: null },
    { positions_on: '2025-02-16' }, { positions_on: '2025-02-15T15:03:01Z' }, { value: 500 },
    { weights: { stock: true, cash: 99, etf: 0 } }, { weights: { stock: 100, etf: 1, cash: -1 } },
    { weights: { stock: 50.1, cash: 49.9, etf: 0 } }, { weights: { stock: 20, cash: 19, etf: 60 } },
    { weights: { ...portfolio.weights, quantity: 1 } }]) {
    assert.equal(valid({ ...summary, portfolio: { ...portfolio, ...patch } }), false)
  }
  for (const patch of [{ date: '2025-02-19' }, { summary: '' }, { title: '文'.repeat(49) },
    { kind: '__proto__' }, { title: '换\n行' }, { words: '私密手记' }, { summary: '无\u202e形文字' }]) {
    assert.equal(valid({ ...summary, notes: [{ ...notes[0], ...patch }] }), false)
  }
})

test('扇区起点随授权占比变化，零值不占弧长', () => {
  assert.deepEqual(arcs(portfolio.weights), [
    { key: 'stock', label: '股票', value: 42, offset: 0 },
    { key: 'etf', label: 'ETF', value: 38, offset: 42 },
    { key: 'cash', label: '现金', value: 20, offset: 80 }
  ])
  assert.deepEqual(arcs({ stock: 0, etf: 0, cash: 100 }).map(p => p.offset), [0, 0, 0])
})

test('按内容筛选、双向排序，保留同日条目的原始顺序', () => {
  const saved = structuredClone(notes)
  assert.deepEqual(timeline(notes, 'research', true), [notes[1], notes[3]])
  assert.deepEqual(timeline(notes, 'all', true), [notes[1], notes[2], notes[3], notes[0]])
  assert.deepEqual(timeline(notes, 'all', false), [notes[0], notes[3], notes[1], notes[2]])
  assert.deepEqual(timeline([], 'strategy', false), [])
  assert.deepEqual(notes, saved)
})

test('站点仅请求同源摘要，不带身份信息，按纯文本展示内容', async () => {
  const read = name => readFile(new URL(`../frontend/${name}`, import.meta.url), 'utf8')
  const [script, html, css] = await Promise.all(['public.js', 'index.html', 'public.css'].map(read))
  assert.equal(script.match(/\bfetch\(/g)?.length, 1)
  assert.match(script, /fetch\('\.\/summary\.json'/)
  assert.match(script, /credentials: 'omit'/)
  assert.match(script, /cache: 'no-store'/)
  assert.match(script, /redirect: 'error'/)
  assert.doesNotMatch(script, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|localStorage|sessionStorage/)
  assert.doesNotMatch(html, /<form|<input|<textarea|<iframe|\b(?:src|href)="https?:/)
  assert.match(html, /form-action 'none'/)
  assert.match(css, /prefers-reduced-motion: reduce/)
})
