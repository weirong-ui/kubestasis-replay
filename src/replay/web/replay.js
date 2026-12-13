const byId = id => document.getElementById(id)
for (const id of ['run', 'question']) {
  byId(id).onchange = event => location.assign('/?case=' + encodeURIComponent(event.target.value))
}
const source = byId('source')
const rows = [...document.querySelectorAll('tr[data-source]')]
function filter() {
  let count = 0
  for (const row of rows) {
    row.hidden = !!source.value && source.value !== row.dataset.source
    row.classList.remove('selected')
    if (!row.hidden) count++
  }
  byId('count').textContent = count + ' 行'
}
if (source) source.onchange = filter
function focusRef(ref) {
  const [key, end] = ref.split('-')
  const target = byId(key) || byId(key.split('].')[0] + ']')
  if (!target) return
  if (source) {
    source.value = ''
    filter()
  }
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
    if (!res.ok || data.status !== 'ok') throw Error(data.status || '请求失败')
    const action = data.answer.action ? ' · ' + data.answer.action + ' → ' + data.answer.to : ''
    out.textContent = data.answer.verdict + action + ' · ' + data.latency_ms + ' ms'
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
