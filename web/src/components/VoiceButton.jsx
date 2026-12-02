import React, { useEffect, useRef, useState } from 'react'
import { transcribe } from '../api.js'
import { IconMic, Spinner } from './Icons.jsx'

const MAX_SEC = 40

/** Кнопка микрофона: нажал — говоришь, нажал ещё раз — распознаётся локально. Микрофон не слушает постоянно,
 *  распознанный текст попадает в поле ввода и НЕ отправляется сам — человек проверяет и отправляет. */
export default function VoiceButton({ disabled, sessionId, onResult }) {
  const [state, setState] = useState('idle') // idle | rec | busy
  const [sec, setSec] = useState(0)
  const [err, setErr] = useState(null)
  const rec = useRef(null)
  const timer = useRef(null)

  useEffect(() => () => { clearInterval(timer.current); rec.current?.stream?.getTracks().forEach((t) => t.stop()) }, [])

  async function start() {
    setErr(null)
    if (!navigator.mediaDevices?.getUserMedia) { setErr('Браузер не даёт доступ к микрофону'); return }
    let stream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
    } catch {
      setErr('Нет доступа к микрофону — разрешите его в браузере'); return
    }
    const chunks = []
    const mr = new MediaRecorder(stream)
    mr.ondataavailable = (e) => e.data.size && chunks.push(e.data)
    mr.onstop = async () => {
      clearInterval(timer.current)
      stream.getTracks().forEach((t) => t.stop())
      setState('busy')
      try {
        const blob = new Blob(chunks, { type: mr.mimeType || 'audio/webm' })
        onResult(await transcribe(blob, sessionId))
      } catch (e) {
        setErr(e.message)
      } finally {
        setState('idle')
      }
    }
    mr.start()
    rec.current = mr
    setSec(0); setState('rec')
    timer.current = setInterval(() => setSec((s) => {
      if (s + 1 >= MAX_SEC) mr.state === 'recording' && mr.stop()
      return s + 1
    }), 1000)
  }

  const stop = () => rec.current?.state === 'recording' && rec.current.stop()

  return (
    <span className="voice-btn-wrap">
      <button type="button" className={'mic ' + state} disabled={disabled || state === 'busy'}
        onClick={state === 'rec' ? stop : start}
        title={state === 'rec' ? 'Остановить запись' : 'Продиктовать (распознаётся на этом компьютере)'}>
        {state === 'rec' ? `${sec} с` : state === 'busy' ? <Spinner /> : <IconMic />}
      </button>
      {err && <span className="error small">{err}</span>}
    </span>
  )
}
