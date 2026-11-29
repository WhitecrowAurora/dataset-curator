import { useEffect, useRef, useState } from 'react'
import type { ModelCatalog } from '../../lib/api'
import { setupError, type SetupDraft, type setupAcceleration } from '../../lib/setup'
import { preparationKey, prepareModels, type PreparationProgress } from './preparation'

export function useModelPreparation(draft: SetupDraft | null, beforeDownload: () => Promise<void>,
  onCatalog: (catalog: ModelCatalog) => void, token: string, acceleration: ReturnType<typeof setupAcceleration>) {
  const [progress, setProgress] = useState<PreparationProgress | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [warning, setWarning] = useState('')
  const [background, setBackground] = useState(false)
  const [completed, setCompleted] = useState('')
  const control = useRef<AbortController | null>(null)
  const key = draft ? preparationKey(draft) : ''
  useEffect(() => () => control.current?.abort(), [])
  const start = async () => {
    if (!draft || control.current) return
    const invalid = setupError(draft, 2)
    if (invalid) { setError(invalid); return }
    const controller = new AbortController()
    control.current = controller
    setRunning(true); setError(''); setWarning(''); setCompleted(''); setProgress({ stage: '准备开始', percent: 0, logs: [] })
    try {
      await beforeDownload()
      const result = await prepareModels(draft, token.trim(), controller.signal, setProgress, onCatalog,
        draft.installAcceleration ? acceleration : null, setBackground)
      setWarning(result)
      setCompleted(key)
    } catch (e) { setError(controller.signal.aborted ? '已停止后续准备。正在后台执行的依赖安装或 tokenizer 下载会继续完成。' : e instanceof Error ? e.message : String(e)) }
    finally { control.current = null; setRunning(false); setBackground(false) }
  }
  return { progress, running, error, warning, background, ready: Boolean(key && completed === key), start,
    cancel: () => control.current?.abort() }
}
