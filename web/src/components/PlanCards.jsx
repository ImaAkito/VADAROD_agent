import React, { useState } from 'react'
import { deletePlan } from '../api.js'
import { dayMonth, money } from '../format.js'

/** Утренняя сводка: всё посчитано кодом (daily_summary), карточка только показывает. */
export function SummaryCard({ data }) {
  return (
    <div className="card summary">
      <div className="card-title">Сводка на {dayMonth(data.today)}</div>
      <ul className="summary-list">
        {data.items.map((it) => <li key={it.text} className={'tone-' + it.tone}>{it.text}</li>)}
      </ul>
      <div className="muted small">{data.data_note}</div>
    </div>
  )
}

/** Плановые платежи и ожидаемые поступления, заданные пользователем. Удаление — кнопкой, без модели. */
export function PlansCard({ data: initial }) {
  const [items, setItems] = useState(initial.items)
  const [err, setErr] = useState(null)
  const remove = async (id) => {
    setErr(null)
    try { setItems((await deletePlan(initial.client_id, id)).items) } catch (e) { setErr(e.message) }
  }
  return (
    <div className="card plans">
      <div className="card-title">Запланировано</div>
      {items.length === 0 ? <div className="muted">Пока ничего. Скажите, например: «аренда 1500 каждое 5-е число».</div> : (
        <table className="tbl"><tbody>
          {items.map((p) => (
            <tr key={p.id}>
              <td>{p.title} <span className="muted small">{p.kind === 'payment' ? 'платёж' : 'поступление'}</span>
                <div className="muted small">{p.monthly ? `каждый месяц, с ${dayMonth(p.date)}` : dayMonth(p.date)}</div></td>
              <td className={'num ' + (p.kind === 'payment' ? 'out' : 'in')}>{p.kind === 'payment' ? '−' : '+'}{money(p.amount)}</td>
              <td><button className="link small" onClick={() => remove(p.id)}>Удалить</button></td>
            </tr>
          ))}
        </tbody></table>
      )}
      {err && <div className="error small">{err}</div>}
      <div className="muted small">{initial.note}</div>
    </div>
  )
}
