import { useEffect, useRef, useState } from 'react'
import { Download, LockKeyhole, RefreshCw, Settings2, X } from 'lucide-react'
import { json, type CenterExecution } from '../../lib/api'

type Field = 'model' | 'precision' | 'repo'
type Row = Record<Field, string> & { role: string; locks: Field[]; required_model: string; required_precision: string; current_model: string }
type Choice = { repo: string; precisions: string[]; ready: string[]; projection: string; tag: boolean }
type Weight = { model: string; precision: string }
type Preview = { signature: string; previous_signature: string; rows: Row[]; choices: Record<string, Choice>; repo: string; repos: string[]; package: string;
  source: string; engine: string; required_engine: string; legacy: boolean; zh_ratio: number | null; assets?: Weight[] }
type Job = { status: string; message: string; signature?: string; detail?: string; progress?: number; changed?: Partial<CenterExecution> }
const path = '/api/center/task-setup'
const titles: Record<string,string> = { tag: 'TAG 分类', nl: 'NL 描述', zh: '中文描述', en: '英文描述' }
const fields = { model: '模型', precision: '精度', repo: 'Hugging Face 模型仓库 ID' }
const post = <T,>(suffix: string, body: object) => json<T>(path + suffix, { method: 'POST', body: JSON.stringify(body) })

