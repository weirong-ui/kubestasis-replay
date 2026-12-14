'use strict'
const el = id => document.getElementById(id)
const packet = JSON.parse(el('packet').textContent)
const empty = item => ({
  pass: null, supported: null, note: '', claim_support: item.answer.claims.map(() => null)
})
let reviews = Object.fromEntries(packet.map(item => [item.id, empty(item)]))
let pos = 0
let dirty = false
const current = () => reviews[packet[pos].id]
const complete = r => r.pass !== null && r.supported !== null
const count = flags => flags.includes(null) ? null : flags.filter(Boolean).length
const node = (tag, text, className) => {
  const child = document.createElement(tag)
  if (text !== undefined) child.textContent = text
  if (className) child.className = className
  return child
}
const pretty = val => typeof val === 'string' ? val : JSON.stringify(val, null, 2)
const message = text => { el('notice').textContent = text }

function showEvidence(ref, button) {
  const item = packet[pos]
  const box = el('evidence')
  box.replaceChildren()
  el('reset').hidden = !ref
  document.querySelectorAll('.refs button').forEach(b => b.setAttribute('aria-pressed', String(b === button)))
  if (ref) {
    box.append(node('div', ref, 'caption'), node('pre', pretty(item.cited[ref])))
    if (matchMedia('(max-width:850px)').matches) box.parentNode.scrollIntoView({block:'start'})
  } else {
    const add = (key, data) => {
      if (data && data.starts_utc) {
        for (const [field, value] of Object.entries(data)) add(key + '.' + field, value)
        return
      }
      const section = node('details')
      const rows = data && data.rows
      section.append(node('summary', key + (rows ? ' · ' + rows.length + ' 行' : '')))
      if (rows) {
        const table = node('table')
        const head = table.createTHead().insertRow()
        for (const col of data.columns) head.append(node('th', col))
        const body = table.createTBody()
        for (const values of rows) {
          const tr = body.insertRow()
          for (const value of values) tr.append(node('td', pretty(value)))
        }
        section.append(table)
      } else section.append(node('pre', pretty(data)))
      section.open = !rows || rows.length <= 30
      box.append(section)
    }
    for (const [key, data] of Object.entries(item.case_evidence)) add(key, data)
  }
  box.scrollTop = 0
}
function update() {
  const r = current()
  const total = Object.values(reviews).filter(complete).length
  el('progress').max = packet.length
  el('progress').value = total
  el('status').textContent = '完成 ' + total + ' / ' + packet.length
  el('export').disabled = total !== packet.length
  el('todo').disabled = total === packet.length
  el('prev').disabled = pos === 0
  el('next').disabled = pos === packet.length - 1
  for (const b of el('decision').children) {
    b.setAttribute('aria-pressed', String(b.dataset.value === String(r.pass)))
    b.disabled = b.dataset.value === 'true' && !r.claim_support.every(v => v === true)
  }
  el('state').textContent = complete(r) ? '已完成 · 支持 ' + r.supported + ' / ' + r.claim_support.length : '尚未完成'
  for (const [i,item] of packet.entries()) {
    el('jump').options[i].textContent = '第 ' + (i+1) + ' 题' + (complete(reviews[item.id]) ? ' · 完成' : '')
  }
}
function change() {
  dirty = true
  message('')
  update()
}
function render(index) {
  pos = index
  el('jump').selectedIndex = pos
  const entry = packet[pos]
  const a = entry.answer
  const r = current()
  el('caption').textContent = entry.task + '  /  ' + a.case + '  /  ' + entry.id
  el('question').textContent = entry.question
  const opened = r.pass !== null || r.claim_support.some(v => v !== null) || !!r.note
  el('work').hidden = !opened
  el('reveal').hidden = opened
  const answer = el('answer')
  const verdict = a.verdict === 'insufficient' ? '证据不足' : '可以回答'
  const action = a.action ? ' · ' + a.action + ' → ' + a.to : ''
  answer.replaceChildren(node('div', verdict + action, 'verdict'))
  for (const [i, claim] of a.claims.entries()) {
    const block = node('div', (i + 1) + '. ' + claim.text, 'claim')
    const refs = node('div', undefined, 'buttons refs')
    for (const ref of claim.refs) {
      const b = node('button', ref)
      b.onclick = () => showEvidence(ref, b)
      refs.append(b)
    }
    const choices = node('div', undefined, 'buttons choices')
    for (const flag of [true,false]) {
      const b = node('button', flag ? '支持' : '不支持')
      b.dataset.value = String(flag)
      b.setAttribute('aria-pressed', String(r.claim_support[i] === flag))
      b.onclick = () => {
        r.claim_support[i] = flag
        r.supported = count(r.claim_support)
        if (!flag && r.pass) r.pass = null
        for (const option of choices.children) option.setAttribute('aria-pressed', String(option === b))
        change()
      }
      choices.append(b)
    }
    block.append(refs, choices)
    answer.append(block)
  }
  for (const [label,values] of [['所缺观测',a.missing],['结论边界',a.limits]]) {
    if (values.length) answer.append(node('h3',label))
    for (const v of values) answer.append(node('p', v))
  }
  el('note').value = r.note
  showEvidence()
  update()
  window.scrollTo(0,0)
}
function download(name) {
  const link = node('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(reviews,null,2)], {type:'application/json'}))
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 5000)
  dirty = false
  message('已请求下载 ' + name + '，请确认文件已保存。')
}
function validDraft(data) {
  if (!data || Object.keys(data).length !== packet.length) return false
  return packet.every(item => {
    const r = data[item.id]
    return r && [null,true,false].includes(r.pass) && typeof r.note === 'string'
      && Array.isArray(r.claim_support) && r.claim_support.length === item.answer.claims.length
      && r.claim_support.every(v => [null,true,false].includes(v))
      && r.supported === count(r.claim_support) && (!r.pass || r.supported === r.claim_support.length)
  })
}
for (const item of packet) el('jump').append(node('option', item.id))
el('jump').onchange = e => render(e.target.selectedIndex)
el('reveal').onclick = () => {
  el('reveal').hidden = true
  el('work').hidden = false
}
el('reset').onclick = () => showEvidence()
el('next').onclick = () => render(pos+1)
el('prev').onclick = () => render(pos-1)
el('todo').onclick = () => {
  for (let i = 1; i <= packet.length; i++) {
    const idx = (pos+i) % packet.length
    if (!complete(reviews[packet[idx].id])) return render(idx)
  }
}
el('note').oninput = e => { current().note = e.target.value; change() }
for (const b of el('decision').children) b.onclick = () => {
  current().pass = b.dataset.value === 'true'
  change()
}
el('draft').onclick = () => download('draft.json')
el('export').onclick = () => download('review.json')
el('load').onclick = () => el('file').click()
el('file').onchange = async event => {
  const file = event.target.files[0]
  if (!file) return
  try {
    const data = JSON.parse(await file.text())
    if (!validDraft(data)) throw Error()
    if (dirty && !confirm('导入将覆盖当前页面未保存的标注，是否继续？')) return
    reviews = data
    dirty = false
    render(Math.max(0,packet.findIndex(item => !complete(reviews[item.id]))))
    message('已恢复当前复核包的标注。')
  } catch { message('导入失败，请选择从这份复核包导出的草稿。') }
  finally { el('file').value = '' }
}
window.addEventListener('beforeunload', event => {
  if (dirty) { event.preventDefault(); event.returnValue = true }
})
render(0)
