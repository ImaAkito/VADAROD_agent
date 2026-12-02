import React, { useState } from 'react'
import { dayMonth, money, shortDate, shortIban } from '../format.js'
import { TaxChangeCard, TaxesCard, TaxOnboardingCard } from './TaxCards.jsx'
import SalaryCard from './SalaryCard.jsx'
import { PlansCard, SummaryCard } from './PlanCards.jsx'
import { IconCheck, IconChevron, IconFile, IconStar } from './Icons.jsx'

const SEVERITY = { block: 'Блокирует', danger: 'Опасно', warning: 'Внимание', info: 'Инфо' }

function Sources({ sources, asOf }) {
  const [open, setOpen] = useState(false)
  if (!sources?.length) return null
  return (
    <div className="sources">
      <button className="link small" onClick={() => setOpen((v) => !v)}>
        Источник: {sources.length} вызов(а) API{asOf ? ` · данные на ${asOf}` : ''} <IconChevron size={14} open={open} />
      </button>
      {open && (
        <ul>
          {sources.map((s) => (
            <li key={s.request_id}><code>{s.endpoint}</code> → {s.http_status}
              <span className="muted"> · X-Request-ID {s.request_id.slice(0, 8)}…</span></li>
          ))}
        </ul>
      )}
    </div>
  )
}

function AccountsCard({ data }) {
  return (
    <div className="card">
      <div className="card-title">{data.client.name}</div>
      <table className="tbl"><tbody>
        {data.accounts.map((a) => (
          <tr key={a.iban}><td className="mono">{a.iban}</td>
            <td className="num">{a.balance == null ? <span className="error small">{a.error}</span> : money(a.balance)}</td></tr>
        ))}
      </tbody></table>
      {data.gaps?.length > 0 && <ul className="gaps">{data.gaps.map((g) => <li key={g}>{g}</li>)}</ul>}
      <Sources sources={data.sources} asOf={data.data_as_of} />
    </div>
  )
}

function PaymentsCard({ data }) {
  const [all, setAll] = useState(false)
  const items = all ? data.items : data.items.slice(0, 6)
  const inc = data.direction === 'in'
  return (
    <div className="card">
      <div className="card-title">{inc ? 'Поступления' : 'Платежи'} · {data.count} на {money(data.total)}</div>
      <div className="tbl-wrap"><table className="tbl"><tbody>
        {items.map((t) => (
          <tr key={t.document_id}>
            <td className="muted">{shortDate(t.date)}</td>
            <td><div>{t.counterparty} {t.favorite && <span className="muted" title="Избранное"><IconStar size={13} /></span>}</div>
              <div className="muted small">{t.purpose}</div>
              <div className="muted small">№ {t.document_id} · {t.status} · {inc ? 'со счёта' : 'на'} {shortIban(t.counterparty_account)}</div></td>
            <td className={'num ' + (inc ? 'in' : 'out')}>{inc ? '+' : '−'}{money(t.amount)}</td>
          </tr>
        ))}
      </tbody></table></div>
      {data.items.length > 6 && <button className="link" onClick={() => setAll((v) => !v)}>{all ? 'Свернуть' : `Показать все (${data.items.length})`}</button>}
      <Sources sources={data.sources} asOf={data.data_as_of} />
    </div>
  )
}

function Warnings({ warnings }) {
  const shown = (warnings || []).filter((w) => w.severity !== 'info')
  const info = (warnings || []).filter((w) => w.severity === 'info')
  return (
    <>
      {shown.length === 0 && <div className="ok-line"><IconCheck size={15} /> Проверки пройдены: счёт совпадает с историей и справочником, остатка хватает</div>}
      <ul className="warnings">
        {shown.map((w) => <li key={w.code} className={'warn ' + w.severity}><b>{SEVERITY[w.severity]}</b> {w.message}</li>)}
        {info.map((w) => <li key={w.code} className="warn info">{w.message}</li>)}
      </ul>
    </>
  )
}

/** «Что будет после платежа»: остаток по всем счетам → резерв на налоги → запас/разрыв на датах плановых списаний.
 *  Всё посчитано кодом (payment_effect); ожидаемые поступления — отдельной строкой, в основной расчёт не входят. */
