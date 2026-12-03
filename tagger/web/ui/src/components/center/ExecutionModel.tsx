import type { CenterState } from '../../lib/api'

export function ExecutionModel({ state, unavailable }: {
  state: CenterState | null; unavailable: boolean
}) {
  const p = state?.running ? state.progress : undefined
  const runtime = state?.runtime
  const processing = Boolean(p?.package && !p.finished && ['tag', 'nl', 'both'].includes(p.phase ?? '')
    && (!state?.delivery || state.delivery.status === 'processing'))
  const models: { label: string; name: string }[] = []
  if (processing && state) {
    const tag = runtime?.resolved.tag_backend ?? state.config.tag_backend
    if ((p?.phase === 'tag' || p?.phase === 'both') && tag && tag !== 'none') {
      models.push({ label: 'TAG', name: tag })
    }
    if (p?.phase === 'nl' || p?.phase === 'both' || tag === 'none') {
      const source = runtime?.resolved.inference_source ?? state.config.inference_source
      const fallback = source === 'existing' ? runtime?.resolved.served_name || state.config.served_name
        : runtime?.resolved.nl_model || state.config.nl_model
      const model = p?.nl_model || (p?.nl_language ? '' : fallback)
      if (model) models.push({ label: p?.phase === 'tag' ? 'TAG' : p?.phase === 'both' && tag === 'none'
        ? 'TAG + NL' : p?.nl_language === 'zh' ? '中文 NL' : p?.nl_language === 'en' ? '英文 NL' : 'NL', name: model })
    }
  }
  const hasProgress = (p?.stage_done ?? p?.done ?? 0) > 0
  const status = unavailable ? '状态待更新' : !state ? '正在读取'
    : runtime?.preparing ? '准备中' : !state.running ? '未运行'
      : state.delivery?.status === 'waiting_model' ? '等待模型就绪'
        : !processing ? '暂无运行模型'
          : (p?.updated_ago_s ?? 0) >= 120 ? '进度待更新'
            : hasProgress ? '运行中' : '准备中'
  return <div className="center-monitor-model" role="status" aria-label="当前运行模型">
    <div className="center-monitor-model-heading">
      <span>当前运行模型</span>
      {models.length > 0 && <small>{status}</small>}
    </div>
    {models.length > 0 ? models.map(model => <div className="center-monitor-model-row" key={model.label}>
      <span>{model.label}</span><strong>{model.name}</strong>
    </div>) : <span className="center-monitor-model-empty">{status}</span>}
  </div>
}
