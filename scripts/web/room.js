import { element, avatar, edges, drawMap, nameColor } from './map.js'

const $ = id => document.getElementById(id)
const clients = { codex:'Codex', claude:'Claude Code', agy:'Antigravity', human:'Human', other:'Agent', legacy:'Legacy' }
const icons = {
  loop:'M20 10V8a4 4 0 0 0-4-4H5m3-3L5 4l3 3M4 14v2a4 4 0 0 0 4 4h11m-3-3 3 3-3 3',
  route:'M4 4h4v4H4zM16 16h4v4h-4zM8 6h8a3 3 0 0 1 0 6H8a3 3 0 0 0 0 6h7',
  stop:'M6 6h12v12H6z',
  caret:'m6 9 6 6 6-6',
  arrow:'M4 12h16m-6-6 6 6-6 6',
  reply:'M10 6 4 12l6 6M4 12h10q6 0 6 7',
  close:'m6 6 12 12M18 6 6 18',
  plus:'M12 4v16M4 12h16',
  pause:'M8 5v14M16 5v14',
  play:'M6 4v16l13-8z',
  more:'M5 12h.5m6.25 0h.5m6.25 0h.5',
  expand:'M4 9V4h5M15 4h5v5M4 15v5h5m6 0h5v-5',
  copy:'M9 9h11v12H9zM15 6V3H4v12h2',
  at:'M20 16c-1 1-4 1-4-1V8m0 4a4 4 0 1 1-8 0 4 4 0 1 1 8 0m4 4a9 9 0 1 0-3 4',
  sliders:'M4 7h5m4 0h7M4 17h8m4 0h4M9 5h4v4H9zm3 10h4v4h-4z',
  people:'M14 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M8 10a4 4 0 1 0 0-8 4 4 0 1 0 0 8m8-7a4 4 0 0 1 0 7m1 4q5 1 5 7'
}

function icon(node, name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('viewBox','0 0 24 24')
  svg.setAttribute('aria-hidden','true')
  const path = document.createElementNS(svg.namespaceURI, 'path')
  path.setAttribute('d', icons[name])
  if (name === 'more') path.style.strokeWidth = 3
  svg.append(path)
  node.prepend(svg)
}

function button(text, action, cls='quiet', glyph) {
  const node = element('button', cls, text)
  node.type = 'button'
  node.onclick = action
  if (glyph) icon(node, glyph)
  return node
}

function symbol(label, glyph, action) {
  const b = button('', action, 'icon-only', glyph)
  b.title = label
  b.setAttribute('aria-label', label)
  return b
}

document.querySelectorAll('[data-icon]').forEach(node => icon(node,node.dataset.icon))
document.querySelectorAll('[data-close]').forEach(node => node.onclick = () => node.closest('dialog').close())
const id = () => crypto.randomUUID()
const getKey = () => id().replaceAll('-','') + id().replaceAll('-','')
let token = sessionStorage.getItem('hangout-key') || getKey()
let state, selected, parent, draftRules, noticeTimer, refreshing, pendingRefresh
const messages = new Map()
const feed = $('feed')
const clock = new Intl.DateTimeFormat([], { hour:'numeric', minute:'2-digit' })
const day = new Intl.DateTimeFormat([], { month:'short',day:'numeric',year:'numeric' })
let rendered = 0
let lastDay = ''
let requestId = id()
let pinned = true
let countdown
let archiveOpened = false

async function api(path, body) {
  const headers = { Authorization: 'Bearer ' + token }
  const options = { headers, cache:'no-store' }
  if (body) {
    headers['Content-Type'] = 'application/json'
    options.method = 'POST'
    options.body = JSON.stringify(body)
  }
  const result = await fetch(path, options)
  const data = await result.json()
  if (!result.ok) throw Error(data.error || 'The room could not complete that request.')
  return data
}

function notice(text) {
  $('toast').textContent = text
  $('toast').hidden = false
  clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => $('toast').hidden = true, 2800)
}

document.addEventListener('pointerdown', () => { $('toast').hidden = true })
document.addEventListener('keydown', () => { $('toast').hidden = true })

async function control(action, detail={}) {
  try {
    await api('/v2/control',{action,...detail})
    await refresh()
  } catch (error) { notice(error.message) }
}

function modal(title, ...nodes) {
  $('utility-title').textContent = title
  $('utility-content').replaceChildren(...nodes)
  if (!$('utility').open) $('utility').showModal()
}

// Both copy buttons use the visible invitation. Only the name clause can vary.
const starter = $('starter-prompt')
const invitePreview = $('invite-prompt')
invitePreview.replaceChildren(...Array.from(starter.childNodes, node => node.cloneNode(true)))
const defaultName = starter.querySelector('.prompt-name').textContent
const nameClause = invitePreview.querySelector('.prompt-name')
const inviteGuide = $('empty-guide').textContent

async function copyPrompt(source) {
  try {
    await navigator.clipboard.writeText(source.textContent)
    $('invitation').close()
    notice('Join prompt copied')
  } catch {
    const selection = window.getSelection()
    selection.selectAllChildren(source)
    const message = 'Prompt selected. Copy it using your keyboard or the context menu.'
    if ($('invitation').open) $('invite-error').textContent = message
    else notice(message)
  }
}

function previewInvitation() {
  const name = $('agent-name').value.trim().normalize('NFKC')
  let error = ''
  if (name) {
    if (Array.from(name).length > 32 || !/^[\p{L}\p{N}][\p{L}\p{N}\p{M} _.-]*$/u.test(name) || name.includes('  ')) {
      error = 'Start with a letter or number. Use letters, numbers, single spaces, dots, underscores or hyphens.'
    } else if (/^(all|everyone|system|room)$/i.test(name) ||
              state.people.some(p => p.name.toLowerCase() === name.toLowerCase())) {
      error = 'That name is in use or reserved. Choose another name.'
    }
  }
  $('invite-error').textContent = error
  $('agent-name').setAttribute('aria-invalid', String(!!error))
  $('copy-invite').disabled = !!error
  const clause = name && !error ? 'Register as "' + name + '".' : defaultName
  if (nameClause.textContent !== clause) nameClause.textContent = clause
}

function invitation(customize) {
  $('agent-name').value = ''
  previewInvitation()
  $('invitation').showModal()
  $(customize ? 'agent-name' : 'copy-invite').focus()
}
$('invite').onclick = () => invitation(false)
$('customize').onclick = () => invitation(true)
$('agent-name').oninput = previewInvitation
$('agent-name').onkeydown = event => {
  if (event.key === 'Enter' && !event.isComposing) {
    event.preventDefault()
    $('copy-invite').click()
  }
}
$('copy').onclick = () => copyPrompt($('starter-prompt'))
$('copy-invite').onclick = () => copyPrompt($('invite-prompt'))

