import { useEffect, useRef, useState } from 'react'
import { api, type LiveDuty } from '../../lib/api'

export function LiveDutySlider({ job, initial, feedback, onSaved }: {
  job?: string; initial: number; feedback?: LiveDuty | null; onSaved?: (v: number) => void
}) {
  const [value, setValue] = useState(initial)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const latest = useRef<number | null>(null)
  const sending = useRef(false)
  const editing = useRef(false)
  useEffect(() => { if (!editing.current) setValue(initial) }, [initial])
  async function change(next: number) {
    editing.current = true
    setValue(next)
    latest.current = next
    if (sending.current) return
    sending.current = true
    setSaving(true)
    try {
      while (latest.current !== null) {
        const current: number = latest.current
        latest.current = null
        try {
          await api.liveDuty(current, job)
          onSaved?.(current)
          setError('')
        } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
      }
    } finally { sending.current = false; editing.current = false; setSaving(false) }
  }
  const fresh = feedback && (!feedback.at || Date.now() / 1000 - feedback.at < 15)
  return <div className="space-y-2 py-3 text-xs">
    <label className="flex flex-col gap-2">
      <span className="flex justify-between"><span>运行占空比</span><b className="font-mono">{Math.round(value * 100)}%</b></span>
      <input aria-label="运行占空比" type="range" className="lx-slider" min={0.05} max={1} step={0.05} value={value}
        onChange={e => void change(Number(e.target.value))} /></label>
    <p role="status" className="text-lx-muted">{saving ? '正在应用…' : fresh
      ? `执行端生效 ${Math.round(feedback.effective * 100)}% · 最近一次让步 ${feedback.slept_s ?? '—'} 秒`
      : '等待下一批次执行端回执'} · 温控可进一步降低占空比</p>
    {error && <p role="alert" className="text-lx-warning">{error}</p>}
  </div>
}
