// 同一片海岸。按景深分层移动，纹理只构造一次，不开逐帧绘制循环。
export function drawCoast(svg) {
  const add = (parent, tag, attributes = {}) => {
    const node = document.createElementNS(svg.namespaceURI, tag)
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value)
    parent.append(node)
    return node
  }
  const group = (name, parent = svg) => add(parent, 'g', { class: name })
  const path = (parent, fill, d, opacity = 1) => add(parent, 'path', { fill, d, opacity })
  const line = (parent, stroke, d, width = 1, opacity = 1) => add(parent, 'path', {
    fill: 'none', stroke, d, 'stroke-width': width, 'stroke-linecap': 'round', opacity
  })
  const defs = add(svg, 'defs')
  function gradient(id, colors, attrs, type = 'linearGradient') {
    const grad = add(defs, type, { id, ...attrs })
    for (const [offset, color, opacity = 1] of colors) {
      add(grad, 'stop', { offset, 'stop-color': color, 'stop-opacity': opacity })
    }
  }
  const vertical = { x2: 0, y2: 1 }
  gradient('sky', [[0, '#182f73'], [.45, '#355fbb'], [.74, '#7caedd'], [1, '#b6d4ee']])
  gradient('aura', [[0, '#ffd58d'], [.25, '#ffc091', .94], [.54, '#ffb7a2', .62], [1, '#f7b7c1', 0]], {}, 'radialGradient')
  gradient('light', [[0, '#fffad6'], [1, '#ffcf7c']], vertical)
  gradient('channel', [[0, '#85bfff'], [.33, '#467fdb'], [1, '#162e72']], vertical)
  gradient('gleam', [[0, '#ffcf96', .98], [.46, '#ffb684', .8], [1, '#ee979d', 0]], {}, 'radialGradient')
  gradient('far', [[0, '#314a97'], [.68, '#a698bb'], [1, '#736aa3']])
  gradient('ridge', [[0, '#172b60'], [.8, '#3d64b9'], [1, '#4062b0']])
  gradient('cape', [[0, '#234489'], [1, '#0a1e4b']], vertical)
  gradient('canvas', [[0, '#fffbdf'], [1, '#ffcc87']])
  gradient('violet', [[0, '#392d8a'], [.65, '#af79c8'], [1, '#ffc2a5']], vertical)
  gradient('azure', [[0, '#10519a'], [.75, '#74c9ee'], [1, '#ffe9b6']], vertical)
  gradient('apricot', [[0, '#693c83'], [.48, '#fa9e90'], [1, '#ffb967']], vertical)
  add(svg, 'rect', { width: 1200, height: 180, fill: 'url(#sky)' })
  for (const id of ['violet', 'azure', 'apricot']) {
    add(svg, 'rect', { class: `hue ${id}`, width: 1200, height: 107, fill: `url(#${id})` })
  }
  const dawn = group('sunlight')
  add(dawn, 'ellipse', { cx: 923, cy: 99, rx: 329, ry: 144, fill: 'url(#aura)' })
  add(dawn, 'circle', { cx: 923, cy: 76, r: 42, fill: 'url(#light)' })
  const haze = group('high-cloud')
  path(haze, '#fff5e0', 'M538 30h98l18-4h36l6 1h18l19 2h63l-55 2h-83l-10 1zM946 41l45-2 16-4 36-2 17-4h61l-39 4-23 1-13 4-30 1-3 2h-20l-7 1zM709 69l67-5 13-2h24l17 2h46l-30 2h-38l-6 2z', .38)
  line(haze, '#fff3dc', 'M753 36h101m-87-3h29m195 14h28m-53 2h123M818 67h97m-8-7h19m-5 19h84M704 47h59m263-28h51', .9, .68)
  path(svg, 'url(#far)', 'M290 100 394 75 501 69 528 74 595 51 619 54 648 48 699 68 730 75 763 70 782 76 802 72 821 78 834 80 845 86 868 88 882 94 897 96 914 102 954 99 976 90 995 85 1010 78 1021 79 1041 70 1051 70 1087 59 1107 64 1120 62 1153 79 1200 73V111H290Z')
  path(svg, '#ffdebe', 'm736 75 27-5 19 6 20-4 19 6 13 2 11 6-22-3-19-8-7 2-11 3-16-7-9 1-9-1zM991 88l19-10 11 1 20-9 10 .4 35-11-22 10-24 5-20 8-11-.8z', .46)
  const hills = group('foothills')
  path(hills, '#556bb0', 'M272 81 627 57 658 69 671 67 698 77 742 83 756 87 776 86 800 94 841 95 863 101 900 107H272ZM953 107l61-13 35-9 24-1 33-13 34-1 39-12 48 1v48Z')
  path(hills, 'url(#ridge)', 'M246 23 403 52 450 33 483 35 506 30 570 54 598 57 660 82 679 81 722 91 752 92 779 98 810 99 839 107H246Z')
  path(hills, '#3f5ba2', 'M982 107l47-10 17-6 28-4 15-9 12-1 22-4 44-18 82-11v64Z')
  add(svg, 'rect', { x: 0, y: 106, width: 1200, height: 75, fill: 'url(#channel)' })
  add(svg, 'ellipse', { cx: 923, cy: 106, rx: 214, ry: 50, fill: 'url(#gleam)' })
  line(svg, '#ffe9b6', 'M741 106h297', .85, .9)

  // 把同一层的细浪合成一条路径，远处比近处更细。
  let seed = 19
  const random = () => ((seed = seed * 16807 % 2147483647) / 2147483647)
  const round = n => Math.round(n * 10) / 10
  for (const [color, opacity, offset] of [['#bce6ff', .45, 0], ['#193977', .45, 0], ['#ffecb8', .94, 923]]) {
    let strokes = ''
    for (let i = 0; i < (offset ? 85 : 190); i++) {
      const t = random() ** 1.45
      const y = 107 + t * (offset ? 64 : 72)
      const x = offset ? offset + (random() - .5) * (110 - t * 76) : 453 + random() * 750
      const w = (3 + random() * 30) * (.55 + t) * (offset ? .7 : 1)
      strokes += `M${round(x - w / 2)} ${round(y)}l${round(w / 3)} ${-round(.3 + t)} ${round(2 * w / 3)} ${round(.3 + t)}z`
    }
    path(offset ? group('reflection') : svg, color, strokes, opacity)
  }
  const coast = group('headland')
  path(coast, 'url(#cape)', 'M220 50 413 41 526 59 579 82 625 86 661 96 688 99 710 108 736 110 747 114 791 116H220ZM1011 114l19-4 14-2 23-10 19-4 25-5 16-1 28-8 45-23 40 3v54Z')
  const birds = group('gulls')
  path(birds, '#152b5e', 'M710 42q8-1 15 4 3-7 15-9-11 4-14 12-7-6-16-7zm47-15q6-2 11 4 2-5 9-6-5 2-9 9-3-5-11-7zm9 23q5-1 8 3 2-4 8-4-6 2-8 7-4-5-8-6zM805 41q4-2 7 2 1-4 7-4-5 1-7 6z')

  const tower = group('beacon', coast)
  path(tower, '#fff0c9', 'M1099 94l4-32h8l4 30z')
  path(tower, '#4565a1', 'M1107 63h4l4 29-8 1z')
  path(tower, '#ed794c', 'M1102 69h10l.8 7h-12zm0-15 5-5 6 5z')
  path(tower, '#122956', 'M1101 54h12v9h-12zm-2 7h16v2h-16zm-12 33v-9h10v9zm-2-9 7-5 9 5zM1104 79h2v4h-2z')
  path(tower, '#fff4a6', 'M1103 55h8v5h-8z')
  line(tower, '#192f65', 'M1107 50v-4m0 9v6')
  path(coast, '#0f2659', 'M995 118l34-4 14-5 7 1 22-5 16-7 22-2 19-6 27-5 27-11 50-6v61l-57-5-29-4z')
  const near = group('trees')
  path(near, '#0c2048', 'M200 22 487 70 544 89 570 96 598 102 618 108 628 108 681 123 692 127 710 128 738 139 748 140 761 146 797 153 822 162 860 169 896 182H200ZM1008 182l39-11 38-7 12-6 10-1 22-8 27-5 32-13 53-9v60z')
  line(near, '#506db0', 'M628 109l51 15 17 8 10-1 26 9m380 18 27-8 16-2 21-9', 1.2, .8)
  let trees = ''
  for (const [from, to, ground, slope, height] of [[485, 661, 72, .29, 34], [630, 751, 112, .3, 18], [1130, 1220, 89, -.4, 16], [1055, 1220, 173, -.27, 27]]) {
    for (let x = from; x < to; x += 2 + Math.floor(random() * 5)) {
      const base = Math.round(ground + (x - from) * slope + 5)
      const h = Math.round(7 + random() * height)
      const w = round(h * .17)
      trees += `M${x} ${base - h}l${w} ${h * .5}h-${round(w * .6)}l${w} ${h * .5}h-${round(w * 2.8)}l${w} -${h * .5}h-${round(w * .6)}Z`
    }
  }
  path(near, '#0c2048', trees)
  const boat = group('sailboat')
  path(boat, '#142855', 'M799 143q34 2 69-3l-12 9q-21 4-48 0z')
  path(boat, '#f8b57d', 'M796 141q39 3 72-2l-3 3q-35 4-65 2z')
  path(boat, '#fffcec', 'M832 63q-4 23-36 66 20-3 36 5z')
  path(boat, 'url(#canvas)', 'M836 78q5 23 27 57l-27-2z')
  path(boat, '#b7cafa', 'M832 63q-2 24-22 66l-14 0q32-43 36-66z', .6)
  path(boat, '#f5975c', 'm833 62-19 1 19 5Z')
  path(boat, '#eef4fb', 'M817 142l4-6h17l6 5z')
  line(boat, '#24376a', 'M834 60v81m-10-2h3m3 0h3m3 0h2', 1.2)
  line(boat, '#fbf9ed', 'm834 69 33 70m-33-78v75l-39-6m0 0 5 10', .75)
  line(boat, '#d7efff', 'm784 148 27 1m-42 3h57m-18 2h27m8-3 29-2m-14-1 12-2', 1.4, .88)
  path(boat, '#fff2d2', 'M811 154h46l-21 2zm8 5h28l-12 2h-7zm6 6h26l-14 1zm4 5h14l-8 2z', .5)
}
