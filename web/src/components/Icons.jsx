import React from 'react'

/* Небольшой набор линейных иконок (24×24, обводка currentColor) — вместо эмодзи, которые в Windows и macOS
   рисуются по-разному и шумят. Используются только там, где иконка понятнее слова. */
const Svg = ({ children, size = 18, ...rest }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...rest}>{children}</svg>
)

export const IconPaperclip = (p) => <Svg {...p}><path d="M21 11.5 12.6 19.9a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8" /></Svg>
export const IconMic = (p) => <Svg {...p}><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21" /></Svg>
export const IconArrowUp = (p) => <Svg {...p}><path d="M12 19V5M6 11l6-6 6 6" /></Svg>
export const IconStop = (p) => <Svg {...p}><rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none" /></Svg>
export const IconReset = (p) => <Svg {...p}><path d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4.5h4.5" /></Svg>
export const IconTools = (p) => <Svg {...p}><path d="M4 7h10M18 7h2M4 17h4M12 17h8" /><circle cx="16" cy="7" r="2" /><circle cx="10" cy="17" r="2" /></Svg>
export const IconCheck = (p) => <Svg {...p}><path d="m5 12.5 4.5 4.5L19 7.5" /></Svg>
export const IconX = (p) => <Svg {...p}><path d="M6 6l12 12M18 6 6 18" /></Svg>
export const IconAlert = (p) => <Svg {...p}><path d="M12 4 2.8 19.5h18.4L12 4Z" /><path d="M12 10v4M12 17h.01" /></Svg>
export const IconLock = (p) => <Svg {...p}><rect x="5" y="11" width="14" height="9" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></Svg>
export const IconFile = (p) => <Svg {...p}><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" /><path d="M14 3v5h5" /></Svg>
export const IconChevron = ({ open, ...p }) => (
  <Svg {...p} style={{ transition: 'transform .2s ease', transform: open ? 'rotate(180deg)' : 'none' }}><path d="m6 9 6 6 6-6" /></Svg>
)
export const IconStar = (p) => <Svg {...p}><path d="m12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8L3.5 9.7l5.9-.9L12 3.5Z" /></Svg>

/** Знак ассистента: кольцо-градиент в зелёной гамме, без чужих логотипов. */
export const AgentMark = ({ size = 28 }) => (
  <span className="agent-mark" style={{ width: size, height: size }} aria-hidden="true">
    <svg width={size} height={size} viewBox="0 0 32 32">
      <defs>
        <linearGradient id="am-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#9be15d" /><stop offset=".55" stopColor="#21a038" /><stop offset="1" stopColor="#0d8a7a" />
        </linearGradient>
      </defs>
      <circle cx="16" cy="16" r="16" fill="url(#am-g)" />
      <path d="M10 16.5l4 4 8-9" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  </span>
)

export const Spinner = ({ size = 14 }) => <span className="spinner" style={{ width: size, height: size }} aria-hidden="true" />
