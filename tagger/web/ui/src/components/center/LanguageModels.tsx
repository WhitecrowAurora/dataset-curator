import type { CenterExecution, CenterOptions } from '../../lib/api'
import { SettingRow } from '../ui/launcher'

const MODELS = {
  'qwen3vl-8b': 'Qwen3-VL 8B（审查版）',
  'torii-gate-0.5': 'Torii Gate 0.5',
  'qwen3vl-8b-abliterated': 'Qwen3-VL 8B（非审查版）',
}

export function LanguageModels({ value, onChange, catalog, disabled, setupFields = [] }: {
  value: CenterExecution; onChange: (value: CenterExecution) => void
  catalog: CenterOptions | null; disabled: boolean; setupFields?: string[]
}) {
  const readiness = (key: string) => {
    const model = catalog?.nl_models.find((item) => item.key === key)
    if (!model) return ''
    const gguf = model.gguf_ready
    const ready = Array.isArray(gguf) ? gguf.length > 0 : gguf === true
    return ready ? ' · 已就绪' : ' · 待准备权重'
  }
  return <>
    {(['zh', 'en'] as const).map((language) => {
      const field = language === 'zh' ? 'nl_zh_model' : 'nl_en_model'
      const label = language === 'zh' ? '中文 NL 模型' : '英文 NL 模型'
      const concurrency = language === 'zh' ? 'nl_zh_concurrency' : 'nl_en_concurrency'
      const concurrencyLabel = language === 'zh' ? '中文 NL 并发' : '英文 NL 并发'
      const keys = language === 'zh'
        ? ['qwen3vl-8b-abliterated'] as const
        : Object.keys(MODELS) as (keyof typeof MODELS)[]
      return <div key={language} className="space-y-2">
        <SettingRow label={label}>
          <select className="lx-select text-xs" value={value[field] ?? ''} disabled={disabled || setupFields.includes(field)}
            aria-label={label} onChange={(event) => onChange({ ...value, [field]: event.target.value })}>
            <option value="">跟随中心下发</option>
            {language === 'zh' && value.nl_zh_model === 'qwen3vl-8b' && <option value="qwen3vl-8b">
              {MODELS['qwen3vl-8b']}（仅兼容旧任务）{readiness('qwen3vl-8b')}
            </option>}
            {keys.map((key) => <option key={key} value={key}>{MODELS[key]}{readiness(key)}</option>)}
          </select>
        </SettingRow>
        <SettingRow label={concurrencyLabel} help={value.nl_engine === 'native'
          ? '0 表示按本机资源自动探测。中英文分别记住档位，跨分片复用；填写数字可固定并发。'
          : '0 表示自动；可针对两种模型分别设置，并发越高越占显存。'}>
          <input className="lx-input text-xs" type="number" min={0}
            max={value.nl_engine === 'native' ? 256 : 64} step={1}
            value={value[concurrency] || ''} placeholder="自动"
            disabled={disabled} aria-label={concurrencyLabel}
            onChange={(event) => onChange({ ...value, [concurrency]: Math.max(0, Math.min(
              value.nl_engine === 'native' ? 256 : 64, Number(event.target.value) || 0)) })} />
        </SettingRow>
      </div>
    })}
    <p className="text-xs text-lx-dim">每片按下发比例分组选图，先完成英文再完成中文，各阶段只载入对应模型。支持 llama.cpp 或 native，并使用本机已准备的 GGUF 权重。并发分别按对应模型设置，固定模型时只领取匹配的语言任务。</p>
    {catalog?.engine_status?.[value.nl_engine]?.available === false && <p className="text-xs text-lx-warning">
      当前 NL 引擎尚不可用：{catalog.engine_status[value.nl_engine].reason}
    </p>}
    {value.nl_engine === 'vllm' && <p className="text-xs text-lx-warning">中英文自动切换请选择 llama.cpp 或 native。</p>}
  </>
}
