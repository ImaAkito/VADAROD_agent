import React, { useState } from 'react'
import { IconCheck, IconLock, IconX, Spinner } from './Icons.jsx'

const ICON = { running: <Spinner size={10} />, ok: <IconCheck size={12} />, error: <IconX size={12} /> }

function Row({ t }) {
  const [open, setOpen] = useState(false)
  return (
    <li className={'trace-row ' + t.status} onClick={() => setOpen((v) => !v)}>
      <div className="trace-head">
        <span className="trace-dot">{ICON[t.status]}</span>
        <span className="trace-title">{t.title}</span>
        <code>{t.name}</code>
      </div>
      {t.summary && <div className="trace-summary">{t.summary}</div>}
      {open && <pre className="trace-args">{JSON.stringify(t.args, null, 2)}</pre>}
    </li>
  )
}

export default function TracePanel({ trace, busy }) {
  return (
    <div className="trace">
      <div className="trace-header">
        <h3>Ход работы агента</h3>
        <span className={'status ' + (busy ? 'on' : '')}>{busy ? 'работает' : 'ожидает'}</span>
      </div>
      <p className="trace-hint">Каждый вызов банковского API. Нажмите на шаг, чтобы увидеть параметры.</p>
      {trace.length === 0 && <div className="empty">Пока пусто — задайте вопрос.</div>}
      <ol>{trace.map((t) => <Row key={t.id} t={t} />)}</ol>
      <div className="trace-footer"><IconLock size={14} /> Агент только готовит платежи. Отправка — после вашего «да» и одноразового SMS-кода.</div>
    </div>
  )
}