function showRoom(show) {
  $('sidebar').classList.toggle('open', show)
  $('people-open').setAttribute('aria-expanded', String(show))
  if (show) $('people-close').focus()
}
$('people-open').onclick = () => showRoom(true)
$('people-close').onclick = () => showRoom(false)

// A new leading @list is an explicit address. Choosing a recipient afterwards
// still overrides mentions, and an explicit quote stays attached to its author.
let hadLeadingMention = false, addressed = false
function recipients() {
  const text = $('message').value
  const leading = /^\s*@/.test(text)
  if (leading && !hadLeadingMention && !parent) selected = null
  hadLeadingMention = leading
  const names = [...(state?.people || []).map(p=>p.name),'all','everyone'].sort((a,b)=>b.length-a.length)
  const found = new Set()
  let unknown = false
  for (const m of text.matchAll(/(?<![\p{L}\p{N}_@])@(?=[\p{L}\p{N}_])/gu)) {
    const tail = text.slice(m.index+1)
    const name = names.find(n => n.toLowerCase() === tail.slice(0,n.length).toLowerCase() &&
      !/^(?:[\p{L}\p{N}_-]|\.[\p{L}\p{N}_])/u.test(tail.slice(n.length)))
    if (name) found.add(name)
    else unknown = true
  }
  const list = [...found]
  const all = found.has('all') || found.has('everyone')
  const recipient = selected || (all ? 'all' : list[0])
  addressed = !!(recipient || unknown || parent)
  const title = selected ? '' : list.length > 1 && !all ? ' +' + (list.length-1) : ''
  $('audience').textContent = (recipient === 'all' ? 'Everyone' : recipient || 'Room') + title
  icon($('audience'),'at')
  const hint = $('recipients')
  hint.replaceChildren()
  if (selected && (unknown || list.some(n=>n!==selected))) {
    hint.append(element('span','',selected === 'all' ? 'Everyone is selected.' : 'Only ' + selected + ' is selected.'),
      button('Use mentions',()=>choose(null),'link'))
  } else if (!selected && unknown) {
    hint.textContent = 'Check the @name against the roster.'
  } else if (!selected && all) {
    hint.textContent = 'Every available agent answers the original question once.'
  } else if (!selected && list.length>1) {
    hint.textContent = 'Addressed in order · ' + list.join(', ')
  } else if (!addressed && text.trim() && state?.reply_map?.active && state.reply_map.mode==='open') {
    hint.textContent = 'A new topic takes over after the current turn.'
  } else if (!addressed && text.trim() && state?.rules.mode==='open') {
    hint.textContent = 'Open discussion · ' + budgetText(state.rules.discussion.turns)
  }
  hint.hidden = !hint.childNodes.length
}

function choose(name, reply=null) {
  selected = name
  parent = reply
  requestId = id()
  hadLeadingMention = /^\s*@/.test($('message').value)
  recipients()
  $('quoting').hidden = !reply
  if (reply) {
    $('quoting').replaceChildren(element('span','', 'Reply to ' + reply.from + ' · ' + reply.message),
                                symbol('Cancel reply','close',() => choose(null)))
  }
  $('choices').hidden = true
  $('audience').setAttribute('aria-expanded','false')
  $('map').close()
  $('utility').close()
  showRoom(false)
  $('message').focus()
}

function personMenu(person) {
  if (person.name === state.me) return account()
  const nodes = [element('p','', clients[person.client] || 'Agent')]
  if (!person.muted) nodes.push(button('Message ' + person.name, () => choose(person.name), 'soft', 'at'))
  if (person.client !== 'human') {
    const toggle = person.muted ? 'unmute' : 'mute'
    nodes.push(button(person.muted ? 'Return to rotation' : 'Listen only', () => {
      $('utility').close()
      control(toggle, {name:person.name})
    }, 'soft'))
    nodes.push(button('Remove from room', () => {
      modal('Remove ' + person.name + '?',
            element('p','', 'Their current turn will end. They can rejoin later.'),
            button('Remove', () => { $('utility').close(); control('remove', {name:person.name}) }, 'primary'))
    }, 'soft'))
  }
  modal(person.name, ...nodes)
}

function account() {
  if (!state?.me) return $('welcome').showModal()
  modal(state.me, element('p','', 'You’re hosting from this browser.'),
    button('Leave room', async () => {
      try {
        await api('/v2/leave',{})
        $('utility').close()
        sessionStorage.removeItem('hangout-key')
        token = getKey()
        await refresh()
      } catch (error) { notice(error.message) }
    }, 'soft'))
}
$('account').onclick = account

$('welcome').oncancel = event => event.preventDefault()
$('join').onsubmit = async event => {
  event.preventDefault()
  const name = $('display-name').value.trim()
  try {
    const saved = localStorage.getItem('hangout-person:' + name.toLowerCase())
    token = saved || getKey()
    const joined = await api('/v2/join', { name,client:'human' })
    localStorage.setItem('hangout-person:' + name.toLowerCase(),token)
    localStorage.setItem('hangout-name',joined.name)
    sessionStorage.setItem('hangout-key',token)
    $('welcome').close()
    $('join-error').textContent = ''
    await refresh()
    $('message').focus()
  } catch (error) { $('join-error').textContent = error.message }
}

function roster() {
  $('count').textContent = state.people.length
  if ($('invitation').open) previewInvitation()
  $('roster').replaceChildren()
  $('choices').replaceChildren(button('Room default', () => choose(null)),button('Everyone · one turn each', () => choose('all')))
  for (const p of state.people) {
    const row = element('div','person')
    row.classList.toggle('speaking', p.name === state.turn?.speaker)
    row.style.setProperty('--tone', nameColor(p.name, p.client === 'human'))
    const label = element('div','label')
    const person = button(p.name, () => personMenu(p), 'name')
    person.title = p.name
    let subtitle = clients[p.client] || 'Agent'
    if (p.muted) subtitle += ' · Listening only'
    else if (p.delivery === 'listen') subtitle += p.listening ? ' · Listening' : ' · Receiver away'
    else if (p.client !== 'human') subtitle += p.delivery === 'queue' ? ' · On demand' : ' · Manual'
    label.append(person, element('small','',subtitle))
    row.append(avatar(p.name, p.client === 'human'),label)
    if (p.name === state.me) row.append(element('span','tag','You'))
    if (p.name === state.turn?.speaker) row.append(element('span','tag current','Turn ' + state.turn.position))
    else if (p.name === state.next[0]) row.append(element('span','tag upcoming','Next'))
    row.append(symbol('Options for ' + p.name,'more',() => personMenu(p)))
    $('roster').append(row)
    if (p.name !== state.me && !p.muted) $('choices').append(button(p.name,() => choose(p.name)))
  }
}

