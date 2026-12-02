import React, { useEffect, useRef, useState } from 'react'
import { money } from '../format.js'

/** Всплывающее «SMS от банка» + ввод одноразового кода. Код генерирует банк при каждом подтверждении. */
export default function SmsModal({ sms, error, busy, onSubmit, onCancel }) {
  const [code, setCode] = useState('')
  const [showToast, setShowToast] = useState(true)
  const input = useRef(null)
  useEffect(() => { setCode(''); setShowToast(true); input.current?.focus() }, [sms?.sms_text])
  if (!sms) return null
  return (
    <>
      {showToast && (
        <div className="sms-toast" onClick={() => setShowToast(false)}>
          <div className="sms-head"><span>Сообщения · Банк</span><span>сейчас</span></div>
          <div>{sms.sms_text}</div>
          <div className="muted small">Симуляция SMS на {sms.sent_to}. Нажмите, чтобы скрыть.</div>
        </div>
      )}
      <div className="modal-backdrop">
        <form className="modal" onSubmit={(e) => { e.preventDefault(); if (code.length === 6) onSubmit(code) }}>
          <h3>Подпись платежа</h3>
          <p>{money(sms.amount)} → {sms.counterparty}</p>
          <p className="muted small">Введите 6-значный код из SMS, отправленного на {sms.sent_to}. Код действует 5 минут, попыток: {sms.attempts_left}.</p>
          <input ref={input} className="code-input" inputMode="numeric" maxLength={6} value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))} placeholder="••••••" />
          {error && <div className="error small">{error}</div>}
          <div className="actions">
            <button className="primary" disabled={busy || code.length !== 6}>Подписать и отправить</button>
            <button type="button" className="ghost" disabled={busy} onClick={onCancel}>Не отправлять</button>
          </div>
        </form>
      </div>
    </>
  )
}
