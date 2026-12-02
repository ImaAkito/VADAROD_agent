export const money = (x) =>
  x == null ? '—' : Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' BYN'

const MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря']

export const dayMonth = (iso) => {
  if (!iso) return '—'
  const [, m, d] = iso.split('-').map(Number)
  return `${d} ${MONTHS[m - 1]}`
}

export const shortDate = (iso) => (iso ? iso.slice(8, 10) + '.' + iso.slice(5, 7) : '')

export const shortIban = (iban) => (iban ? `${iban.slice(0, 4)} … ${iban.slice(-6)}` : '—')

export const timeOf = (ts) => (ts ? new Date(ts).toLocaleTimeString('ru-RU') : '')

export function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result).split(',')[1])
    r.onerror = reject
    r.readAsDataURL(file)
  })
}