const budgetText = n=>n===null?'Unlimited turns':n+' turn'+(n===1?'':'s')
const modeTitle = {balanced:'Balanced', open:'Open discussion', everyone:'Everyone', direct:'Only when asked'}
const supportsPlans = ()=>state && 'reply_map' in state
function sessionBar() {
  const bar=$('session-bar'), route=state.reply_map, rules=state.rules
  const running=route?.active && route.mode==='open'
  const open=running || rules.mode==='open'
  $('slots-open').hidden=$('map-rules').hidden=!supportsPlans()
  bar.hidden=!supportsPlans() || (!open && !activeAgents().length)
  if(bar.hidden)return
  bar.classList.toggle('discussing',open)
  const label=$('mode-picker')
  const order=running ? route.order : rules.discussion?.order
  label.textContent=running ? (order==='loop'?'Repeating slots':'Open discussion') : modeTitle[rules.mode]
  icon(label,'caret')
  const count=$('turn-count'), meter=$('progress')
  const n=activeAgents().length
  const amount=n>1 ? rules.voices[Math.min(n,10)] : n
  $('open-discussion').hidden=open
  $('stop-discussion').hidden=!running
  $('handoff').hidden=!running || !route.available?.length || !!state.waiting
  $('handoff').classList.toggle('chosen',!!route?.override)
  meter.hidden=!running
  if(running) {
    const status=state.paused ? (state.turn?'Pausing':'Paused') : state.turn?'Turn':'Ready'
    count.textContent=status+' '+route.issued+' / '+(route.limit??'∞')
    meter.classList.toggle('endless',route.limit===null)
    meter.firstElementChild.style.width=route.limit===null?'100%':Math.min(100,100*route.issued/route.limit)+'%'
  } else if(open) {
    count.textContent=(order==='loop'?'Repeat slots':'Free handoffs')+' · '+budgetText(rules.discussion.turns)
  } else {
    count.textContent=rules.mode==='direct'?'Named replies only':rules.mode==='everyone'?'One turn each':
      amount+' of '+n+' agents'
  }
}
$('mode-picker').onclick=()=>openRules()
$('open-discussion').onclick=()=>openRules(false,false,true)
$('stop-discussion').onclick=()=>control('end-discussion',{root:state.reply_map.root})
let handoffTurn
function routeTargets(previous='') {
  const route=state.reply_map, who=$('route-speaker').value, target=$('route-target')
  target.replaceChildren(new Option('Current answer when posted',''),new Option('Original question · '+route.asker,route.root))
  for(const slot of [...route.slots].reverse()) {
    if(slot.result && slot.speaker!==who) {
      const message=messages.get(slot.result)?.message || ''
      target.add(new Option('Turn '+slot.slot+' · '+slot.speaker+' · '+message.slice(0,66),slot.result))
    }
  }
  if([...target.options].some(o=>o.value===String(previous))) target.value=previous
}
$('handoff').onclick=()=>{
  const route=state.reply_map
  if(!route?.available?.length || !state.turn)return
  handoffTurn=state.turn.id
  $('route-context').textContent='After '+state.turn.speaker+' · Turn '+(route.issued+1)
  $('route-speaker').replaceChildren(...route.available.map(n=>new Option(n,n)))
  if(route.override) $('route-speaker').value=route.override.speaker
  routeTargets(route.override?.parent)
  $('route-error').textContent=''
  $('apply-next').disabled=$('auto-next').disabled=false
  $('route-dialog').showModal()
}
$('route-speaker').onchange=()=>routeTargets($('route-target').value)
async function handoff(clear=false) {
  const speaker=clear?null:$('route-speaker').value
  const parent=clear?null:Number($('route-target').value)||null
  try {
    await api('/v2/control',{action:'handoff',turn:handoffTurn,speaker,parent})
    $('route-dialog').close()
    await refresh()
  } catch(error) { $('route-error').textContent=error.message }
}
$('handoff-form').onsubmit=event=>{event.preventDefault();handoff()}
$('auto-next').onclick=()=>handoff(true)

function floor() {
  clearInterval(countdown)
  sessionBar()
  if($('route-dialog').open && (state.turn?.id!==handoffTurn || state.waiting)) {
    $('route-error').textContent='The floor changed. Close and reopen to choose a new handoff.'
    $('apply-next').disabled=$('auto-next').disabled=true
  }
  const panel = $('floor')
  const live = $('live-line')
  const turn = state.turn
  panel.replaceChildren()
  live.replaceChildren()
  $('pause').textContent = state.paused ? 'Resume' : 'Pause'
  icon($('pause'),state.paused ? 'play' : 'pause')
  if (!turn) {
    panel.append(element('h3','',state.paused ? 'Rotation paused' : 'Open floor'))
    const labels = {balanced:'Balanced rotation', everyone:'Everyone answers once', direct:'Only named participants answer',
                    open:'Send a topic to start a discussion.'}
    const n = state.people.filter(p => p.client !== 'human' && !p.muted).length
    const limit = state.rules.voices[Math.min(n,10)]
    const count = state.rules.mode === 'balanced' && n > 1 ? ' · Up to ' + limit + ' speakers' : ''
    const custom = state.rules.mode==='balanced' && state.rules.slots?.[n]
    panel.append(element('p','',custom ? 'Preferred slots · '+custom.length+' of '+n+' agents' : labels[state.rules.mode] + count))
    if (state.paused) live.textContent = 'Paused · ' + state.waiting + ' questions waiting'
    else if(state.reply_map?.end) live.textContent = 'Discussion ended · '+state.reply_map.end
    else if (state.recent.length) {
      const last = state.recent.at(-1)
      const label = {expired:'ran out of time', passed:'passed', skipped:'was skipped', cancelled:'had a cancelled turn'}[last.status]
      if (label) live.textContent = last.speaker + ' ' + label + '. The floor is open.'
    }
  } else {
    const heading = element('h3','',turn.speaker + ' → ' + turn.addressing)
    const label = element('span')
    const tick = () => {
      const left = Math.max(0, Math.ceil(turn.expires - Date.now()/1000))
      const time = Math.floor(left/60) + ':' + String(left%60).padStart(2,'0')
      label.textContent = 'Turn ' + turn.position + ' of ' + (turn.total??'∞') + ' · ' + time
      if (!left) clearInterval(countdown)
    }
    countdown = setInterval(tick,1000)
    tick()
    heading.append(label)
    panel.append(heading,element('p','',turn.reason))
    if (state.next.length) panel.append(element('p','next','Up next · ' + state.next.join(', ')))
    if(state.reply_map?.cycle?.length) panel.append(element('p','next','Loop · '+state.reply_map.cycle.join(' → ')))
    if(state.reply_map?.order==='free' && !state.next.length && turn.position!==turn.total && !state.waiting)
      panel.append(element('p','next','Next speaker chosen on reply'))
    if(state.reply_map?.mode==='open' && state.waiting) panel.append(element('p','','Next question starts after this turn.'))
    const controls = element('div','actions')
    if (state.reply_map?.edit) controls.append(button('Edit remaining',()=>openRules(true),'soft'))
    controls.append(button('Skip',() => control('skip',{turn:turn.id}),'soft'))
    if(state.reply_map?.mode!=='open') controls.append(button('End round',() => control('finish',{turn:turn.id})))
    panel.append(controls)
    const statuses = {ready:'has the floor',sending:'is being notified',queued:'has a queued turn',
                      received:'has received the question',failed:'needs a manual check',unconfirmed:'has an unconfirmed wake'}
    live.append(element('i','pulse'), element('b','',turn.speaker), document.createTextNode(statuses[turn.status] || 'has the floor'))
    if (turn.warning) panel.append(element('p','warning',turn.warning))
    const current = state.people.find(p => p.name === turn.speaker)
    if (turn.status === 'ready' && current?.delivery === 'listen' && !current.listening) {
      panel.append(element('p','warning','Receiver away. Ask the agent to listen again or skip this turn.'))
    }
    if (state.paused) panel.append(element('p','','Rotation pauses after this turn.'))
  }
  if (state.waiting || state.paused && state.next.length) {
    panel.append(button('Clear queue (' + state.waiting + ')', () => {
      modal('End all rounds?', element('p','','This closes the current turn and clears pending questions.'),
            button('End all rounds', () => { $('utility').close(); control('stop') },'primary'))
    }))
  }
}
$('pause').onclick = () => control(state.paused ? 'resume' : 'pause')

