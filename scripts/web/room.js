import { element, avatar, edges, drawMap, nameColor } from './map.js'

const $ = id => document.getElementById(id)
const clients = { codex:'Codex', claude:'Claude Code', agy:'Antigravity', human:'Human', other:'Agent', legacy:'Legacy' }
const icons = {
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

function choose(name, reply=null) {
  selected = name
  parent = reply
  requestId = id()
  $('audience').textContent = selected === 'all' ? 'Everyone' : selected || 'Room'
  icon($('audience'), 'at')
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

function floor() {
  clearInterval(countdown)
  const panel = $('floor')
  const live = $('live-line')
  const turn = state.turn
  panel.replaceChildren()
  live.replaceChildren()
  $('pause').textContent = state.paused ? 'Resume' : 'Pause'
  icon($('pause'),state.paused ? 'play' : 'pause')
  if (!turn) {
    panel.append(element('h3','',state.paused ? 'Rotation paused' : 'Open floor'))
    const labels = {balanced:'Balanced rotation', everyone:'Everyone answers once', direct:'Only named participants answer'}
    const n = state.people.filter(p => p.client !== 'human' && !p.muted).length
    const limit = state.rules.voices[Math.min(n,10)]
    const count = state.rules.mode === 'balanced' && n > 1 ? ' · Up to ' + limit + ' speakers' : ''
    panel.append(element('p','',labels[state.rules.mode] + count))
    if (state.paused) live.textContent = 'Paused · ' + state.waiting + ' questions waiting'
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
      label.textContent = 'Turn ' + turn.position + ' of ' + turn.total + ' · ' + time
      if (!left) clearInterval(countdown)
    }
    countdown = setInterval(tick,1000)
    tick()
    heading.append(label)
    panel.append(heading,element('p','',turn.reason))
    if (state.next.length) panel.append(element('p','next','Up next · ' + state.next.join(' → ')))
    const controls = element('div','actions')
    controls.append(button('Skip',() => control('skip',{turn:turn.id}),'soft'),
                    button('End round',() => control('finish',{turn:turn.id})))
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
  const links = edges(state,messages)
  const select = p => p.name === state.me || p.muted ? personMenu(p) : choose(p.name)
  drawMap($('small-map'),$('small-caption'),state,links,select)
  if (!$('map').open) return
  drawMap($('large-map'),$('large-caption'),state,links,select)
  const list = $('connections')
  list.replaceChildren()
  for (const link of links.slice(-12).reverse()) {
    const label = link.from + ' → ' + link.to + (link.pending ? ' · Assigned' : ' · Message ' + link.id)
    const row = button(label, () => { $('map').close(); showRoom(false); jump(link.id) })
    row.disabled = !!link.pending
    list.append(row)
  }
  const missed = state.recent.filter(t => ['expired','skipped','passed','cancelled'].includes(t.status))
  if (missed.length) {
    const details = element('details')
    details.append(element('summary','','Recent turns without a reply'))
    for (const t of missed.reverse()) {
      details.append(button('Turn ' + t.id + ' · ' + t.speaker + ' · ' + t.status,
                            () => { $('map').close(); showRoom(false); jump(t.root) }))
    }
    list.append(details)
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
  if (event.to) author.append(element('span','to','→ ' + event.to))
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

$('composer').onsubmit = async event => {
  event.preventDefault()
  const input = $('message')
  const message = input.value.trim()
  if (!message || $('send').disabled) return
  $('send').disabled = true
  input.readOnly = true
  try {
    await sendMessage({message,to:selected,reply_to:parent?.id},requestId)
    input.value = ''
    input.style.height = ''
    choose(null)
  } catch (error) { notice(error.message) }
  finally { input.readOnly = false; $('send').disabled = !input.value.trim() }
}
$('message').oninput = event => {
  const input = event.target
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
function preview() {
  const size = Number($('size').value)
  const n = draftRules.voices[size]
  $('limit').max = size
  $('limit').value = n
  $('max-label').textContent = n + ' of ' + size
  $('limits-box').hidden = draftRules.mode !== 'balanced'
  $('preview').textContent = n === 1 ? 'One person answers. The lead rotates.' :
    n === 2 ? 'An opening answer, then a response.' : 'An opening answer, ' + (n-2) + (n===3 ? ' response' : ' responses') + ', then a closing view.'
}

function setRules(data) {
  if (!['balanced','direct','everyone'].includes(data?.mode) ||
      !Number.isInteger(data.seconds) || data.seconds < 15 || data.seconds > 1800 ||
      !data.voices || Object.keys(data.voices).length !== 9 || Object.keys(data).length !== 3 ||
      [...$('size').options].some(o => !Number.isInteger(data.voices[o.value]) || data.voices[o.value] < 1 || data.voices[o.value] > +o.value)) {
    throw Error('Choose a valid rules file with speaker counts for 2 to 10 agents.')
  }
  draftRules = structuredClone(data)
  $('settings').elements.mode.value = data.mode
  $('seconds').value = data.seconds
  $('rules-error').textContent = ''
  preview()
}
$('rules-open').onclick = () => {
  const size = state.people.filter(p => p.client !== 'human' && !p.muted).length
  $('size').value = Math.max(2,Math.min(10,size))
  setRules(state.rules)
  $('rules').showModal()
}
$('settings').onchange = () => {
  draftRules.mode = $('settings').elements.mode.value
  draftRules.seconds = Number($('seconds').value)
  preview()
}
$('limit').oninput = () => { draftRules.voices[$('size').value] = Number($('limit').value); preview() }
$('settings').onsubmit = async event => {
  event.preventDefault()
  try {
    draftRules.seconds = Number($('seconds').value)
    await api('/v2/control',{action:'rules',rules:draftRules})
    $('rules').close()
    await refresh()
    notice('Rules saved for new questions')
  } catch (error) { $('rules-error').textContent = error.message }
}
$('export').onclick = () => {
  const a = element('a')
  a.href = URL.createObjectURL(new Blob([JSON.stringify(draftRules,null,2)],{type:'application/json'}))
  a.download = 'rules.json'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href),1000)
}
$('import').onclick = () => $('file').click()
$('file').onchange = async () => {
  try {
    const file = $('file').files[0]
    if (!file || file.size > 8192) throw Error('Choose a small JSON rules file.')
    setRules(JSON.parse(await file.text()))
  } catch (error) { $('rules-error').textContent = error.message }
  $('file').value = ''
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
