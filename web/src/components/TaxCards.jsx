import React, { useState } from 'react'
import { markTaxPaid, setTaxProfile } from '../api.js'
import { dayMonth, money } from '../format.js'

function daysWord(n) {
  if (n < 0) return `просрочено на ${-n} дн.`
  if (n === 0) return 'сегодня'
  return `через ${n} дн.`
}

/** Налоги: режим, ближайшие сроки, резерв. Кнопки «Уже заплатил» и ввод дохода/ставки — без модели, напрямую в API. */
export function TaxesCard({ data: initial }) {
  const [data, setData] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const [income, setIncome] = useState('')
  const act = async (fn) => {
    setBusy(true); setErr(null)
    try { setData(await fn()) } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  const open = data.obligations.filter((o) => !o.paid)
  const needIncome = data.regime === 'osn' && open.some((o) => o.id.startsWith('osn-income') && o.amount == null)
  const needRate = data.regime === 'single' && open.some((o) => o.id.startsWith('single-') && o.amount == null)
  return (
    <div className="card taxes">
      <div className="card-title">
        {data.reminder ? 'Налоги: ближайшие сроки' : 'Налоги'}
        <span className="badge draft">{data.regime_label}{data.assumed ? ' (по умолчанию)' : ''}</span>
      </div>
      <table className="tbl"><tbody>
        {data.obligations.map((o) => (
          <tr key={o.id} className={o.paid ? 'paid' : ''}>
            <td><div>{o.title}</div>
              <div className="muted small">{o.basis}{!o.verified && <span className="warn-inline"> · срок сверить: {o.source}</span>}</div></td>
            <td className="muted nowrap">до {dayMonth(o.due)}<div className="small">{o.paid ? 'уплачено' : daysWord(o.days_left)}</div></td>
            <td className="num nowrap">{o.amount == null ? <span className="muted">сумма ?</span> : money(o.amount)}
              {o.estimate && o.amount != null && <div className="muted small">оценка</div>}</td>
            <td>{!o.paid && <button className="link small" disabled={busy}
              onClick={() => act(() => markTaxPaid(data.client_id, o.id))}>Уже заплатил</button>}</td>
          </tr>
        ))}
      </tbody></table>
      {(needIncome || needRate) && (
        <form className="tax-input" onSubmit={(e) => {
          e.preventDefault()
          const v = Number(income.replace(/\s/g, '').replace(',', '.'))
          if (!(v > 0)) { setErr('Введите сумму больше нуля'); return }
          act(() => setTaxProfile(data.client_id, data.regime, needRate ? { single_monthly: v } : { quarter_income: v }))
        }}>
          <input inputMode="decimal" placeholder={needRate ? 'Ставка единого налога в месяц, BYN' : 'Доход за квартал, BYN'}
            value={income} onChange={(e) => setIncome(e.target.value)} disabled={busy} />
          <button className="ghost" disabled={busy}>Посчитать</button>
        </form>
      )}
      <div className="totals">
        <div><span>Держать на налоги</span><b>{money(data.reserve)}</b></div>
        {data.free_after_reserve != null && <div><span>Свободно после резерва</span>
          <b className={data.free_after_reserve < 0 ? 'out' : 'in'}>{money(data.free_after_reserve)}</b></div>}
      </div>
      {data.not_covered?.length > 0 && <ul className="gaps">{data.not_covered.map((x) => <li key={x}>Не учтено: {x}</li>)}</ul>}
      {err && <div className="error small">{err}</div>}
      <div className="muted small">{data.disclaimer}</div>
    </div>
  )
}

/** Смена режима: агент только предлагает, меняет человек кнопкой. */
export function TaxChangeCard({ data }) {
  const [state, setState] = useState(null) // null | 'kept' | summary
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  if (state && typeof state === 'object') return <TaxesCard data={state} />
  if (state === 'kept') return <div className="muted small">Режим не изменён: {data.from_label}.</div>
  const apply = async () => {
    setBusy(true); setErr(null)
    const extra = {}
    if (data.single_monthly) extra.single_monthly = data.single_monthly
    if (data.quarter_income) extra.quarter_income = data.quarter_income
    try { setState(await setTaxProfile(data.client_id, data.to_regime, extra)) } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  return (
    <div className="card taxes">
      <div className="card-title">Сменить налоговый режим?</div>
      <div>{data.from_label} → <b>{data.to_label}</b></div>
      <div className="muted small">От режима зависят сроки и суммы в напоминаниях и резерв под налоги.</div>
      <div className="actions">
        <button className="primary" disabled={busy} onClick={apply}>Сменить режим</button>
        <button className="ghost" disabled={busy} onClick={() => setState('kept')}>Оставить</button>
      </div>
      {err && <div className="error small">{err}</div>}
    </div>
  )
}

/** Первый запуск: выбор налогового режима. Ход агента не блокирует — можно ответить позже. */
export function TaxOnboardingCard({ data }) {
  const [state, setState] = useState(null) // null | 'single' | 'later' | summary
  const [rate, setRate] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const choose = async (regime, extra) => {
    setBusy(true); setErr(null)
    try { setState(await setTaxProfile(data.client_id, regime, extra)) } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  if (state && typeof state === 'object') return <TaxesCard data={{ ...state, reminder: true }} />
  if (state === 'later') return <div className="muted small">Налоговый режим можно выбрать позже — напишите «я на едином налоге» или «я на общей системе».</div>
  return (
    <div className="card taxes">
      <div className="card-title">Какой у вас налоговый режим?</div>
      <div className="muted small">Запомню и буду напоминать о сроках налогов и следить, чтобы платежи не съели деньги, отложенные на них.</div>
      {state === 'single' ? (
        <form className="tax-input" onSubmit={(e) => {
          e.preventDefault()
          const v = Number(rate.replace(/\s/g, '').replace(',', '.'))
          choose('single', v > 0 ? { single_monthly: v } : {})
        }}>
          <input inputMode="decimal" placeholder="Ставка единого налога в месяц, BYN (можно позже)" value={rate}
            onChange={(e) => setRate(e.target.value)} disabled={busy} autoFocus />
          <button className="primary" disabled={busy}>Сохранить</button>
        </form>
      ) : (
        <div className="chips">
          <button disabled={busy} onClick={() => choose('osn')}>Общая система (подоходный налог)</button>
          <button disabled={busy} onClick={() => setState('single')}>Единый налог</button>
          <button disabled={busy} onClick={() => choose('unknown')} title="По закону ИП на общей системе, если не переходил на единый налог">Не знаю</button>
          <button disabled={busy} className="ghost" onClick={() => setState('later')}>Спросить позже</button>
        </div>
      )}
      {err && <div className="error small">{err}</div>}
      <div className="muted small">«Не знаю» — по умолчанию ИП работает на общей системе, если не подавал заявление на единый налог.</div>
    </div>
  )
}
