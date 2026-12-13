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
  if (room.reply_map) {
    return room.reply_map.slots
      .filter(s => s.speaker && ['assigned','answered','planned'].includes(s.status))
      .map(s => ({from:s.speaker, to:s.addressing, id:s.result, parent:s.parent, slot:s.slot,
                  pending:s.status === 'assigned', planned:s.status === 'planned'}))
  }
  // An older server may still be finishing a round while its assets update.
  const result = []
  const root = room.turn?.root || room.recent?.at(-1)?.root
  for (const event of room.events || []) {
    if (!root || event.root !== root) continue
    const parent = messages.get(event.reply_to)
    if (parent && event.from !== parent.from) {
      result.push({ from: event.from, to: parent.from, id: event.id })
    }
  }
  if (room.turn) result.push({ from: room.turn.speaker, to: room.turn.addressing, pending: true })
  return result
}

function arrow(ctx, start, end, radius, isLatest, pending, planned, center, reverse) {
  const distance = Math.hypot(end.y-start.y, end.x-start.x)
  if (distance < 1) return
  // Bend every chord into the clear interior so a long branch cannot hide
  // behind a third person's avatar. The arrowhead follows the final tangent.
  const midX = (start.x+end.x)/2, midY = (start.y+end.y)/2
  const reach = Math.hypot(center.x-midX,center.y-midY)
  const pull = Math.min(.72, Math.max(34,Math.min(92,distance*.39))/Math.max(1,reach))
  const offset = reverse ? Math.min(31,distance*.2)/distance : 0
  const cx = midX + (center.x-midX)*pull - (end.y-start.y)*offset
  const cy = midY + (center.y-midY)*pull + (end.x-start.x)*offset
  function endpoint(node, gap) {
    const dx=cx-node.x, dy=cy-node.y
    const scale=Math.min(.84,(radius+gap)/Math.max(Math.hypot(dx,dy),1))
    return {x:node.x+dx*scale, y:node.y+dy*scale}
  }
  const from=endpoint(start,4), to=endpoint(end,6)
  ctx.save()
  ctx.lineWidth = isLatest ? 2 : 1.65
  ctx.lineCap = 'round'
  ctx.strokeStyle = planned ? '#91a8c2' : isLatest ? (pending ? '#adff53' : '#5ef6f6') : '#54bdcc'
  if (isLatest) {
    ctx.shadowColor = pending ? '#98ff4280' : '#40e9ff85'
    ctx.shadowBlur = 7
  }
  if (pending) ctx.setLineDash([4, 5])
  else if (planned) ctx.setLineDash([1, 4])
  ctx.beginPath()
  ctx.moveTo(from.x,from.y)
  ctx.quadraticCurveTo(cx,cy,to.x,to.y)
  ctx.stroke()
  ctx.translate(to.x,to.y)
  ctx.rotate(Math.atan2(to.y-cy,to.x-cx))
  ctx.setLineDash([])
  ctx.beginPath()
  ctx.moveTo(-6,-3.5)
  ctx.lineTo(0,0)
  ctx.lineTo(-6,3.5)
  ctx.stroke()
  ctx.restore()
}

export function drawMap(container, caption, room, links, select) {
  const width = container.clientWidth
  if (!width) return
  const route = room.reply_map
  const numbered = new Map((route?.slots || []).filter(s=>s.speaker).map(s=>[s.speaker,s]))
  const roster = new Map(room.people.map(p=>[p.name,p]))
  // Keep returning speakers stationary as the discussion window advances.
  const names = route?.mode==='open' ?
    new Set([route.asker,...roster.keys(),...numbered.keys(),...links.map(l=>l.to)]) :
    new Set([route?.asker, ...numbered.keys(), ...roster.keys()])
  const people = [...names].filter(Boolean).map(name=>roster.get(name) || {name,absent:true})
  const count = people.length
  container.classList.toggle('dense', count >= 7)
  container.classList.toggle('compact',width<310 && count>=9)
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
  const center = {x:width/2, y:height/2}
  const ring = count <= 3 ? .78 : .96
  const xRadius = (width/2 - (large ? 60 : 39)) * ring
  const yRadius = (height/2 - (large ? 50 : count>=7 ? 39 : 44)) * ring
  people.forEach((person, index) => {
    const angle = 2*Math.PI*index/count - (count === 2 ? Math.PI : Math.PI/2)
    const x = width/2 + (count > 1 ? xRadius*Math.cos(angle) : 0)
    const y = height/2 + (count > 2 ? yRadius*Math.sin(angle) : 0)
    positions.set(person.name, { x, y })
    const slot = numbered.get(person.name)
    const node = element('button', slot?.status === 'assigned' || room.turn?.speaker === person.name ? 'active' : '')
    node.type = 'button'
    node.style.setProperty('--tone',nameColor(person.name,person.client === 'human'))
    node.style.left = x + 'px'
    node.style.top = y + 'px'
    node.classList.toggle('upper',y<center.y-1)
    node.title = slot ? 'Slot ' + slot.slot + ' · ' + person.name +
      (['assigned','planned','answered'].includes(slot.status) ? ' → ' + slot.addressing : ' · ' + slot.status) : person.name
    node.setAttribute('aria-label', node.title)
    node.disabled = !!person.absent || !select
    if (slot) {
      node.dataset.slot = slot.slot
      node.dataset.status = slot.status
    }
    node.append(avatar(person.name, person.client === 'human'), element('span', 'node-name', person.name))
    if (select) node.onclick = () => select(person,slot)
    container.append(node)
  })
  const visible = links.filter(link => positions.has(link.from) && positions.has(link.to))
  const recent = visible.filter((link,i)=>!visible.slice(i+1).some(next=>
    next.from===link.from && next.to===link.to && next.planned===link.planned))
  ctx.save()
  ctx.translate(center.x,center.y)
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
  const last = recent.filter(link=>!link.planned).at(-1)
  const radius = (container.querySelector('.avatar')?.offsetWidth||36)/2
  // Future branches stay behind the active assignment and actual answers.
  for (const link of [...recent.filter(e=>e.planned), ...recent.filter(e=>!e.planned)]) {
    const reverse = recent.some(e=>e.to===link.from && e.from===link.to)
    arrow(ctx,positions.get(link.from),positions.get(link.to),radius,link===last,link.pending,link.planned,center,reverse)
  }
  if (!caption) return
  if (last) {
    const label = last.pending ? 'Assigned' : 'Last reply'
    caption.replaceChildren(element('span','',label),element('b','',last.from + ' → ' + last.to))
  } else if (recent.length) {
    const first = recent[0]
    caption.replaceChildren(element('span','','Planned'),element('b','',first.from + ' → ' + first.to))
  } else if (route && route.slots.length) {
    caption.textContent = 'No replies in this round'
  } else {
    caption.textContent = count < 2 ? 'Waiting for another participant' : 'Replies will connect the speakers'
  }
}