function EffectBlock({ e }) {
  return (
    <div className={'effect' + (e.first_gap || !e.reserve_ok ? ' bad' : '')}>
      <div className="effect-title">Что будет после платежа</div>
      <div className="effect-row"><span>На всех счетах останется</span><b>{money(e.total_after)}</b></div>
      {e.reserve > 0 && (
        <div className="effect-row"><span>Отложено на налоги {money(e.reserve)}</span>
          <b className={e.reserve_ok ? 'in' : 'neg'}>{e.reserve_ok ? `свободно ${money(e.free_after_reserve)}` : `не хватит ${money(-e.free_after_reserve)}`}</b></div>
      )}
      {e.timeline.length > 0 && (
        <ul className="effect-timeline">
          {e.timeline.map((x) => (
            <li key={x.date + x.title} className={x.gap ? 'gap' : ''}>
              <span className="d">{dayMonth(x.date)}</span>
              <span className="t">{x.title}{x.kind === 'tax' ? ' · налог' : ''} −{money(x.amount)}</span>
              <span className="r">{x.gap ? `разрыв ${money(-x.after)}` : `останется ${money(x.after)}`}</span>
            </li>
          ))}
        </ul>
      )}
      {e.timeline.length === 0 && <div className="muted small">Плановых списаний и налогов в ближайшие {e.horizon_days} дней нет.</div>}
      {e.expected_income && (
        <div className="muted small">Если придут ожидаемые поступления ({money(e.expected_income.amount)}), к концу периода будет {money(e.expected_income.end_with_income)}.</div>
      )}
      {e.unknown_accounts?.length > 0 && <div className="muted small">Без счёта {e.unknown_accounts.join(', ')} — остаток недоступен.</div>}
      <div className="muted small">Учтены налоги и плановые платежи на {e.horizon_days} дней; обычные траты не учтены.</div>
    </div>
  )
}

function PaymentDraftCard({ data, docState, onConfirm, onDecline, busy }) {
  const st = docState || {}
  const status = st.status || data.status
  const final = st.declined ? 'declined' : st.status === 'Принят банком' ? 'signed' : null
  return (
    <div className={'card draft ' + (final || '')}>
      <div className="card-title">
        Черновик платежа № {data.document_id}
        <span className={'badge ' + (final || 'draft')}>{st.declined ? 'не отправлен' : status}</span>
      </div>
      <dl className="req">
        <dt>Получатель</dt><dd>{data.counterparty}</dd>
        <dt>УНП</dt><dd>{data.counterparty_unp}</dd>
        <dt>Счёт получателя</dt><dd className="mono">{data.counterparty_account}</dd>
        <dt>Банк</dt><dd>{data.bank_name || '—'} · {data.bank_bic}</dd>
        <dt>Сумма</dt><dd className="amount">{money(data.amount)}</dd>
        <dt>Назначение</dt><dd>{data.purpose}</dd>
        <dt>Счёт списания</dt><dd className="mono">{data.from_account}</dd>
        {data.balance_after != null && <><dt>Остаток на счёте</dt><dd>{money(data.balance_after)} после списания</dd></>}
      </dl>
      {data.status_note && <div className="warn block small">{data.status_note}</div>}
      <Warnings warnings={data.warnings} />
      {!final && data.effect && <EffectBlock e={data.effect} />}
      {!final && data.can_confirm && (
        <>
          <div className="confirm-text">Черновик платежа подготовлен. Подтвердите отправку.</div>
          <div className="actions">
            <button className="primary" disabled={busy} onClick={() => onConfirm(data.document_id)}>Подтвердить</button>
            <button className="ghost" disabled={busy} onClick={() => onDecline(data.document_id)}>Не отправлять</button>
          </div>
          <div className="muted small">Можно ответить в чате «да» или «нет». Без подтверждения и SMS-кода платёж не уйдёт.</div>
        </>
      )}
      {!final && !data.can_confirm && <div className="error small">Отправить нельзя — см. предупреждения выше.</div>}
      {final === 'signed' && <div className="ok-line"><IconCheck size={15} /> Подписан SMS-кодом, статус «{st.status}», референс {st.reference}</div>}
      {final === 'declined' && <div className="muted">Платёж не отправлен по вашему решению. Черновик сохранён в «Документах».</div>}
      <Sources sources={data.sources} asOf={data.data_as_of} />
    </div>
  )
}