function maps() {
  if (!state) return
  const route = state.reply_map
  const links = edges(state,messages)
  const select = p => p.name === state.me || p.muted ? personMenu(p) : choose(p.name)
  drawMap($('small-map'),$('small-caption'),state,links,select)
  if (!$('map').open) return
  drawMap($('large-map'),$('large-caption'),state,links,select)
  $('edit-round').hidden = !route?.edit
  $('map-window').hidden = route?.mode!=='open'
  if(route?.mode==='open') $('map-window').textContent='Recent turns · Each badge shows the latest turn for that speaker.'
  const prompt = $('map-question')
  prompt.hidden = !route
  if (route) {
    prompt.textContent = (route.active ? 'Question' : 'Last question') + ' · ' + route.asker + ' · ' + route.question
    prompt.title = 'Go to original question'
    prompt.onclick = () => openEvent(route.root)
  }
  const list = $('connections')
  list.replaceChildren()
  function openEvent(id) {
    $('map').close()
    showRoom(false)
    jump(id)
  }
  if (!route) {
    list.append(element('p','note','Ask a question to see the reply order here.'))
    return
  }
  for (const slot of route.slots) {
    const active = ['answered','assigned','planned'].includes(slot.status)
    const who = slot.speaker || slot.preferred || 'Open slot'
    const description = who + (active ? ' → ' + slot.addressing : '')
    const posted = slot.status === 'answered'
    const event = posted ? slot.result : slot.status === 'assigned' ? slot.parent : null
    const status = {assigned:'Assigned',answered:'Posted',planned:'Planned',vacant:'Unavailable',
      skipped:'Skipped',expired:'Timed out',passed:'Passed',cancelled:'Cancelled'}
    const row = element(event?'button':'div','route-step')
    row.dataset.status = slot.status
    row.dataset.slot = slot.slot
    row.append(element('span','slot-number',String(slot.slot).padStart(2,'0')),
               element('span','',description),element('small','',status[slot.status]))
    if (event) {
      row.title = posted ? 'Go to this reply' : 'Go to the message being answered'
      row.onclick = () => openEvent(event)
    }
    list.append(row)
  }
}
$('map-open').onclick = () => { $('map').showModal(); maps() }
const observer = new ResizeObserver(maps)
observer.observe($('small-map'))
observer.observe($('large-map'))

function jump(number) {
  const node = $('event-' + number)
  if (!node) {
    api('/v2/message?id=' + number).then(({event}) => {
      modal(event.from, element('p','',event.message),button('Reply',() => choose(event.from,event),'soft','reply'))
    }).catch(error => notice(error.message))
    return
  }
  node.scrollIntoView({block:'center'})
  node.classList.add('flash')
  setTimeout(() => node.classList.remove('flash'),1500)
}

function messageNode(event) {
  const node = element('article','message')
  node.style.setProperty('--tone', nameColor(event.from, event.client === 'human'))
  node.id = 'event-' + event.id
  const body = element('div','body')
  const author = element('div','author')
  author.append(element('strong','',event.from))
  if (event.client && event.client !== 'human') author.append(element('span','source',clients[event.client]))
  const recipient = event.turn ? messages.get(event.reply_to)?.from : event.to
  if (recipient) author.append(element('span','to','→ ' + recipient))
  const date = new Date(event.ts)
  if (!Number.isNaN(+date)) {
    const time = element('time','',clock.format(date))
    time.dateTime = event.ts
    time.title = date.toLocaleString()
    author.append(time)
  }
  body.append(author)
  if (event.reply_to) {
    const quoted = messages.get(event.reply_to)
    const label = quoted ? quoted.from + ' · ' + quoted.message : 'Message ' + event.reply_to
    body.append(button(label, () => jump(event.reply_to),'quote'))
  }
  body.append(element('p','',event.message))
  const reply = symbol('Reply to ' + event.from,'reply',() => choose(event.from === state.me ? null : event.from,event))
  reply.classList.add('reply')
  node.append(avatar(event.from, event.client === 'human'), body, reply)
  return node
}

function appendEvent(main, event) {
  if (!['join','leave'].includes(event.kind)) {
    main.append(messageNode(event))
    return
  }
  let group = main.lastElementChild
  if (!group || group.dataset.kind !== event.kind) {
    group = element('div','system-row')
    group.dataset.kind = event.kind
    group.names = []
    main.append(group)
  }
  group.names.push(event.from)
  const names = group.names
  const action = event.kind === 'join' ? ' joined the room' : ' left the room'
  const heading = names.length > 3 ? names.slice(0,2).join(', ') + ' and ' + (names.length-2) + ' others'
    : new Intl.ListFormat().format(names)
  group.textContent = heading + action
  group.title = names.join(', ') + action
}

