import test from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate } from 'node:timers/promises'
import { afterClose, appear } from '../journal/motion.js'

test('没有过渡时立即清空，已重新打开的弹窗不受旧关闭事件影响', () => {
  const sheet = new EventTarget()
  let cleared = 0
  afterClose(sheet, () => cleared++)
  sheet.open = true
  sheet.dispatchEvent(new Event('close'))
  assert.equal(cleared, 0)
  sheet.open = false
  sheet.dispatchEvent(new Event('close'))
  assert.equal(cleared, 1)
})

test('快速重开再关闭，只在最后一轮离场结束时清空', async () => {
  const sheet = new EventTarget()
  let cleared = 0
  afterClose(sheet, () => cleared++)
  const first = Promise.withResolvers()
  const last = Promise.withResolvers()
  const close = transition => {
    sheet.open = false
    sheet.getAnimations = () => [{ finished: transition.promise }]
    sheet.dispatchEvent(new Event('close'))
  }
  close(first)
  sheet.open = true
  close(last)
  first.reject(new Error('取消前一次过渡'))
  await setImmediate()
  assert.equal(cleared, 0)
  last.resolve()
  await setImmediate()
  assert.equal(cleared, 1)
})

test('连续切页覆盖同一元素的入场，延迟的取消回调不影响下一次', () => {
  const animations = []
  const element = {
    animate() {
      const animation = { cancel() { this.canceled = true } }
      animations.push(animation)
      return animation
    }
  }
  appear(element)
  appear(element)
  assert.equal(animations[0].canceled, true)
  animations[0].oncancel()
  appear(element)
  assert.equal(animations[1].canceled, true)
  animations[2].onfinish()
  appear(element)
  assert.equal(animations[2].canceled, undefined)
  animations[3].onfinish()
})
