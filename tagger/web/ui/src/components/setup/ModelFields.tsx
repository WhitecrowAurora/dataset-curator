import { CheckCircle2 } from 'lucide-react'
import { ChoiceGrid } from '../ui/controls'
import { Field } from './SetupFields'
import { PRECISION_LABELS, setupFieldErrors, type SetupData, type SetupDraft } from '../../lib/setup'
import { TORII_MODEL, enginePrecisions, supportsMxfp8Device } from '../../lib/nlEngines'

export function ModelFields({ data, value: d, onChange }: {
  data: SetupData; value: SetupDraft; onChange: (value: SetupDraft) => void;
}) {
  const errors = setupFieldErrors(d, 2)
  const localNl = d.mode !== 'tag' && d.engine !== 'existing'
  const model = data.catalog.vlm.find((m) => m.key === d.model)
  const modelHasMxfp8 = Boolean(data.options.nl_models.find((item) => item.key === d.model)?.mxfp8_ready)
  const mxfp8HardwareReady = supportsMxfp8Device(d.nlDevice, data.options.devices)
  const mxfp8Available = modelHasMxfp8 && mxfp8HardwareReady
  const mxfp8DisabledReason = !mxfp8HardwareReady
    ? 'MXFP8 仅对 SM120（RTX 50 系）显卡开放。'
    : '当前模型没有已准备的 MXFP8 1×32 checkpoint。'
  const torii = d.model === TORII_MODEL
  const models = d.engine !== 'vllm' && data.catalog.torii
    ? [...data.catalog.vlm, data.catalog.torii] : data.catalog.vlm
  const precisions = torii ? ['q6'] : d.engine === 'native'
    ? enginePrecisions(d.engine).filter((p) => p !== 'q5' || model?.gguf_ready?.includes(p))
    : d.engine === 'vllm' ? enginePrecisions(d.engine)
    : model?.gguf_ready?.includes('q8') ? ['f16', 'q4', 'q6', 'q8'] : ['f16', 'q4', 'q6']
  return <div className="space-y-5">
    {localNl && <Field label="自然语言权重" error={errors.model}>
      <div role="radiogroup" aria-label="自然语言权重" aria-invalid={Boolean(errors.model)} className="grid gap-2 sm:grid-cols-2">
        {models.map((m) => <button key={m.key} type="button" role="radio" aria-checked={d.model === m.key}
          onClick={() => onChange({ ...d, model: m.key,
            precision: m.key === TORII_MODEL || (d.precision === 'mxfp8'
              && !data.options.nl_models.some((item) => item.key === m.key && item.mxfp8_ready)) ? 'q6' : d.precision,
            backend: m.key === TORII_MODEL && d.mode === 'both' && d.backend === 'none'
              ? data.catalog.tag.find((tag) => tag.backend === 'pixai')?.backend ?? data.catalog.tag[0]?.backend ?? 'none' : d.backend })}
          className={`min-w-0 rounded-lx-sm border p-3 text-left ${d.model === m.key
            ? 'border-lx-accent bg-lx-accent-subtle' : 'border-lx bg-lx-surface-raised hover:border-lx-accent/50'}`}>
          <span className="flex items-center gap-2 text-sm text-lx"><span className="min-w-0 flex-1 break-all">{m.key}</span>
            {d.model === m.key && <CheckCircle2 size={15} className="shrink-0 text-lx-accent" />}</span>
        </button>)}
      </div>
    </Field>}
    {d.mode !== 'nl' && <Field label="TAG 模型" error={errors.backend}>
      <ChoiceGrid options={[...data.catalog.tag.map((m) => m.backend), ...(d.mode === 'both' && !(localNl && torii) ? ['none'] : [])]}
        value={d.backend} ariaLabel="TAG 模型" onChange={(backend) => onChange({ ...d, backend })}
        renderLabel={(v) => v === 'none' ? 'NL' : v === 'pixai' ? 'PixAI' : v} />
    </Field>}
    {localNl && <Field label="自然语言权重量化" hint={(torii ? data.catalog.torii?.note : model?.note) || undefined}>
      <ChoiceGrid options={precisions}
        value={d.precision} ariaLabel="自然语言权重量化" onChange={(precision) => onChange({ ...d, precision })}
        className="grid-cols-2" renderLabel={(v) => PRECISION_LABELS[v] ?? v}
        optionDisabled={(v) => v === 'mxfp8' && !mxfp8Available}
        optionDisabledTitle={(v) => v === 'mxfp8' ? mxfp8DisabledReason : undefined} />
      {d.engine === 'native' && !mxfp8Available && <p className="mt-2 text-xs text-lx-dim">
        {mxfp8DisabledReason}
      </p>}
    </Field>}
    {d.mode !== 'nl' && d.backend !== 'none' && <Field label="TAG 计算精度">
      <ChoiceGrid options={['bf16', 'tf32', 'fp32', 'fp16']} value={d.tagPrecision} ariaLabel="TAG 计算精度"
        onChange={(tagPrecision) => onChange({ ...d, tagPrecision })} className="grid-cols-4" renderLabel={(v) => v.toUpperCase()} />
    </Field>}
    {d.engine === 'existing' && d.mode !== 'tag' && <p className="text-xs text-lx-muted">已有服务负责 NL 权重与量化；开始只准备本机需要的 TAG 模型。</p>}
  </div>
}

export function SetupDevices({ data, value: d, onChange }: {
  data: SetupData; value: SetupDraft; onChange: (value: SetupDraft) => void;
}) {
  const device = (key: 'tagDevice' | 'nlDevice', label: string) => <Field label={label}>
    <select className="lx-select" aria-label={label} value={d[key]} onChange={(e) => {
      const selected = e.target.value
      const compatible = supportsMxfp8Device(selected, data.options.devices)
        && data.options.nl_models.some((model) => model.key === d.model && model.mxfp8_ready)
      onChange({ ...d, [key]: selected,
        ...(key === 'nlDevice' && d.precision === 'mxfp8' && !compatible ? { precision: 'q6' } : {}) })
    }}>
      <option value="auto">自动</option>
      {data.options.devices.map((v) => <option key={v.value} value={v.value}>{v.name} · {v.vram_gb} GB</option>)}
      {(key === 'tagDevice' || d.engine !== 'vllm') && <option value="cpu">CPU</option>}
    </select>
  </Field>
  return <div className="mt-6 space-y-3 border-t border-lx pt-5">
    <h3 className="text-sm font-medium text-lx">计算设备</h3>
    <div className="grid gap-4 sm:grid-cols-2">
      {d.mode !== 'nl' && d.backend !== 'none' && device('tagDevice', 'TAG 计算设备')}
      {d.mode !== 'tag' && d.engine !== 'existing' && device('nlDevice', 'NL 计算设备')}
    </div>
    <p className="text-xs leading-relaxed text-lx-muted">默认优先 GPU。llama.cpp 会先减少并发与显存占用，仍无法启动时才回退 CPU；vLLM 需要 CUDA。</p>
  </div>
}