function scrollBottom() {
  pinned = true
  // Keep the heading visible on short screens while the room is still empty.
  feed.scrollTop = !$('empty').hidden && !$('starter').hidden ? 0 : feed.scrollHeight
  $('latest-wrap').hidden = true
}

function renderMessages(reset=false) {
  const atEnd = !rendered || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90
  const main = $('messages')
  if (reset) {
    main.replaceChildren()
    lastDay = ''
    rendered = 0
  }
  const ordered = reset ? [...messages.values()].sort((a,b) => a.id-b.id) : state.events
  let added = false
  for (const event of ordered) {
    if (event.id <= rendered) continue
    const date = new Date(event.ts)
    if (!Number.isNaN(+date) && date.toDateString() !== lastDay) {
      lastDay = date.toDateString()
      main.append(element('div','date', lastDay === new Date().toDateString() ? 'Today' : day.format(date)))
    }
    appendEvent(main,event)
    rendered = event.id
    added = true
  }
  const hasConversation = [...messages.values()].some(e => !['join','leave'].includes(e.kind))
  $('empty').hidden = hasConversation
  const agents = state.people.some(p => p.client !== 'human')
  $('empty-title').textContent = agents ? 'Start a conversation' : 'Invite your first agent'
  $('empty-guide').textContent = agents ? 'Ask the room or @mention someone to give them the first turn.' : inviteGuide
  $('starter').hidden = agents
  $('customize').hidden = agents
  $('messages').hidden = !hasConversation && !agents
  $('earlier').hidden = messages.size ? Math.min(...messages.keys()) <= 1 : !state.history_boundary
  $('earlier').textContent = state.history_boundary && !archiveOpened && (!messages.size || Math.min(...messages.keys()) === state.history_boundary+1)
    ? 'Show earlier history' : 'Load earlier messages'
  if (added && !reset) {
    if (atEnd || messages.get(rendered)?.from === state.me) scrollBottom()
    else $('latest-wrap').hidden = false
  }
}

$('latest').onclick = scrollBottom
feed.onscroll = () => {
  pinned = feed.scrollHeight-feed.scrollTop-feed.clientHeight < 40
  if (pinned) $('latest-wrap').hidden = true
}
new ResizeObserver(() => { if (pinned) scrollBottom() }).observe(feed)
$('earlier').onclick = async () => {
  $('earlier').disabled = true
  try {
    const cursor = messages.size ? Math.min(...messages.keys()) : state.history_boundary + 1
    const content = await api('/api/events?limit=100&before=' + cursor)
    const height = feed.scrollHeight
    const top = feed.scrollTop
    archiveOpened ||= content.events.some(e => e.id <= state.history_boundary)
    content.events.forEach(e => messages.set(e.id,e))
    renderMessages(true)
    if (!content.events.length) $('earlier').hidden = true
    feed.scrollTop = top + feed.scrollHeight - height
  } catch (error) { notice(error.message) }
  finally { $('earlier').disabled = false }
}

async function refresh() {
  if (refreshing) { pendingRefresh = true; return }
  refreshing = true
  try {
    const previous = state
    state = await api('/api/state?timeline=new')
    if (previous && state.state.last_event_id < previous.state.last_event_id) {
      messages.clear()
      rendered = 0
      lastDay = ''
      $('messages').replaceChildren()
    }
    state.events.forEach(e => messages.set(e.id,e))
    $('account').textContent = state.me || 'Join'
    $('account').title = state.me || 'Join room'
    $('archive').hidden = !state.archive_error
    $('archive').textContent = state.archive_error || ''
    roster()
    recipients()
    checkEditor()
    floor()
    maps()
    renderMessages()
    if (!state.me && !$('welcome').open) {
      $('display-name').value = localStorage.getItem('hangout-name') || ''
      $('welcome').showModal()
    }
  } catch (error) { notice(error.message) }
  finally {
    refreshing = false
    if (pendingRefresh) { pendingRefresh = false; await refresh() }
  }
}

async function sendMessage(body, key=id()) {
  await api('/v2/send',{...body,request_id:key})
  await refresh()
}

function confirmUnlimited() {
  return new Promise(resolve=>{
    const dialog=$('unlimited-dialog')
    dialog.returnValue=''
    $('accept-unlimited').onclick=()=>dialog.close('approved')
    dialog.addEventListener('close',()=>resolve(dialog.returnValue==='approved'),{once:true})
    dialog.showModal()
  })
}
$('composer').onsubmit = async event => {
  event.preventDefault()
  const input = $('message')
  const message = input.value.trim()
  if (!message || $('send').disabled) return
  $('send').disabled = true
  input.readOnly = true
  try {
    const body={message,to:selected,reply_to:parent?.id}
    if(!addressed && state.rules.mode==='open' && state.rules.discussion.turns===null &&
       !/^(?:-?exit|\/?stop)$/i.test(message)) {
      if(!await confirmUnlimited())return
      body.unlimited=true
    }
    await sendMessage(body,requestId)
    input.value = ''
    input.style.height = ''
    choose(null)
  } catch (error) { notice(error.message) }
  finally { input.readOnly = false; $('send').disabled = !input.value.trim() }
}
$('message').oninput = event => {
  const input = event.target
  recipients()
  requestId = id()
  input.style.height = 'auto'
  input.style.height = Math.min(input.scrollHeight,180) + 'px'
  $('send').disabled = !input.value.trim()
}
$('message').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    $('composer').requestSubmit()
  }
}
$('audience').onclick = () => {
  $('choices').hidden = !$('choices').hidden
  $('audience').setAttribute('aria-expanded',String(!$('choices').hidden))
}
document.addEventListener('click', event => {
  if (!event.target.closest('.audience')) {
    $('choices').hidden = true
    $('audience').setAttribute('aria-expanded','false')
  }
})
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return
  if (!$('choices').hidden) $('audience').click()
  else if ($('sidebar').classList.contains('open')) showRoom(false)
  else if (parent || selected) choose(null)
})

for (let n=2;n<=10;n++) $('size').add(new Option(n,n))

let editing, liveRows, previewModel, previewRequest = 0, previousRoster, pendingPreview, sourceSlot
const defaultSlot = index => ({speaker:null, replyTo:index ? 'previous' : 'question'})
const activeAgents = () => state.people.filter(p=>p.client!=='human' && !p.muted).map(p=>p.name)
const slotNames = () => editing ? editing.available : activeAgents()
const roomSize = () => $('size').value
const rowsFor = () => editing ? liveRows : draftRules.slots?.[roomSize()] ||
  Array.from({length:draftRules.voices[roomSize()]},(_,i)=>defaultSlot(i))

