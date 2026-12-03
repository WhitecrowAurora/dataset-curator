import { useState } from 'react'
import { FlaskConical } from 'lucide-react'
import { api, type CenterState } from '../../lib/api'
import { ToggleRow } from '../ui/controls'

export function NativeCacheControls({
  inputCacheEnabled,
  prefixCacheEnabled,
  disabled,
  onApplied,
}: {
  inputCacheEnabled: boolean
  prefixCacheEnabled: boolean
  disabled: boolean
  onApplied: (state: CenterState, inputCacheEnabled: boolean, prefixCacheEnabled: boolean) => void
}) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const toggle = async (key: 'input' | 'prefix', enabled: boolean) => {
    const input = key === 'input' ? enabled : inputCacheEnabled
    const prefix = key === 'prefix' ? enabled : prefixCacheEnabled
    setBusy(true)
    setError('')
    setMessage('正在应用…')
    try {
      const result = await api.centerNativeCache(input, prefix)
      onApplied(result.state, input, prefix)
      setMessage(result.live ? '已即时生效' : '已保存，下次 Native 启动时生效')
    } catch (cause) {
      setMessage('')
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="w-full min-w-0 rounded-xl border border-lx-accent/40 bg-lx-accent-subtle/40 px-3 py-2.5">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-[10rem]">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-lx-accent">
            <FlaskConical size={14} aria-hidden="true" />
            <span>Native 实验缓存</span>
            <span className="rounded-full bg-lx-accent/10 px-1.5 py-0.5 text-[9px] font-medium">实验</span>
          </div>
          <span className="mt-0.5 block text-[10px] leading-relaxed text-lx-muted">
            {disabled ? '切换到本机 Native + Torii 后可用' : '可在推理运行中即时切换'}
          </span>
        </div>
        <div className="flex min-w-0 flex-1 flex-wrap justify-end gap-x-4 gap-y-1.5">
          <ToggleRow checked={inputCacheEnabled} onChange={(value) => void toggle('input', value)}
            disabled={disabled || busy} label="图像预处理" hint="复用相同图像输入" />
          <ToggleRow checked={prefixCacheEnabled} onChange={(value) => void toggle('prefix', value)}
            disabled={disabled || busy} label="前缀 KV" hint="复用公共提示词" />
        </div>
      </div>
      {(message || error) && <span className={`mt-1.5 block w-full text-[10px] ${error ? 'text-lx-danger' : 'text-lx-muted'}`}
        role={error ? 'alert' : 'status'}>{error || message}</span>}
    </section>
  )
}
