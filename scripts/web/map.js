// The same event links drive the small map, enlarged map and keyboard-accessible list.
const palette = [
  ['#dfe9ff','#254288'], ['#fce1c9','#954c1f'], ['#e8ddf8','#613791'],
  ['#ccebe3','#165746'], ['#f6dbe5','#923952'], ['#e7efc5','#55661a'],
  ['#d3e9f2','#23556a'], ['#ffedbd','#7e5519'], ['#dce2fa','#474c96']
]

export function element(tag, cls, text) {
  const node = document.createElement(tag)
  if (cls) node.className = cls
  if (text != null) node.textContent = text
  return node
}

export function avatar(name, human = false) {
  const letters = Array.from(name.trim().split(/\s+/).slice(0, 2).map(s => Array.from(s)[0]).join(''))
  const node = element('span', 'avatar', letters.join('').toUpperCase())
  const hash = Array.from(name).reduce((h, c) => (h * 31 + c.codePointAt(0)) >>> 0, 0)
  const [fill, ink] = human ? ['#daedc2', '#305328'] : palette[hash % palette.length]
  node.style.setProperty('--fill', fill)
  node.style.setProperty('--text', ink)
  node.setAttribute('aria-hidden', 'true')
  return node
}

export function edges(room, messages) {
  const result = []
  for (const event of room.events) {
    const parent = messages.get(event.reply_to)
    if (parent && event.from !== parent.from) {
      result.push({ from: event.from, to: parent.from, id: event.id })
    }
  }
  if (room.turn) result.push({ from: room.turn.speaker, to: room.turn.addressing, pending: true })
  return result
}

function arrow(ctx, start, end, radius, isLatest, pending) {
  const angle = Math.atan2(end.y-start.y, end.x-start.x)
  const distance = Math.hypot(end.y-start.y, end.x-start.x)
  if (distance <= radius*2+5) return
  ctx.save()
  ctx.translate(start.x, start.y)
  ctx.rotate(angle)
  ctx.lineWidth = isLatest ? 2 : 1.35
  ctx.lineCap = 'round'
  ctx.strokeStyle = isLatest ? '#20735a' : '#acbfb7'
  // Leave the arrowhead clear of the name under the receiving avatar.
  const labelGap = Math.sin(angle) < -.58 ? Math.min(21, (distance-2*radius)*.36) : 0
  const finish = distance-radius-5-labelGap
  if (pending) ctx.setLineDash([4, 5])
  const lift = Math.min(32, distance*.13)
  ctx.beginPath()
  ctx.moveTo(radius+3, 0)
  ctx.quadraticCurveTo(distance/2, -lift, finish, 0)
  ctx.stroke()
  ctx.translate(finish, 0)
  ctx.rotate(Math.atan2(lift, Math.max(6,finish-distance/2)))
  ctx.setLineDash([])
  ctx.beginPath()
  ctx.moveTo(-6,-4)
  ctx.lineTo(0,0)
  ctx.lineTo(-6,4)
  ctx.stroke()
  ctx.restore()
}

export function drawMap(container, caption, room, links, select) {
  const width = container.clientWidth
  if (!width) return
  const people = room.people
  const count = people.length
  container.classList.toggle('dense', count >= 7)
  const height = container.clientHeight
  const canvas = element('canvas')
  canvas.setAttribute('aria-hidden', 'true')
  const dpr = window.devicePixelRatio || 1
  canvas.width = Math.round(width*dpr)
  canvas.height = Math.round(height*dpr)
  const ctx = canvas.getContext('2d')
  ctx.scale(dpr, dpr)
  container.replaceChildren(canvas)
  const positions = new Map()
  const large = container.id === 'large-map' && width > 460
  const radius = large ? 22 : count >= 7 ? 15 : 18
  const ring = count <= 3 ? .78 : .96
  const xRadius = (width/2 - (large ? 60 : 39)) * ring
  const yRadius = (height/2 - (large ? 49 : 39)) * ring
  people.forEach((person, index) => {
    const angle = 2*Math.PI*index/count - (count === 2 ? Math.PI : Math.PI/2)
    const x = width/2 + (count > 1 ? xRadius*Math.cos(angle) : 0)
    const y = height/2 - 7 + (count > 2 ? yRadius*Math.sin(angle) : 0)
    positions.set(person.name, { x, y })
    const node = element('button', room.turn?.speaker === person.name ? 'active' : '')
    node.style.left = x + 'px'
    node.style.top = (y + 9) + 'px'
    node.title = person.name
    node.append(avatar(person.name, person.client === 'human'), element('span', 'node-name', person.name))
    node.onclick = () => select(person)
    container.append(node)
  })
  const recent = links.filter(link => positions.has(link.from) && positions.has(link.to)).slice(large ? -12 : -5)
  if (count > 2) {
    ctx.setLineDash([2,5])
    ctx.strokeStyle = '#ccd6cd'
    ctx.beginPath()
    ctx.ellipse(width/2, height/2-7, xRadius, yRadius, 0, 0, 2*Math.PI)
    ctx.stroke()
    ctx.setLineDash([])
  }
  recent.forEach((link, i) => {
    arrow(ctx, positions.get(link.from), positions.get(link.to), radius, i === recent.length-1, link.pending)
  })
  const last = recent.at(-1)
  if (last) {
    caption.textContent = (last.pending ? 'Assigned · ' : 'Last reply · ') + last.from + ' → ' + last.to
  } else {
    caption.textContent = count < 2 ? 'Waiting for others to join' : 'Replies will connect the speakers'
  }
}
