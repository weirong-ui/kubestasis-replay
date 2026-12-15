const byId = id => document.getElementById(id)
for (const id of ['run', 'question']) {
  byId(id).onchange = event => location.assign('/?case=' + encodeURIComponent(event.target.value))
}
const source = byId('source')
const rows = [...document.querySelectorAll('tr[data-source]')]
const groups = Array.from(document.querySelectorAll('.coverage button'))
let visible = null
function selectGroup(button, refs) {
  for (const item of groups) item.setAttribute('aria-pressed', String(item === button))
  visible = refs ? new Set(refs) : null
  if (source) {
    source.value = ''
    filter()
  }
}
for (const group of groups) group.onclick = () => {
  const active = group.getAttribute('aria-pressed') === 'true'
  selectGroup(active ? null : group, active ? null : group.dataset.refs.split(' ').filter(Boolean))
  if (byId('method')) byId('method').value = group.dataset.method
  byId('count').scrollIntoView({block:'center'})
}
function filter() {
  let count = 0
  for (const row of rows) {
    row.hidden = visible ? !visible.has(row.id) : !!source.value && source.value !== row.dataset.source
    row.classList.remove('selected')
    if (!row.hidden) count++
  }
  byId('count').textContent = count + ' 行'
}
if (source) source.onchange = () => {
  visible = null
  for (const group of groups) group.setAttribute('aria-pressed', 'false')
  filter()
}
function focusRef(ref) {
  const [key, end] = ref.split('-')
  const target = byId(key) || byId(key.split('].')[0] + ']')
  if (!target) return
  selectGroup(null, null)
  document.querySelectorAll('.selected').forEach(el => el.classList.remove('selected'))
  target.classList.add('selected')
  if (end) {
    const [kind, first] = key.split(':')
    for (let i = Number(first); i <= Number(end) && i < Number(first) + rows.length; i++) {
      byId(kind + ':' + i)?.classList.add('selected')
    }
  }
  target.scrollIntoView({block: 'center', inline: 'nearest'})
}
document.addEventListener('click', event => {
  const link = event.target.closest('[data-ref]')
  if (!link) return
  event.preventDefault()
  const ref = link.dataset.ref
  history.replaceState(null, '', '#' + encodeURIComponent(ref))
  focusRef(ref)
})
if (location.hash) focusRef(decodeURIComponent(location.hash.slice(1)))
const radii = [...document.querySelectorAll('[data-radius]')]
function changeWindow(radius) {
  for (const option of radii) option.setAttribute('aria-pressed', String(+option.dataset.radius === radius))
  for (const track of document.querySelectorAll('.trial')) {
    const counts = JSON.parse(track.dataset.counts)[radius]
    track.style.setProperty('--span', radius / 60 * 100 + '%')
    track.querySelector('output').textContent = '命中 ' + counts.pairs + ' 次，去重后 ' + counts.events + ' 条失败'
    for (const marker of track.querySelectorAll('[data-offset]')) {
      marker.classList.toggle('hit', Math.abs(+marker.dataset.offset) <= radius)
    }
  }
}
for (const option of radii) option.onclick = () => changeWindow(+option.dataset.radius)
const attempts = byId('attempt')
if (attempts) attempts.onchange = () => {
  const url = new URL(location.href)
  url.searchParams.set('attempt', attempts.value)
  url.hash = 'archive'
  location.assign(url)
}
for (const button of document.querySelectorAll('[data-delivered]')) {
  button.onclick = () => {
    selectGroup(null, button.dataset.delivered.split(' ').filter(Boolean))
    byId('count').scrollIntoView({block: 'center'})
  }
}
const form = byId('ask')
if (form) form.onsubmit = async event => {
  event.preventDefault()
  const out = byId('answer')
  const button = form.querySelector('button')
  button.disabled = true
  out.textContent = '正在推理…'
  try {
    const res = await fetch('/answers', {method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({case_id: document.body.dataset.case, method: byId('method').value})})
    const data = await res.json()
    if (!res.ok) throw Error('请求失败')
    out.textContent = (data.status === 'ok' ? '格式与引用通过，语义待审' : '本次未通过 · ' + data.status) + ' · ' + data.latency_ms + ' ms'
    const stats = document.createElement('p')
    stats.textContent = '输入 ' + data.input_tokens + ' / 输出 ' + data.output_tokens + ' tokens · 工具 ' + data.calls.length + ' 次'
    out.append(stats)
    if (source && data.observed_refs.length) {
      const seen = document.createElement('button')
      const refs = data.observed_refs.filter(r => byId(r)?.dataset.source)
      seen.textContent = '查看本次实际发送的 ' + refs.length + ' 行'
      seen.onclick = () => {
        selectGroup(null, refs)
        byId('count').scrollIntoView({block:'center'})
      }
      out.append(seen)
    }
    for (const [id, summary] of Object.entries(data.queries)) {
      const p = document.createElement('p')
      p.id = id
      p.textContent = id + ' · ' + summary.trial + ' · ±' + summary.radius_s + ' 秒 · 检查 ' + summary.checked + ' 行，命中 ' + summary.count + ' 条。锚点 ' + summary.anchors.join('、')
      out.append(p)
    }
    const details = document.createElement('details')
    const label = document.createElement('summary')
    label.textContent = '查看调用与原始回答'
    const code = document.createElement('code')
    code.textContent = JSON.stringify({calls:data.calls,answer:data.answer ?? data.turns.at(-1)?.content},null,2)
    details.append(label,code)
    out.append(details)
    if (data.status !== 'ok') return
    const verdict = document.createElement('h3')
    const action = data.answer.action ? ' · ' + data.answer.action + ' → ' + data.answer.to : ''
    verdict.textContent = data.answer.verdict + action
    out.append(verdict)
    for (const claim of data.answer.claims) {
      const p = document.createElement('p')
      p.textContent = claim.text
      for (const ref of claim.refs) {
        const a = document.createElement('a')
        a.href = '#' + ref
        a.dataset.ref = ref
        a.textContent = ' ' + ref
        p.append(a)
      }
      out.append(p)
    }
    for (const text of [...data.answer.missing, ...data.answer.limits]) {
      const p = document.createElement('p')
      p.textContent = text
      out.append(p)
    }
  } catch (err) {
    out.textContent = '本次未成功 · ' + err.message
  } finally {
    button.disabled = false
  }
}
