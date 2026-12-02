import React from 'react'
import { money } from '../format.js'

/** Сравнение зарплатных программ: всё посчитано кодом (agent/salary.py), карточка только показывает. */
export default function SalaryCard({ data }) {
  const [vmeste, plus] = data.options
  const pct = (x) => `${String(x).replace('.', ',')}%`
  return (
    <div className="card salary">
      <div className="card-title">Зарплатная программа · фонд {money(data.payroll_month)}/мес
        {data.employees ? <span className="muted small"> · сотрудников: {data.employees}</span> : null}</div>
      <div className="verdict">{data.verdict}</div>
      <table className="tbl"><tbody>
        <tr className={data.best === 'vmeste' ? 'best' : ''}>
          <td><div><b>{vmeste.name}</b>{data.best === 'vmeste' && <span className="badge confirmed">выгоднее</span>}</div>
            <div className="muted small">Зачисление: {vmeste.crediting}. {vmeste.condition}</div></td>
          <td className="num nowrap">{money(vmeste.cost_month)}<div className="muted small">в месяц</div></td>
        </tr>
        <tr className={data.best === 'biznes_plus' ? 'best' : ''}>
          <td><div><b>{plus.name}</b>{data.best === 'biznes_plus' && <span className="badge confirmed">выгоднее</span>}</div>
            <div className="muted small">Зачисление: {plus.crediting}.{data.offered_rate != null && ` Ставка банка: ${pct(data.offered_rate)}.`}</div></td>
          <td className="num nowrap">{plus.cost_month != null ? money(plus.cost_month)
            : <>{money(plus.cost_range[0])} – {money(plus.cost_range[1])}</>}<div className="muted small">в месяц</div></td>
        </tr>
      </tbody></table>
      {data.best == null && <div className="muted small">Ставка безубыточности: {pct(data.breakeven_rate.toFixed(2))} — спросите у банка ставку для «Бизнес+».</div>}
      <h4>Карта сотрудникам: {data.employee_card.name}</h4>
      <ul className="notes">
        <li>Бесплатно: {data.employee_card.free_if}</li>
        <li>Без комиссии в банкоматах других банков — до {money(data.employee_card.atm_other_free)} в месяц</li>
        {data.card_notes.map((n) => <li key={n}>{n}</li>)}
      </ul>
      <ul className="notes">
        {data.assumptions.map((a) => <li key={a}>{a}</li>)}
        {data.closed.map((c) => <li key={c}>Не рассматривается: {c}</li>)}
      </ul>
      <div className="muted small">{data.disclaimer} Источник: {data.source}.</div>
    </div>
  )
}