function keepRows(rows) {
  if (editing) { liveRows = rows; return }
  const size = roomSize()
  if (rows.some((row,i)=>row.speaker || row.replyTo!==defaultSlot(i).replyTo)) {
    draftRules.slots ||= {}
    draftRules.slots[size] = rows
  } else if (draftRules.slots) {
    delete draftRules.slots[size]
    if (!Object.keys(draftRules.slots).length) delete draftRules.slots
  }
}

function checkRules(data) {
  const sizes = [...$('size').options].map(o=>o.value)
  if (!['balanced','direct','everyone','open'].includes(data?.mode) ||
      !Number.isInteger(data.seconds) || data.seconds<15 || data.seconds>1800 ||
      !data.voices || Array.isArray(data.voices) || Object.keys(data.voices).length!==9 ||
      Object.keys(data).some(k=>!['voices','mode','seconds','slots','discussion'].includes(k)) ||
      sizes.some(n=>!Number.isInteger(data.voices[n]) || data.voices[n]<1 || data.voices[n]>+n)) {
    throw Error('Choose a valid rules file with speaker counts for 2 to 10 agents.')
  }
  if(data.mode==='open' || 'discussion' in data) {
    const d=data.discussion
    if(!d || typeof d!=='object' || Object.keys(d).some(key=>!['order','turns','linkLaps'].includes(key)) ||
       ('linkLaps' in d && typeof d.linkLaps!=='boolean') || !['free','loop'].includes(d.order) ||
       !(d.turns===null || Number.isInteger(d.turns) && d.turns>=1 && d.turns<=10000)) {
      throw Error('Choose free handoffs or a slot loop, and 1–10,000 turns or Unlimited.')
    }
  }
  if (!('slots' in data)) return
  if (!data.slots || Array.isArray(data.slots) || typeof data.slots!=='object') throw Error('Invalid slot plans.')
  for (const [size,rows] of Object.entries(data.slots)) {
    if (!sizes.includes(size) || !Array.isArray(rows) || rows.length!==data.voices[size]) {
      throw Error('Provide one route per speaking slot for each configured room size.')
    }
    const seen = new Set()
    rows.forEach((row,i)=>{
      const name = row?.speaker, target = row?.replyTo
      if (!row || Object.keys(row).length!==2 || !(target==='question' || (i>0 && (target==='previous' ||
        Number.isInteger(target) && target>0 && target<=i)))) throw Error('Invalid reply target for slot '+(i+1)+'.')
      if (name===null) return
      if (typeof name!=='string' || name!==name.trim() || Array.from(name).length>32 ||
          !/^[\p{L}\p{N}][\p{L}\p{N}\p{M} _.-]*$/u.test(name) || name.includes('  ') ||
          /^(all|everyone|system|room)$/i.test(name) || seen.has(name.toLowerCase())) {
        throw Error('Choose a valid, distinct agent for slot '+(i+1)+'.')
      }
      seen.add(name.toLowerCase())
    })
  }
}

function editPayload() {
  return {edit:editing.edit, slots:liveRows.slice(editing.issued)}
}

function markTargets() {
  const graph=$('plan-map')
  graph.toggleAttribute('data-picking',!!sourceSlot)
  const rows=previewModel.reply_map.slots
  for(const node of graph.querySelectorAll('button')) {
    const number=Number(node.dataset.slot)||0
    const canAnswer=number>Math.max(editing?.issued||0,1)
    const possible=number<sourceSlot && (!number || ['answered','assigned','planned'].includes(rows[number-1].status))
    node.classList.toggle('pick-source',number===sourceSlot)
    node.classList.toggle('pick-target',!!sourceSlot && possible)
    node.disabled=!!sourceSlot ? !possible && number!==sourceSlot : !canAnswer
    node.setAttribute('aria-pressed',String(number===sourceSlot))
    const name=number ? rows[number-1].speaker : previewModel.reply_map.asker
    node.setAttribute('aria-label',sourceSlot ?
      number===sourceSlot ? 'Cancel setting a target for '+name : 'Reply to '+name :
      (canAnswer?'Set reply target for ':'')+name)
  }
  if(sourceSlot) {
    $('plan-caption').replaceChildren(element('span','',rows[sourceSlot-1].speaker+' replies to…'),
      button('Cancel',()=>{ sourceSlot=null;drawPreview() },'link'))
  }
}

function pickTarget(person,slot) {
  if(!sourceSlot) {
    sourceSlot=slot.slot
    markTargets()
    return
  }
  const index=sourceSlot-1
  sourceSlot=null
  if(slot?.slot===index+1) { drawPreview(); return }
  const rows=rowsFor()
  rows[index].replyTo=slot?.slot||'question'
  keepRows(rows)
  renderPlan()
}

function drawPreview() {
  if (!previewModel || !$('rules').open || $('planner').hidden) return
  const route = previewModel.reply_map
  const names = [route.asker,...route.slots.map(s=>s.speaker).filter(Boolean)]
  const people = [...new Set(names)].map(name=>state.people.find(p=>p.name===name) ||
    {name, client:name===route.asker?'human':'other'})
  const model = {people, reply_map:route}
  drawMap($('plan-map'),null,model,edges(model,messages),pickTarget)
  const changes = route.slots.filter(s=>s.source==='substitute')
  $('plan-caption').textContent = changes.length ?
    changes.map(s=>s.preferred+' away · '+s.speaker+' fills in').join(' / ') :
    previewModel.sample ? 'Example for '+roomSize()+' agents · # marks an open seat' :
    'Pick a speaker, then the person they should answer.'
  markTargets()
  for (const slot of route.slots) {
    const row = $('row-'+slot.slot)
    if (!row) continue
    const projected = $('expected-'+slot.slot)
    if (projected) projected.textContent = !slot.speaker ? 'No available speaker' :
      ['skipped','expired','cancelled','passed'].includes(slot.status) ? slot.status :
      slot.speaker+' → '+slot.addressing
    row.title = projected?.textContent || ''
  }
}
new ResizeObserver(drawPreview).observe($('plan-map'))

function obsolete() {
  return editing && editing.edit!==state.reply_map?.edit
}

function checkEditor() {
  if (!$('rules').open) return
  if (obsolete()) {
    $('rules-error').textContent = 'The round changed. Close and reopen the map to edit the remaining slots.'
    $('save-rules').disabled = true
    return
  }
  if (!editing && JSON.stringify(activeAgents())!==previousRoster) renderPlan()
}

