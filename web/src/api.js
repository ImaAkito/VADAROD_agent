// Клиент к agent service. Контракт — docs/API_CONTRACT.md

async function json(res) {
  const body = await res.json().catch(() => ({}))
  if (!res.ok) {
    const d = body.detail
    throw new Error((d && (d.message || (typeof d === 'string' ? d : JSON.stringify(d)))) || body.message || `HTTP ${res.status}`)
  }
  return body
}

/** Отправить сообщение агенту; onEvent вызывается на каждое событие SSE. */
export async function streamChat({ sessionId, clientId, message, attachment, voice, signal }, onEvent) {
  const res = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({ session_id: sessionId, client_id: clientId, message, attachment,
      input_mode: voice ? 'voice' : 'text', voice: voice || null }),
  })
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}))
    onEvent({ type: 'error', message: body.detail || `Ошибка ${res.status}` })
    onEvent({ type: 'done' })
    return
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let i
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, i)
      buf = buf.slice(i + 2)
      const line = chunk.split('\n').find((l) => l.startsWith('data: '))
      if (line) onEvent(JSON.parse(line.slice(6)))
    }
  }
}

export async function transcribe(blob, sessionId) {
  return json(await fetch(`/api/voice?session_id=${sessionId || ''}`, {
    method: 'POST', headers: { 'Content-Type': blob.type || 'audio/webm' }, body: blob,
  }))
}

export const getHealth = async () => json(await fetch('/api/health'))
export const getClients = async () => json(await fetch('/api/clients'))
export const getAccounts = async (clientId) => json(await fetch(`/api/accounts?client_id=${clientId}`))
export const getAudit = async (sessionId) => json(await fetch(`/api/audit?session_id=${sessionId}`))

const post = async (url, body) => json(await fetch(url, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined,
}))

export const confirmDraft = (docId, sessionId) => post(`/api/payments/${docId}/confirm?session_id=${sessionId}`)
export const declineDraft = (docId, sessionId) => post(`/api/payments/${docId}/decline?session_id=${sessionId}`)
export const submitCode = (docId, sessionId, code) => post(`/api/payments/${docId}/code`, { session_id: sessionId, code })
export const addFault = (target, status) => post('/api/faults', { target, status, times: 1 })
export const resetDemo = () => post('/api/reset')
export const setTaxProfile = (clientId, regime, extra = {}) =>
  post('/api/taxes/profile', { client_id: clientId, regime, ...extra })
export const markTaxPaid = (clientId, obligationId) =>
  post('/api/taxes/paid', { client_id: clientId, obligation_id: obligationId })
export const getSummary = async (clientId) => json(await fetch(`/api/summary?client_id=${clientId}`))
export const deletePlan = async (clientId, id) => json(await fetch(`/api/plans/${id}?client_id=${clientId}`, { method: 'DELETE' }))