export function TaskSetup({ running, onApplied, open, onOpen, onClose }: { running: boolean; onApplied: (v: Partial<CenterExecution>) => void;
  open: boolean; onOpen: () => void; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [plan, setPlan] = useState<Preview | null>(null)
  const [weights, setWeights] = useState<Weight[]>([])
  const [engine, setEngine] = useState('')
  const [accel, setAccel] = useState(true)
  const [job, setJob] = useState<Job | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const handled = useRef<Job | null>(null)
  const selected = useRef('')
  const applied = useRef(onApplied)
  applied.current = onApplied

  async function load(repo = '') {
    const id = ++generation.current
    setPending(true)
    setError('')
    try {
      const p = await json<Preview>(path + '?repo=' + encodeURIComponent(repo))
      if (id !== generation.current) return
      setPlan(p); setWeights(p.assets ?? []); setEngine(p.engine); selected.current = p.repo
    } catch (e) {
      if (id === generation.current) { setError(String(e)); setPlan(null) }
    } finally { if (id === generation.current) setPending(false) }
  }
  useEffect(() => {
    if (!open) { dialog.current?.close(); return }
    setAccel(true)
    dialog.current?.showModal()
    void load()
    return () => { generation.current++ }
  }, [open])
  const working = job?.status === 'running'
  useEffect(() => {
    if (!open && !working) return
    let live = true
    let timer: number
    async function poll() {
      try {
        const next = await json<Job>(path + '/job')
        if (!live) return
        setJob(next)
        if (next.status === 'done' && handled.current?.status === 'running') {
          applied.current(next.changed ?? {})
          if (open) void load(selected.current)
        }
        handled.current = next
      } catch (e) { if (live) setError(String(e)) }
      if (live) timer = window.setTimeout(poll, 1100)
    }
    void poll()
    return () => { live = false; window.clearTimeout(timer) }
  }, [open, working])
  const disabled = running || working || pending
  const hasNl = plan?.rows.some(r => r.role !== 'tag')
  const update = (role: string, patch: Partial<Row>) =>
    setPlan(p => p && ({ ...p, rows: p.rows.map(r => r.role === role ? { ...r, ...patch } : r) }))
  async function unlock(row: Row, field: Field) {
    setPending(true); setError('')
    try {
      await post('/unlock', { signature: plan?.signature, role: row.role, field })
      update(row.role, { locks: row.locks.filter(k => k !== field) })
      applied.current({})
    } catch (e) { setError(String(e)) } finally { setPending(false) }
  }
  function lock(row: Row, field: Field) {
    if (!row.locks.includes(field)) return null
    const label = '解锁' + titles[row.role] + fields[field]
    return <button type="button" className="lx-btn-ghost-icon shrink-0" aria-label={label} title={label}
      disabled={disabled} onClick={() => void unlock(row, field)}><LockKeyhole size={14} /></button>
  }
  async function start() {
    if (!plan) return
    setPending(true); setError('')
    try {
      const required = new Set(plan.rows.filter(row => row.role !== 'tag').map(row => `${row.model}\0${row.precision}`))
      const assets = weights.filter(weight => !required.has(`${weight.model}\0${weight.precision}`))
      const next = await post<Job>('', { signature: plan.signature, repo: plan.repo, rows: plan.rows, weights: assets, engine, accel })
      handled.current = next; setJob(next)
    } catch (e) { setError(String(e)) } finally { setPending(false) }
  }
  return <>
    <button className="lx-btn-ghost inline-flex items-center gap-1.5" onClick={onOpen}><Settings2 size={15} />强制同步本次任务配置</button>
    <dialog ref={dialog} onCancel={onClose} onClose={onClose} aria-labelledby="task-setup-title"
      className="m-auto max-h-[88vh] w-[min(94vw,42rem)] overflow-auto rounded-lx border border-lx bg-lx-surface p-5 text-lx shadow-xl backdrop:bg-black/65">
      <header className="flex items-center justify-between gap-2">
        <h2 id="task-setup-title" className="text-lg font-semibold">任务快速配置助手</h2>
        <button className="lx-btn-ghost-icon" aria-label="关闭助手" onClick={onClose}><X size={16} /></button>
      </header>
      {pending && !plan && <p role="status" className="my-4 text-sm">正在读取中心任务要求…</p>}
      {plan && <div className="flex flex-col gap-3 py-3 text-sm">
        <label className="grid gap-1 text-xs">任务数据仓库
          <select className="lx-select" value={plan.repo} disabled={pending || working} onChange={e => void load(e.target.value)}>
            {plan.repos.map(repo => <option key={repo}>{repo}</option>)}</select>
        </label>
        <p className="break-all text-xs text-lx-muted">{plan.source}{plan.package && ' · ' + plan.package}
          {plan.zh_ratio !== null && ' · 中文比例 ' + Math.round(100 * plan.zh_ratio) + '%'}</p>
        {plan.legacy && <p className="text-xs text-lx-warning">此中心尚未提供领片前的语言策略，未指定的字段采用本机建议。</p>}
        {plan.rows.map(row => {
          const choice = plan.choices[row.model]
          return <section key={row.role} className="border-t border-lx pt-3">
            <h3 className="mb-2 font-semibold">{titles[row.role]}</h3>
            <div className="grid gap-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
              <label className="grid gap-1 text-xs">模型 · {row.required_model ? '中心要求' : '本机建议'}
                <span className="flex items-center gap-1"><select className="lx-select min-w-0 flex-1" value={row.model}
                  disabled={disabled || !!row.required_model || row.locks.includes('model')} onChange={e => {
                    const model = e.target.value, c = plan.choices[model]
                    update(row.role, { model, repo: row.locks.includes('repo') ? row.repo : c.repo,
                      precision: row.locks.includes('precision') || row.required_precision || c.precisions.includes(row.precision) ? row.precision : c.precisions[0] })
                  }}>
                  {Object.entries(plan.choices).filter(([,v]) => v.tag === (row.role === 'tag')).map(([k]) => <option key={k}>{k}</option>)}
                </select>{lock(row, 'model')}</span>
              </label>
              <label className="grid gap-1 text-xs">精度 · {row.required_precision ? '中心要求' : '本机选择'}
                <span className="flex items-center gap-1"><select className="lx-select min-w-0 flex-1" value={row.precision}
                  disabled={disabled || !!row.required_precision || row.locks.includes('precision')} onChange={e => update(row.role, { precision: e.target.value })}>
                  {[...new Set([row.precision, ...(row.role === 'tag' ? ['tf32','fp32','bf16','fp16'] : choice?.precisions ?? [])])].map(k =>
                    <option key={k} value={k}>{k.toUpperCase()}</option>)}
                </select>{lock(row, 'precision')}</span>
              </label>
              <label className="grid gap-1 text-xs sm:col-span-2">{fields.repo}
                <span className="flex items-center gap-1"><input className="lx-input min-w-0 flex-1 font-mono" value={row.repo} spellCheck={false}
                  disabled={disabled || row.locks.includes('repo') || row.role === 'tag'} onChange={e => update(row.role, {repo:e.target.value.trim()})} />
                  {lock(row, 'repo')}</span>
              </label>
            </div>
            <p className="mt-2 break-all text-xs text-lx-muted">当前模型 {row.current_model} · {
              row.repo === choice?.repo && choice.ready.includes(row.precision) ? '本地已有权重' : '配置时检查并准备权重'}
              {choice?.projection && ' · 视觉投影 ' + (row.repo === choice.repo ? choice.projection.split(/[\\/]/).pop() : '随所选仓库匹配')}</p>
          </section>
        })}
        {hasNl && <fieldset className="border-t border-lx pt-3">
          <legend className="mb-2 font-semibold">额外准备自然语言权重</legend>
          <p className="mb-3 text-xs text-lx-muted">可为多个模型选择多个量化等级并逐项下载、验证。当前任务仍使用上方语言行指定的模型。</p>
          <div className="flex flex-col gap-3">
            {Object.entries(plan.choices).filter(([, choice]) => !choice.tag).map(([model, choice]) => {
              const required = plan.rows.filter(row => row.role !== 'tag' && row.model === model)
              const selected = weights.filter(weight => weight.model === model)
              const checked = required.length > 0 || selected.length > 0
              return <section key={model} className="rounded-lx border border-lx p-3">
                <label className="flex items-center gap-2 text-xs">
                  <input type="checkbox" checked={checked} disabled={disabled || required.length > 0}
                    onChange={event => setWeights(current => event.target.checked
                      ? [...current, { model, precision: choice.precisions[0] }]
                      : current.filter(weight => weight.model !== model))} />
                  <span className="font-mono">{model}</span>
                  {required.length > 0 && <small className="text-lx-muted">当前任务模型</small>}
                </label>
                {checked && <div className="mt-3 flex flex-wrap gap-x-4 gap-y-2">
                  {choice.precisions.map(precision => {
                    const taskUses = required.some(row => row.precision === precision)
                    const prepared = selected.some(weight => weight.precision === precision)
                    return <label key={precision} className="flex items-center gap-1.5 text-xs">
                      <input type="checkbox" checked={taskUses || prepared} disabled={disabled || taskUses}
                        onChange={event => setWeights(current => event.target.checked
                          ? current.some(weight => weight.model === model && weight.precision === precision)
                            ? current : [...current, { model, precision }]
                          : current.filter(weight => weight.model !== model || weight.precision !== precision))} />
                      {precision.toUpperCase()}
                      {taskUses ? <small className="text-lx-muted">任务使用</small>
                        : choice.ready.includes(precision) && <small className="text-lx-muted">本地已就绪</small>}
                    </label>
                  })}
                </div>}
              </section>
            })}
          </div>
        </fieldset>}
        {hasNl && <div className="flex flex-wrap items-center gap-3 border-t border-lx pt-3">
          <label className="flex items-center gap-2 text-xs">推理引擎<select className="lx-select" value={engine}
            disabled={disabled || !!plan.required_engine} onChange={e => setEngine(e.target.value)}>
            <option value="llamacpp">llama.cpp</option><option value="native">native</option>
            {engine === 'vllm' && <option value="vllm">vLLM（本助手暂不支持）</option>}</select></label>
          {engine === 'native' && <label className="flex items-center gap-2 text-xs"><input type="checkbox" disabled={disabled}
            checked={accel} onChange={e => setAccel(e.target.checked)} />安装可选 CUDA 加速依赖</label>}
        </div>}
      </div>}
      {job?.message && (job.signature === plan?.signature || working) && <div className="my-2 text-sm" role="status">
        <p className="whitespace-pre-wrap break-words">{job.message}</p>
        {working && job.progress != null && <><progress className="w-full" max={100} value={job.progress} />
          <small className="break-all">{job.detail} · {job.progress.toFixed(1)}%</small></>}
      </div>}
      {error && <p role="alert" className="my-3 text-xs text-lx-warning">{error}</p>}
      {running && <p className="my-2 text-xs text-lx-warning">请退出托管并等待当前执行结束后应用配置。</p>}
      <footer className="mt-3 flex flex-wrap justify-end gap-2">
        {plan?.previous_signature && <button className="lx-btn-ghost" disabled={disabled} onClick={async () => {
          setPending(true)
          try {
            await post('/unlock', { signature: plan.previous_signature, field: 'all' })
            applied.current({}); await load(plan.repo)
          } catch (e) { setError(String(e)) } finally { setPending(false) }
        }}>解除已保存的任务锁定</button>}
        <button className="lx-btn-ghost" disabled={pending || working} onClick={() => void load(selected.current)}><RefreshCw size={14} />刷新要求</button>
        <button className="lx-btn-primary" disabled={!plan?.rows.length || disabled || (hasNl && engine === 'vllm')}
          onClick={() => void start()}><Download size={15} />{working ? '正在配置' : '一键配置'}</button>
      </footer>
    </dialog>
  </>
}