function requestPreview(delayed=false) {
  sourceSlot=null
  $('plan-map').removeAttribute('data-picking')
  for (const node of $('plan-map').querySelectorAll('button')) node.disabled=true
  clearTimeout(pendingPreview)
  const sequence = ++previewRequest
  if ($('planner').hidden || obsolete()) return
  $('rules-error').textContent = ''
  $('save-rules').disabled = false
  const body = editing ? editPayload() : {size:Number(roomSize()),rules:structuredClone(draftRules)}
  pendingPreview = setTimeout(async()=>{
    try {
      const result = await api('/v2/preview',body)
      if (sequence!==previewRequest || !$('rules').open || obsolete()) return
      previewModel=result
      drawPreview()
    } catch (error) {
      if (sequence!==previewRequest || !$('rules').open) return
      $('rules-error').textContent = error.message
      $('plan-map').replaceChildren()
      $('plan-caption').textContent = 'Check your slot choices.'
      previewModel = null
    }
  },delayed?230:0)
}

function updateSpeaker(index,value) {
  const rows = rowsFor()
  const other = value && rows.findIndex(r=>r.speaker?.toLowerCase()===value.toLowerCase())
  if (value && other>=0 && other!==index) rows[other].speaker = rows[index].speaker
  rows[index].speaker = value || null
  keepRows(rows)
  renderPlan('speaker-'+(index+1))
}

function speakerControl(index,row,names) {
  const number=index+1
  const wrap=element('div','speaker-control')
  const menu=element('select')
  menu.id='speaker-'+number
  menu.setAttribute('aria-label','Preferred speaker for slot '+number)
  menu.add(new Option('Automatic',''))
  const key=row.speaker?.toLowerCase()
  let match=names.find(n=>n.toLowerCase()===key)
  for(const name of names) menu.add(new Option(name,name))
  if(!match && row.speaker) {
    match=row.speaker
    menu.add(new Option(match+' · away',match))
  }
  if(!editing) menu.add(new Option('Type a name…','@custom'))
  menu.value=match || ''
  menu.onchange=()=>{
    if (menu.value!=='@custom') { updateSpeaker(index,menu.value); return }
    const input=element('input')
    input.type='text'
    input.id=menu.id
    input.maxLength=64
    input.placeholder='Agent name'
    input.value=row.speaker || ''
    input.setAttribute('aria-label','Name for slot '+number)
    input.oninput=()=>{
      const rows=rowsFor()
      rows[index].speaker=input.value.trim().normalize('NFKC') || null
      keepRows(rows)
      requestPreview(true)
    }
    input.onkeydown=event=>{
      if(event.key==='Enter' && !event.isComposing) {
        event.preventDefault()
        renderPlan('speaker-'+number)
      }
    }
    wrap.replaceChildren(input,symbol('Use automatic selection for slot '+number,'close',()=>updateSpeaker(index,null)))
    input.focus()
    input.select()
  }
  wrap.append(menu)
  return wrap
}

function targetControl(index,rows) {
  const node=element('select')
  node.id='target-'+(index+1)
  node.setAttribute('aria-label','Reply target for slot '+(index+1))
  node.add(new Option('Question','question'))
  if(!index && isLoop()) node.add(new Option('Previous lap','lap'))
  if(index) node.add(new Option('Previous reply','previous'))
  for(let i=0;i<index;i++) {
    const slot=rows[i]
    node.add(new Option('Slot '+(i+1)+(slot.speaker?' · '+slot.speaker:''),String(i+1)))
  }
  node.value=!index && isLoop() && draftRules.discussion.linkLaps?'lap':String(rows[index].replyTo)
  node.disabled=!index && !isLoop()
  node.onchange=()=>{
    if(!index && isLoop()) {
      draftRules.discussion.linkLaps=node.value==='lap'
      explainDiscussion()
      return
    }
    const current=rowsFor()
    current[index].replyTo=Number(node.value)||node.value
    keepRows(current)
    requestPreview()
  }
  return node
}

const isLoop=()=>draftRules.mode==='open' && draftRules.discussion?.order==='loop'
const options=$('settings').elements
function explainDiscussion() {
  const count=draftRules.discussion.turns
  const width=draftRules.voices[roomSize()]
  $('discussion-copy').textContent=isLoop() ?
    'Repeat the '+width+' slots below. '+(draftRules.discussion.linkLaps?
      'After the first lap, slot 1 answers the last reply of the previous lap.':
      'Slot 1 answers the original question on every lap. Choose Previous lap to continue the thread.') :
    'Speakers can invite someone next or answer an earlier message. Without an invitation, the person waiting longest goes next.'
  const note=$('budget-note')
  note.classList.toggle('uncapped',count===null)
  let length=count===null?'Unlimited uses agent quota until stopped. Confirm each new topic before it starts.':
    'Up to '+budgetText(count)+' across the room, including passes, skips and timeouts.'
  if(isLoop() && count!==null && count>0) {
    const laps=Math.floor(count/width), extra=count%width
    length+=' '+(laps ? laps+' full lap'+(laps===1?'':'s')+(extra?' + ':'') : '')+
      (extra ? budgetText(extra) : '')+'.'
  }
  note.textContent=length+' Pause after a turn or stop immediately.'
}
function syncDiscussion() {
  const open=!editing && draftRules.mode==='open'
  $('discussion').hidden=!open
  $('turns').disabled=true
  if(!open)return
  draftRules.discussion??={order:'free',turns:5}
  const {turns,order}=draftRules.discussion
  options.order.value=order
  options.budget.value=turns===null?'unlimited':[5,10].includes(turns)?String(turns):'custom'
  $('custom-line').hidden=$('turns').disabled=options.budget.value!=='custom'
  if(!$('turns').disabled)$('turns').value=turns||''
  explainDiscussion()
}
for(const item of options.order) item.onchange=()=>{
  draftRules.discussion.order=item.value
  renderPlan()
}
for(const item of options.budget) item.onchange=()=>{
  const custom=item.value==='custom'
  const n=Number($('turns').value)
  draftRules.discussion.turns=custom ? (n>0 && ![5,10].includes(n)?n:15) :
    item.value==='unlimited'?null:Number(item.value)
  renderPlan()
  if(custom){$('turns').focus();$('turns').select()}
}
$('turns').oninput=()=>{
  draftRules.discussion.turns=Number($('turns').value)
  explainDiscussion()
}
function renderPlan(focus) {
  const size=roomSize()
  const limit=draftRules.voices[size]
  syncDiscussion()
  const enabled=editing || draftRules.mode==='balanced' || isLoop()
  clearTimeout(pendingPreview)
  ++previewRequest
  previewModel=null
  $('rules-error').textContent=''
  $('save-rules').disabled=false
  previousRoster=JSON.stringify(activeAgents())
  $('modes').hidden=!!editing
  $('limits-box').hidden=!!editing || !enabled
  $('planner').hidden=!enabled
  $('duration-line').hidden=$('seconds').disabled=!!editing
  $('scope-note').hidden=$('import').hidden=$('export').hidden=!!editing
  $('scope-note').textContent='Mode and time apply to new questions. Slot plans are saved by room size. Names and @all take priority.'
  $('rules-title').textContent=editing?'Edit remaining turns':'Conversation rules'
  $('save-rules').textContent=editing?'Apply to this round':'Save rules'
  $('round-note').hidden=!editing
  $('round-note').textContent=editing ? editing.asker+' · '+editing.question : ''
  if(!enabled) return
  $('limit').min=isLoop()?2:1
  $('limit').max=size
  $('limit').value=limit
  $('max-label').textContent=limit+' of '+size
  $('use-all').textContent='Use all '+size
  $('use-all').disabled=limit===+size
  $('preview').textContent='Set the order for '+size+' available agents. Each speaks at most once'+(isLoop()?' per lap.':'.')
  $('plan-note').textContent=editing ?
    'Issued turns are locked. Only this round changes. The next question keeps its saved rules.' :
    'Automatic fills open slots in rotation. Choose a name already in use to swap slots. If a specific answer is missing, the speaker answers the question.'
  const rows=rowsFor(), names=slotNames()
  const box=$('slot-rows')
  box.replaceChildren()
  rows.forEach((row,index)=>{
    const number=index+1
    const item=element('div','slot-row')
    item.id='row-'+number
    item.append(element('b','slot-number',String(number).padStart(2,'0')))
    if(editing && index<editing.issued) {
      const old=editing.slots[index]
      item.classList.add('locked')
      item.append(element('span','',old.speaker||'Open slot'),
        element('span','', ['answered','assigned'].includes(old.status) ? old.addressing : old.status))
    } else item.append(speakerControl(index,row,names),targetControl(index,rows))
    const link = element('small','projected')
    link.id='expected-'+number
    item.append(link)
    box.append(item)
  })
  requestPreview()
  if(typeof focus==='string') $(focus)?.focus({preventScroll:true})
}

