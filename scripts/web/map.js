// The same event links drive the small map, enlarged map and keyboard-accessible list.
const palette = ['#83acff','#ffaf72','#c899ff','#5ee9f3','#ff83bb','#ffd974','#58eeb9','#ef97ff','#91cfff']

export function nameColor(name, human=false) {
  if (human) return '#acff51'
  const hash = Array.from(name).reduce((h, c) => (h * 31 + c.codePointAt(0)) >>> 0, 0)
  return palette[hash % palette.length]
}

export function element(tag, cls, text) {
  const node = document.createElement(tag)
  if (cls) node.className = cls
  if (text != null) node.textContent = text
  return node
}

export function avatar(name, human = false) {
  const letters = Array.from(name.trim().split(/\s+/).slice(0, 2).map(s => Array.from(s)[0]).join(''))
  const node = element('span', 'avatar', letters.join('').toUpperCase())
  node.style.setProperty('--tone', nameColor(name,human))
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
  ctx.lineWidth = isLatest ? 2 : 1.5
  ctx.lineCap = 'round'
  ctx.strokeStyle = isLatest ? (pending ? '#adff53' : '#5ef6f6') : '#4c929f'
  if (isLatest) {
    ctx.shadowColor = pending ? '#98ff4280' : '#40e9ff85'
    ctx.shadowBlur = 7
  }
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
    node.style.setProperty('--tone',nameColor(person.name,person.client === 'human'))
    node.style.left = x + 'px'
    node.style.top = (y + 9) + 'px'
    node.title = person.name
    node.append(avatar(person.name, person.client === 'human'), element('span', 'node-name', person.name))
    node.onclick = () => select(person)
    container.append(node)
  })
  const recent = links.filter(link => positions.has(link.from) && positions.has(link.to)).slice(large ? -12 : -5)
  ctx.save()
  ctx.translate(width/2,height/2-7)
  // The outer scale is a visual guide. Only arrowed lines represent replies.
  const rx = Math.max(xRadius,1)
  const ry = Math.max(yRadius,1)
  for (let i=0;i<84;i++) {
    const angle = i*Math.PI/42
    const x = Math.cos(angle), y = Math.sin(angle)
    const length = i%7 === 0 ? 6 : 2.5
    ctx.strokeStyle = i%7 === 0 ? '#42706b' : '#254047'
    ctx.beginPath()
    ctx.moveTo(x*(rx+6),y*(ry+6))
    ctx.lineTo(x*(rx+6+length),y*(ry+6+length))
    ctx.stroke()
  }
  for (const fraction of [1,.62]) {
    ctx.strokeStyle = fraction === 1 ? '#29535a' : '#19333b'
    ctx.beginPath()
    ctx.ellipse(0,0,rx*fraction,ry*fraction,0,0,2*Math.PI)
    ctx.stroke()
  }
  ctx.restore()
  recent.forEach((link, i) => {
    arrow(ctx, positions.get(link.from), positions.get(link.to), radius, i === recent.length-1, link.pending)
  })
  const last = recent.at(-1)
  if (last) {
    const label = last.pending ? 'Assigned' : 'Last reply'
    caption.replaceChildren(element('span','',label),element('b','',last.from + ' → ' + last.to))
  } else {
    caption.textContent = count < 2 ? 'Waiting for another participant' : 'Replies will connect the speakers'
  }
}
