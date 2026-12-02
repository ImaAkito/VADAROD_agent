import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  addFault, confirmDraft, declineDraft, getAccounts, getAudit, getClients, getHealth, getSummary, resetDemo, streamChat,
  submitCode,
} from './api.js'
import { fileToBase64, money } from './format.js'
import Cards from './components/Cards.jsx'
import TracePanel from './components/TracePanel.jsx'
import AuditPanel from './components/AuditPanel.jsx'
import SmsModal from './components/SmsModal.jsx'
import VoiceButton from './components/VoiceButton.jsx'
import RichText from './components/RichText.jsx'
import { AgentMark, IconAlert, IconArrowUp, IconLock, IconMic, IconPaperclip, IconReset, IconStop, IconTools, IconX } from './components/Icons.jsx'

const SUGGESTIONS = [
  'Найди мой последний платёж поставщику',
  'Повтори последний платёж Альфе',
  'Хватит ли мне денег до конца месяца?',
  'Переведи денег',
  'Почему ты так решил?',
  'Что у меня запланировано?',
]

let uid = 0
const nextId = () => ++uid

export default function App() {
  const [clients, setClients] = useState([])
  const [clientId, setClientId] = useState(null)
  const [account, setAccount] = useState(null)
  const [health, setHealth] = useState(null)
  const [sessionId, setSessionId] = useState(null)
  const [messages, setMessages] = useState([])
  const [trace, setTrace] = useState([])
  const [auditEvents, setAuditEvents] = useState([])
  const [tab, setTab] = useState('trace')
  const [docStates, setDocStates] = useState({})
  const [sms, setSms] = useState(null)
  const [smsError, setSmsError] = useState(null)
  const [input, setInput] = useState('')
  const [file, setFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const [devOpen, setDevOpen] = useState(false)
  const [summary, setSummary] = useState(null)       // утренняя сводка (грузится при открытии и смене клиента)
  const [voice, setVoice] = useState(null)         // {text, confidence, warnings, reliable} — последнее распознавание
  const abortRef = useRef(null)
  const MAX_LEN = 2000
  const bottom = useRef(null)
  const sessionRef = useRef(null)
  sessionRef.current = sessionId

  const refreshAccount = useCallback((cid) => {
    if (!cid) return
    getAccounts(cid).then(setAccount).catch(() => setAccount(null))
  }, [])
  const refreshAudit = useCallback(() => {
    if (sessionRef.current) getAudit(sessionRef.current).then((r) => setAuditEvents(r.events)).catch(() => {})
  }, [])

  useEffect(() => {
    getHealth().then((h) => { setHealth(h); setClientId(h.default_client_id) }).catch(() => setHealth({ ok: false }))
    getClients().then(setClients).catch(() => {})
  }, [])
  const refreshSummary = useCallback((cid) => {
    if (!cid) return
    getSummary(cid).then(setSummary).catch(() => setSummary(null))
  }, [])
  useEffect(() => { refreshAccount(clientId); refreshSummary(clientId) }, [clientId, refreshAccount, refreshSummary])
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])

  const pushAgent = (item) => setMessages((ms) => [...ms, { id: nextId(), role: 'agent', items: [item] }])

  // события подтверждения приходят и из чата (SSE), и из кнопок (JSON)
  const handleConfirmEvent = (ev, push) => {
    switch (ev.type) {
      case 'sms': setSms(ev); setSmsError(null); break
      case 'otp_error':
        setSmsError(ev.message)
        if (ev.attempts_left === 0) { setSms(null); push({ kind: 'error', text: ev.message }) }
        break
      case 'payment_update': {
        const d = ev.document
        setDocStates((s) => ({ ...s, [d.document_id]: d }))
        setSms(null)
        refreshAccount(clientId)
        break
      }
      case 'final': push({ kind: 'final', text: ev.text }); break
      case 'error': push({ kind: 'error', text: ev.message }); break
      default: break
    }
  }

  async function send(text, attach = file) {
    const msg = (text ?? input).trim()
    if ((!msg && !attach) || busy || msg.length > MAX_LEN) return
    // голосовой запрос: метаданные распознавания уходят агенту, только если текст не правили руками
    const voiceMeta = text == null && voice && voice.text === msg ? { confidence: voice.confidence,
      warnings: voice.warnings.map((w) => w.code) } : null
    setVoice(null)
    setInput(''); setFile(null); setBusy(true)
    let attachment = null
    if (attach) attachment = { name: attach.name, media_type: attach.type, data_base64: await fileToBase64(attach) }
    const agentId = nextId()
    const shown = (/^\d{6}$/.test(msg) ? '••••••' : msg)
    setMessages((ms) => [...ms, { id: nextId(), role: 'user', text: shown, attachmentName: attach?.name, voice: !!voiceMeta },
      { id: agentId, role: 'agent', items: [], pending: true, current: 'Думаю…' }])
    const pushHere = (item) => setMessages((ms) => ms.map((m) => (m.id === agentId ? { ...m, items: [...m.items, item] } : m)))

    const onEvent = (ev) => {
      switch (ev.type) {
        case 'session': setSessionId(ev.session_id); sessionRef.current = ev.session_id; break
        case 'tool_call':
          setTrace((t) => [...t, { ...ev, status: 'running' }])
          setMessages((ms) => ms.map((m) => (m.id === agentId ? { ...m, current: ev.title + '…' } : m)))
          break
        case 'tool_result':
          setTrace((t) => t.map((x) => (x.id === ev.id ? { ...x, status: ev.ok ? 'ok' : 'error', summary: ev.summary } : x)))
          break
        case 'step': pushHere({ kind: 'step', text: ev.text }); break
        case 'card': pushHere({ kind: 'card', card: { kind: ev.kind, data: ev.data } }); break
        case 'clarify': pushHere({ kind: 'clarify', question: ev.question, options: ev.options }); break
        case 'done': setMessages((ms) => ms.map((m) => (m.id === agentId ? { ...m, pending: false } : m))); break
        default: handleConfirmEvent(ev, pushHere)
      }
    }
    try {
      abortRef.current = new AbortController()
      await streamChat({ sessionId: sessionRef.current, clientId, message: msg, attachment, voice: voiceMeta,
        signal: abortRef.current.signal }, onEvent)
    } catch (e) {
      if (e.name === 'AbortError') pushHere({ kind: 'step', text: 'Запрос остановлен — дальнейшие действия не выполнялись.' })
      else onEvent({ type: 'error', message: 'Связь прервалась: ' + e.message })
    } finally {
      setMessages((ms) => ms.map((m) => (m.id === agentId ? { ...m, pending: false } : m)))
      setBusy(false)
      abortRef.current = null
      refreshAccount(clientId)
      setTimeout(refreshAudit, 300)
    }
  }

  const stop = () => abortRef.current?.abort()

  function onVoice(res) {
    setVoice(res)
    if (res.text) setInput((v) => (v ? v + ' ' : '') + res.text)
  }

  async function callConfirm(fn) {
    setBusy(true)
    try {
      const r = await fn()
      r.events.forEach((ev) => handleConfirmEvent(ev, pushAgent))
    } catch (e) {
      setSmsError(e.message)
    } finally {
      setBusy(false)
      refreshAudit()
    }
  }

  const onConfirm = (docId) => callConfirm(() => confirmDraft(docId, sessionRef.current))
  const onDecline = (docId) => callConfirm(() => declineDraft(docId, sessionRef.current))
  const onCode = (code) => callConfirm(() => submitCode(sms.document_id, sessionRef.current, code))

  async function reset() {
    await resetDemo()
    setSessionId(null); sessionRef.current = null
    setMessages([]); setTrace([]); setAuditEvents([]); setDocStates({}); setSms(null)
    refreshAccount(clientId); refreshSummary(clientId)
  }

  function switchClient(id) {
    setClientId(Number(id)); setSessionId(null); sessionRef.current = null
    setMessages([]); setTrace([]); setAuditEvents([]); setDocStates({}); setSms(null)
  }

  async function fault(target, status) {
    await addFault(target, status)
    pushAgent({ kind: 'step', text: `Демо: следующий вызов «${target}» вернёт ошибку ${status}.` })
  }

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <AgentMark size={34} />
          <div>
            <div className="title">AI-агент бизнес-банка</div>
            <select className="client-select" value={clientId || ''} onChange={(e) => switchClient(e.target.value)}>
              {clients.map((c) => <option key={c.id} value={c.id}>{c.id} · {c.name}</option>)}
            </select>
          </div>
        </div>
        <div className="header-right">
          <div className="balance">
            <span>{account ? `Остаток по ${account.accounts.length} счёт(ам)` : 'Остаток'}</span>
            <strong>{account ? money(account.total) : '—'}</strong>
            {health && <span className="meta">{health.llm_mode === 'mock' ? 'демо без модели' : 'локальная модель'} · сегодня {health.today}</span>}
          </div>
          <button className={'icon-btn' + (devOpen ? ' on' : '')} onClick={() => setDevOpen((v) => !v)} title="Демо: симуляция сбоев банка" aria-label="Демо-инструменты"><IconTools /></button>
          <button className="icon-btn" onClick={reset} title="Сбросить демо-данные" aria-label="Сбросить демо"><IconReset /></button>
        </div>
      </header>
      {devOpen && (
        <div className="devbar">
          Симулировать сбой банка на следующем вызове:
          <button onClick={() => fault('documents', 500)}>Документы → 500</button>
          <button onClick={() => fault('balance', 504)}>Баланс → 504</button>
          <button onClick={() => fault('counterparties', 500)}>Контрагенты → 500</button>
          <button onClick={() => fault('sign', 500)}>Подпись → 500</button>
        </div>
      )}
      {health && !health.ok && <div className="devbar error">Банковский сервис недоступен — запустите bank (порт 8001).</div>}

      <main className="layout">
        <section className="chat">
          <div className="messages">
            {summary && <div className="msg agent"><AgentMark size={30} /><div className="agent-body"><Cards card={{ kind: 'summary', data: summary }} docStates={docStates} busy={busy} onConfirm={onConfirm} onDecline={onDecline} /></div></div>}
            {messages.length === 0 && (
              <div className="welcome">
                <AgentMark size={52} />
                <h2>Чем помочь?</h2>
                <p>Найду платёж, подготовлю платёжку по прошлой или по счёту, посчитаю, хватит ли денег.</p>
                <div className="starters">
                  {SUGGESTIONS.map((s) => <button key={s} disabled={busy} onClick={() => send(s, null)}>{s}</button>)}
                </div>
              </div>
            )}
            {messages.map((m) => (m.role === 'user' ? (
              <div key={m.id} className="msg user">
                {m.attachmentName && <div className="attach-chip"><IconPaperclip size={14} /> {m.attachmentName}</div>}
                {m.voice && <span className="tag" title="Продиктовано голосом"><IconMic size={15} /></span>}{m.text}
              </div>
            ) : (
              <div key={m.id} className="msg agent">
                <AgentMark size={30} />
                <div className="agent-body">
                {m.items.map((it, i) => {
                  if (it.kind === 'card') return <Cards key={i} card={it.card} docStates={docStates} busy={busy} onConfirm={onConfirm} onDecline={onDecline} />
                  if (it.kind === 'final') return <RichText key={i} text={it.text} />
                  if (it.kind === 'step') return <div key={i} className="step-note">{it.text}</div>
                  if (it.kind === 'error') return <div key={i} className="error"><IconAlert size={17} /> <span>{it.text}</span></div>
                  if (it.kind === 'clarify') return (
                    <div key={i} className="clarify">
                      <div>{it.question}</div>
                      <div className="chips">{it.options.map((o) => <button key={o} disabled={busy} onClick={() => send(o, null)}>{o}</button>)}</div>
                    </div>
                  )
                  return null
                })}
                {m.pending && <div className="typing"><span className="dots"><i /><i /><i /></span> {m.current}</div>}
                </div>
              </div>
            )))}
            <div ref={bottom} />
          </div>
          <div className="composer-wrap">
            <form className="composer" onSubmit={(e) => { e.preventDefault(); send() }}>
              <label className="attach" title="Приложить счёт: PDF или фото">
                <IconPaperclip />
                <input type="file" accept="application/pdf,image/png,image/jpeg,image/webp" hidden onChange={(e) => setFile(e.target.files?.[0] || null)} />
              </label>
              {file && <span className="file-chip"><span>{file.name}</span><button type="button" aria-label="Убрать файл" onClick={() => setFile(null)}><IconX size={14} /></button></span>}
              <input value={input} onChange={(e) => { setInput(e.target.value); if (voice) setVoice({ ...voice, edited: true }) }}
                disabled={busy} placeholder="Спросите про счета, платежи или прогноз" aria-label="Сообщение" />
              {input.length > MAX_LEN * 0.8 && <span className={'counter' + (input.length > MAX_LEN ? ' over' : '')}>{input.length}/{MAX_LEN}</span>}
              <VoiceButton disabled={busy} sessionId={sessionId} onResult={onVoice} />
              {busy
                ? <button type="button" className="stop" onClick={stop} title="Остановить" aria-label="Остановить"><IconStop /></button>
                : <button type="submit" className="send" title="Отправить" aria-label="Отправить" disabled={(!input.trim() && !file) || input.length > MAX_LEN
                    || !!(voice && !voice.reliable && !voice.edited)}><IconArrowUp /></button>}
            </form>
            {voice && (
              <div className={'voice-check' + (voice.reliable ? '' : ' bad')}>
                Распознано голосом{voice.text ? ` · уверенность ${Math.round(voice.confidence * 100)}%` : ''} — проверьте текст
                перед отправкой{!voice.reliable && !voice.edited ? '. Отправка заблокирована: перезапишите или исправьте текст вручную.' : '.'}
                {voice.warnings.length > 0 && <ul>{voice.warnings.map((w) => <li key={w.code}>{w.message}</li>)}</ul>}
              </div>
            )}
            <div className="composer-hint"><IconLock size={13} /> Платёж уходит только после вашего «да» и кода из SMS</div>
          </div>
        </section>

        <aside className="side">
          <div className="tabs">
            <button className={tab === 'trace' ? 'on' : ''} onClick={() => setTab('trace')}>Ход работы</button>
            <button className={tab === 'audit' ? 'on' : ''} onClick={() => { setTab('audit'); refreshAudit() }}>
              Журнал аудита {auditEvents.length ? `(${auditEvents.length})` : ''}</button>
          </div>
          {tab === 'trace' ? <TracePanel trace={trace} busy={busy} /> : <AuditPanel events={auditEvents} sessionId={sessionId} />}
        </aside>
      </main>
      <SmsModal sms={sms} error={smsError} busy={busy} onSubmit={onCode} onCancel={() => onDecline(sms.document_id)} />
    </div>
  )
}
