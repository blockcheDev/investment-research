// 所有图形都在本机绘制。图标旁保留文字，读屏时只读一次。
const paths = {
  plus: 'M12 5v14M5 12h14',
  refresh: 'M20 5v5h-5M4 19v-5h5M20 10a8.2 8.2 0 0 0-15.3-2M4 14a8.2 8.2 0 0 0 15.3 2',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
  clock: 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM12 6.5V12l3.5 2',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  back: 'M20 12H4m6-6-6 6 6 6',
  note: 'M18 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V5a2 2 0 0 0-2-2ZM8 3v18m3.5-12.5H16m-4.5 4H15',
  edit: 'm4 15 11.8-11.8a2 2 0 0 1 2.8 0l2.2 2.2a2 2 0 0 1 0 2.8L9 20l-6 1 1-6ZM14 5l5 5m-5 11h7',
  chart: 'M3 3v17h18M8 15v-4m5 4V5m5 10V9',
  check: 'm4 12 5 5L20 6',
  target: 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 12v.1',
  wallet: 'M20 7H5a2 2 0 1 1 0-4h13v4M3 5v13a2 2 0 0 0 2 2h15V7m1 4h-4a2.5 2.5 0 0 0 0 5h4Z',
  compare: 'M3 7h17l-4-4m5 14H4l4 4M3 12h8m4 0h6',
  layers: 'm2 7 10-5 10 5-10 5Zm0 5 10 5 10-5M2 17l10 5 10-5',
  close: 'm6 6 12 12M6 18 18 6',
  calendar: 'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm3-3v5m8-5v5M3 10h18m-13 5h3',
  shield: 'M12 2 3.5 5v5c0 5.8 3 9.3 8.5 12 5.5-2.7 8.5-6.2 8.5-12V5L12 2Zm-4 10 2.7 2.7L16 9',
  document: 'M6 2h8l6 6v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Zm7 1v6h6m-11 4h8m-8 4h5',
  filter: 'M3 6h18M6 12h12m-9 6h6',
  history: 'M3 4v6h6M3.5 10A9 9 0 1 1 5 17M12 7v5l3.5 2',
  activity: 'M2 13h5l3-9 4 16 3-10 2 3h3',
  checkCircle: 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0Zm-14 0 3 3 6-6',
  download: 'M12 3v12m-5-5 5 5 5-5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
  flash: 'm13 2-10 12h8l-1 8 11-13h-9Z',
  pause: 'M8 5v14m8-14v14',
  send: 'M3 10 21 3l-7 18-3-8-8-3Zm8 3L21 3',
  info: 'M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0ZM12 11v5m0-9v.4'
}

export function icon(name, size = 18) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  const path = document.createElementNS(svg.namespaceURI, 'path')
  path.setAttribute('d', paths[name])
  const attr = { class: 'icon', viewBox: '0 0 24 24', width: size, height: size, fill: 'none',
    stroke: 'currentColor', 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    'stroke-width': '1.8', 'aria-hidden': 'true' }
  for (const [key, value] of Object.entries(attr)) svg.setAttribute(key, value)
  svg.append(path)
  return svg
}

// close() 仍立即结束模态和恢复焦点。支持离场的浏览器等画面消失再清理。
export function afterClose(dialog, clear) {
  let sequence = 0
  dialog.addEventListener('close', () => {
    const current = ++sequence
    if (dialog.open) return
    const transitions = dialog.getAnimations?.() || []
    const finish = () => { if (!dialog.open && current === sequence) clear() }
    if (transitions.length) Promise.allSettled(transitions.map(t => t.finished)).then(finish)
    else finish()
  })
}

const entrances = new Map()
const reduced = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')
reduced?.addEventListener('change', () => {
  if (reduced.matches) for (const animation of entrances.values()) animation.cancel()
})

// 只取消本模块启动的入场，快速翻页不会把图表、焦点或表单复位。
export function appear(element, x = 0, y = 10, duration = 320, delay = 0) {
  entrances.get(element)?.cancel()
  if (!element.animate || reduced?.matches) return
  const animation = element.animate([
    { opacity: .08, transform: `translate(${x}px,${y}px)` },
    { opacity: 1, transform: 'translate(0,0)' }
  ], { duration, delay, easing: 'cubic-bezier(.19,.78,.22,1)', fill: 'backwards' })
  entrances.set(element, animation)
  animation.onfinish = animation.oncancel = () => {
    if (entrances.get(element) === animation) entrances.delete(element)
  }
}
