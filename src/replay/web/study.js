'use strict'
const el = id => document.getElementById(id)
const main = document.querySelector('main')
const data = JSON.parse(el('data').textContent)
const cells = [...document.querySelectorAll('.cell')]
const rows = [...document.querySelectorAll('.cases tbody tr')]
const notes = {
  citation: '至少一条引用无法定位到这道题的证据，或缺少引用。',
  citation_not_observed: '模型引用了题内存在、这次回答没有收到的证据。',
  pass: '动作、目标、判断和引用通过自动检查，推理过程仍需单独核对。',
  pending: '格式、判断和引用通过自动检查。仍需逐条确认引用是否支持陈述。',
  wrong_decision: '引用可以定位。预测的动作或目标副本数与固定 Go 结果不同。',
  wrong_verdict: '模型对证据能否回答问题的判断与预登记要求不同。',
  invalid_json: '回复无法解析为完整 JSON。请结合输出用量检查是否达到上限。',
  timeout: '等待超时。已回传的用量可能不完整，总耗时也可能包含系统挂起。',
  unrun: '这次只做配置检查，没有模型回答。',
}
function detail(label,value) {
  const part = document.createElement('div')
  const title = document.createElement('dt')
  const text = document.createElement('dd')
  title.textContent = label
  text.textContent = value
  part.append(title,text)
  el('details').append(part)
}
function selectRecord(id, focus=false) {
  const r = data.scores[id]
  for (const button of cells) button.setAttribute('aria-pressed', String(button.dataset.record === id))
  for (const row of rows) row.classList.toggle('active', row.dataset.id === r.case)
  el('detail').hidden = false
  el('record-label').textContent = r.case + ' · ' + data.methods[r.method] + ' · 第 ' + r.repeat + ' 轮'
  el('tag').className = r.category
  el('tag').textContent = data.legend[r.category]
  el('question').textContent = data.questions[r.case]
  el('explain').textContent = notes[r.grade] || ('本次状态为 ' + r.grade)
  let prediction = ''
  if (data.decisions[r.case]) {
    const expected = data.decisions[r.case]
    const response = r.action && r.to !== null ? r.action + ' → ' + r.to : '无完整预测'
    prediction = 'Go 回放 ' + expected.action + ' → ' + expected.to + '　模型 ' + response
  }
  el('decision').textContent = prediction
  el('details').replaceChildren()
  detail('输入 / 输出 tokens', r.input_tokens + ' / ' + r.output_tokens)
  detail('经过时间', (r.latency_ms / 1000).toLocaleString('zh-CN',{maximumFractionDigits:1}) + ' 秒')
  if (r.case.startsWith('D')) detail('首轮计划 / 累计发送', r.initial_rows + ' / ' + r.observed_rows + ' 行')
  else detail('模型判断', r.verdict || '无')
  detail('工具调用 / 已回传', r.tools + ' / ' + r.delivered_calls)
  el('refs').textContent = '去重引用中，已发送 ' + r.cited_observed + ' 条，未发送 ' + r.cited_unseen + ' 条，无法定位 ' + r.cited_unknown + ' 条。'
  const query = new URLSearchParams({case:r.case})
  if (r.example) {
    query.set('study',main.dataset.study)
    query.set('attempt',r.repeat + '/' + r.method)
  }
  el('view').href = '/?' + query + (r.example ? '#archive' : '')
  el('view').textContent = r.example ? '回看模型原文与引用 →' : '查看题内证据 →'
  const other = main.dataset.other
  if (other) {
    const target = new URLSearchParams({study:other})
    const comparable = !r.case.startsWith('D')
    if (comparable) target.set('record',id)
    const href = '/study?' + target
    document.querySelector('[data-study-link="' + other + '"]').href = href
    const pair = el('pair')
    pair.hidden = !comparable
    pair.href = href
    pair.textContent = '查看同题同轮 · ' + (other === 'policy' ? '开启字段约束' : '关闭字段约束') + ' →'
  }
  const url = new URL(location.href)
  url.searchParams.set('record', id)
  url.hash = ''
  history.replaceState(null,'',url)
  if (focus && matchMedia('(max-width:980px)').matches) el('detail').scrollIntoView({block:'start'})
}
function filter(reset=false) {
  if (reset) el('family').value = el('status').value = ''
  const family = el('family').value
  const status = el('status').value
  for (const cell of cells) cell.disabled = status !== '' && cell.dataset.outcome !== status
  for (const row of rows) {
    row.hidden = !row.dataset.id.startsWith(family) || !row.querySelector('button:enabled')
  }
  const visible = cells.filter(c => !c.disabled && !c.closest('tr').hidden)
  el('empty').hidden = visible.length > 0
  el('detail').hidden = !visible.length
  if (visible.length && !visible.some(c => c.getAttribute('aria-pressed') === 'true')) {
    selectRecord(visible[0].dataset.record)
  }
}
for (const id of ['family','status']) el(id).onchange = () => filter()
el('clear').onclick = () => filter(true)
for (const cell of cells) cell.onclick = () => selectRecord(cell.dataset.record,true)
for (const link of document.querySelectorAll('[data-preview]')) link.onclick = () => {
  filter(true)
  selectRecord(link.dataset.preview,true)
  if (matchMedia('(min-width:981px)').matches) {
    document.querySelector('.cell[aria-pressed=true]').scrollIntoView({block:'nearest'})
  }
}
selectRecord(main.dataset.current)