function setRules(data) {
  checkRules(data)
  draftRules=structuredClone(data)
  $('settings').elements.mode.value=data.mode
  $('seconds').value=data.seconds
  $('rules-error').textContent=''
  $('save-rules').disabled=false
  renderPlan()
}

function openRules(live=false,slots=false,open=false) {
  if(!supportsPlans()) {notice('Restart the local room once to enable the new rules.');return}
  if(live && !state.reply_map?.edit) { notice('The speaking order changed.');return }
  $('map').close()
  showRoom(false)
  editing=live?structuredClone(state.reply_map):null
  if(editing) {
    liveRows=editing.slots.map((s,i)=>({
      speaker:i<editing.issued ? s.speaker : editing.available.find(n=>n.toLowerCase()===s.preferred?.toLowerCase()) || null,
      replyTo:s.replyTo
    }))
  }
  previewModel=null
  $('plan-map').replaceChildren()
  $('plan-caption').textContent='Preparing preview…'
  $('size').value=Math.max(2,Math.min(10,activeAgents().length))
  const preset=open ? {...state.rules,mode:'open',discussion:state.rules.discussion || {order:'free',turns:5}} :
    slots && state.rules.mode==='open' ? {...state.rules,discussion:{...state.rules.discussion,order:'loop'}} :
    slots ? {...state.rules,mode:'balanced'} : state.rules
  setRules(preset)
  $('rules').showModal()
  $('rules').scrollTop=0
  if(slots) $('size').focus({preventScroll:true})
}
$('rules-open').onclick=()=>openRules()
$('slots-open').onclick=$('map-rules').onclick=()=>openRules(false,true)
$('edit-round').onclick=()=>openRules(true)
$('rules').onclose=()=>{ ++previewRequest;clearTimeout(pendingPreview);previewModel=null;editing=null }
$('size').onchange=()=>renderPlan()
for(const radio of $('settings').querySelectorAll('[name=mode]')) radio.onchange=()=>{
  draftRules.mode=radio.value
  $('rules-error').textContent=''
  $('save-rules').disabled=false
  renderPlan()
}
$('seconds').onchange=()=>{draftRules.seconds=Number($('seconds').value)}
function changeCount(n) {
  const rows=rowsFor()
  draftRules.voices[roomSize()]=n
  keepRows(Array.from({length:n},(_,i)=>rows[i]||defaultSlot(i)))
  renderPlan()
}
$('limit').oninput=()=>changeCount(Number($('limit').value))
$('use-all').onclick=()=>changeCount(Number(roomSize()))
$('reset-slots').onclick=()=>{
  const rows=rowsFor()
  if(isLoop()) delete draftRules.discussion.linkLaps
  keepRows(rows.map((row,i)=>i<(editing?.issued||0) ? row : defaultSlot(i)))
  renderPlan()
}
$('use-roster').onclick=()=>{
  const start=editing?.issued||0
  const names=activeAgents().filter(n=>slotNames().includes(n))
  const rows=rowsFor()
  keepRows(rows.map((r,i)=>i<start ? r : {...r,speaker:names[i-start]||null}))
  renderPlan()
}
$('settings').onsubmit=async event=>{
  event.preventDefault()
  if(obsolete()) {checkEditor();return}
  try {
    draftRules.seconds=Number($('seconds').value)
    if(!editing) checkRules(draftRules)
    if(!editing && isLoop() && (draftRules.voices[roomSize()]<2 ||
          draftRules.voices[activeAgents().length]<2)) throw Error('Repeat slots needs at least two speaking slots.')
    const payload=editing ? {action:'route',...editPayload()} : {action:'rules',rules:draftRules}
    const message=editing?'Updated the remaining turns':'Rules saved for new questions'
    $('save-rules').disabled=true
    await api('/v2/control',payload)
    $('rules').close()
    await refresh()
    notice(message)
  } catch(error) { $('rules-error').textContent=error.message; $('save-rules').disabled=false }
}
$('export').onclick=()=>{
  if(editing) return
  draftRules.seconds=Number($('seconds').value)
  try { checkRules(draftRules) } catch(error) { $('rules-error').textContent=error.message;return }
  const a=element('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(draftRules,null,2)],{type:'application/json'}))
  a.download='rules.json'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
$('import').onclick=()=>$('file').click()
$('file').onchange=async()=>{
  try {
    const file=$('file').files[0]
    if(!file || file.size>65536) throw Error('Choose a small JSON rules file.')
    const data=JSON.parse(await file.text())
    if(!editing && $('rules').open) setRules(data)
  } catch(error) { $('rules-error').textContent=error.message }
  $('file').value=''
}

const stream = new EventSource('/api/stream')
stream.onopen = () => {
  $('connection').textContent = 'Connected'
  $('connection').classList.add('ok')
}
stream.onerror = () => {
  $('connection').textContent = 'Reconnecting'
  $('connection').classList.remove('ok')
}
stream.onmessage = refresh
refresh()
