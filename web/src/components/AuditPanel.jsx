import React, { useState } from 'react'
import { timeOf } from '../format.js'

const LABEL = {
  turn_started: 'Запрос', turn_finished: 'Ход завершён', llm_call: 'Шаг модели', tool_call: 'Инструмент',
  tool_result: 'Результат', api_call: 'API', draft_prepared: 'Черновик', confirmation_requested: 'Запрошено подтверждение',
  confirmation_given: 'Подтверждено', confirmation_declined: 'Отказ', otp_issued: 'SMS-код выдан',
  otp_failed: 'Неверный код', payment_signed: 'Подписан', payment_sign_failed: 'Ошибка подписи',
  clarification_asked: 'Уточнение', error: 'Ошибка',
}
const IMPORTANT = new Set(['draft_prepared', 'confirmation_requested', 'confirmation_given', 'confirmation_declined',
  'otp_issued', 'otp_failed', 'payment_signed', 'payment_sign_failed', 'error'])

function detail(e) {
  switch (e.event) {
    case 'api_call': return `${e.method} ${e.path} → ${e.status ?? 'нет связи'} · ${e.ms} мс · ${e.request_id?.slice(0, 8)}…`
    case 'tool_call': return `${e.tool}(${JSON.stringify(e.args)})`
    case 'tool_result': return `${e.tool}: ${e.ok ? '' : 'ошибка: '}${e.summary}`
    case 'llm_call': return `шаг ${e.step}, ${e.stop_reason}, ${e.ms} мс`
    case 'turn_started': return `«${e.user_text}» (${e.channel})`
    case 'turn_finished': return e.outcome
    case 'draft_prepared': return `№ ${e.document_id}: ${e.amount} BYN → ${e.counterparty} [${(e.warnings || []).join(', ')}]`
    case 'confirmation_given': return `№ ${e.document_id} · канал: ${e.channel}${e.user_text ? ` («${e.user_text}»)` : ''}`
    case 'otp_issued': return `№ ${e.document_id} → ${e.sent_to}`
    case 'payment_signed': return `№ ${e.document_id} · ${e.sign_type} · ${e.status} · ${e.reference}`
    default: return [e.document_id && `№ ${e.document_id}`, e.message, e.question].filter(Boolean).join(' · ')
  }
}

export default function AuditPanel({ events, sessionId }) {
  const [onlyKey, setOnlyKey] = useState(false)
  const shown = onlyKey ? events.filter((e) => IMPORTANT.has(e.event)) : events
  const download = () => {
    const blob = new Blob([events.map((e) => JSON.stringify(e)).join('\n')], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob); a.download = `audit-${sessionId || 'session'}.jsonl`; a.click()
  }
  return (
    <div className="audit">
      <div className="audit-tools">
        <label className="small"><input type="checkbox" checked={onlyKey} onChange={(e) => setOnlyKey(e.target.checked)} /> только деньги и ошибки</label>
        <button className="link small" onClick={download} disabled={!events.length}>Скачать JSONL</button>
      </div>
      {!events.length && <div className="empty">Журнал пуст — задайте вопрос.</div>}
      <ol className="audit-list">
        {shown.map((e) => (
          <li key={e.event_id} className={'audit-row ' + e.event + (e.ok === false || e.event === 'error' ? ' bad' : '')}>
            <span className="muted">{timeOf(e.ts)}</span> <b>{LABEL[e.event] || e.event}</b>
            <div className="audit-detail">{detail(e)}</div>
          </li>
        ))}
      </ol>
      <div className="trace-footer">Журнал пишется также в <code>logs/audit-*.jsonl</code>. SMS-коды и токены в него не попадают.</div>
    </div>
  )
}
