import React from 'react'

// Минимальный рендер ответа агента: абзацы, списки «- », **жирный**.
function inline(s) {
  return s.split(/(\*\*[^*]+\*\*)/g).map((p, i) =>
    p.startsWith('**') && p.endsWith('**') ? <strong key={i}>{p.slice(2, -2)}</strong> : p)
}

export default function RichText({ text }) {
  const blocks = []
  let list = null
  for (const raw of (text || '').split('\n')) {
    const line = raw.trimEnd()
    const m = line.match(/^\s*[-•*]\s+(.*)/) || line.match(/^\s*\d+[.)]\s+(.*)/)
    if (m) {
      if (!list) { list = []; blocks.push({ list }) }
      list.push(m[1])
    } else {
      list = null
      if (line.trim()) blocks.push({ p: line.replace(/^#+\s*/, '') })
    }
  }
  return (
    <div className="rich">
      {blocks.map((b, i) => (b.list
        ? <ul key={i}>{b.list.map((li, j) => <li key={j}>{inline(li)}</li>)}</ul>
        : <p key={i}>{inline(b.p)}</p>))}
    </div>
  )
}