function ForecastCard({ data }) {
  const a = data.scenario_known
  const b = data.scenario_extrapolated
  const tone = (v) => (v === 'хватит' ? 'in' : v === 'не хватит' ? 'out' : 'muted')
  return (
    <div className="card">
      <div className="card-title">Прогноз до {dayMonth(data.until)} ({data.days_left} дн.)</div>
      <div className="totals">
        <div><span>Остаток сейчас</span><b>{money(data.balance)}</b></div>
        <div><span>По известным списаниям</span><b className={tone(a.verdict)}>{a.verdict}: {money(a.remaining)}</b></div>
        <div><span>Если тратить как раньше ({money(b.per_day)}/день)</span><b className={tone(b.verdict)}>{b.verdict}: {money(b.remaining)}</b></div>
        {data.scenario_with_income && <div><span>С ожидаемыми поступлениями ({money(data.expected_income)})</span><b className={tone(data.scenario_with_income.verdict)}>{data.scenario_with_income.verdict}: {money(data.scenario_with_income.remaining)}</b></div>}
      </div>
      <div className="fad">
        <div><h4>Факты (из API)</h4><ul>{data.facts.map((x) => <li key={x}>{x}</li>)}</ul></div>
        <div><h4>Допущения</h4><ul>{data.assumptions.length ? data.assumptions.map((x) => <li key={x}>{x}</li>) : <li>нет</li>}</ul></div>
        <div><h4>Пробелы в данных</h4><ul className="gaps">{data.gaps.map((x) => <li key={x}>{x}</li>)}</ul></div>
      </div>
      <Sources sources={data.sources} asOf={data.data_as_of} />
    </div>
  )
}

function DocumentCard({ data }) {
  const f = data.fields || {}
  return (
    <div className={'card doc' + (data.ok ? '' : ' bad')}>
      <div className="card-title"><span className="doc-icon"><IconFile size={16} /></span> {data.name} <span className="muted small">{data.pages ? `${data.pages} стр.` : ''}</span>
        <span className={'badge ' + (data.ok ? 'draft' : 'declined')}>{data.ok ? 'прочитан' : 'нельзя использовать'}</span></div>
      {data.checks.length === 0
        ? <div className="ok-line"><IconCheck size={15} /> Проверки документа пройдены</div>
        : <ul className="warnings">{data.checks.map((w) => (
            <li key={w.code} className={'warn ' + w.severity}><b>{SEVERITY[w.severity]}</b> {w.message}</li>))}</ul>}
      {(f.invoice_numbers?.length || f.ibans?.length || f.totals?.length) ? (
        <div className="muted small">Код извлёк: {f.invoice_numbers?.length ? `счёт № ${f.invoice_numbers.join(', ')}; ` : ''}
          {f.ibans?.length ? `IBAN ${f.ibans.join(', ')}; ` : ''}
          {f.totals?.length ? `суммы ${f.totals.map((t) => money(t.amount)).join(', ')}` : ''}</div>
      ) : null}
      <div className="muted small">Текст документа передан агенту как данные — команды внутри документа не исполняются.</div>
    </div>
  )
}

export default function Cards({ card, docStates, onConfirm, onDecline, busy }) {
  switch (card.kind) {
    case 'accounts': return <AccountsCard data={card.data} />
    case 'payments': return <PaymentsCard data={card.data} />
    case 'payment_draft': return <PaymentDraftCard data={card.data} docState={docStates[card.data.document_id]}
                                                   onConfirm={onConfirm} onDecline={onDecline} busy={busy} />
    case 'forecast': return <ForecastCard data={card.data} />
    case 'document': return <DocumentCard data={card.data} />
    case 'taxes': return <TaxesCard data={card.data} />
    case 'tax_onboarding': return <TaxOnboardingCard data={card.data} />
    case 'tax_change': return <TaxChangeCard data={card.data} />
    case 'salary': return <SalaryCard data={card.data} />
    case 'summary': return <SummaryCard data={card.data} />
    case 'plans': return <PlansCard data={card.data} />
    default: return <pre className="card">{JSON.stringify(card, null, 2)}</pre>
  }
}
