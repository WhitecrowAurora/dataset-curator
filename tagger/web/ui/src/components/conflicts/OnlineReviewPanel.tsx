import { useEffect, useState } from 'react'
import { json } from '../../lib/api'
import { SectionPanel } from '../ui/launcher'
import { OnlineReviewSource } from './OnlineReviewSource'
import { OnlineReviewImage } from './OnlineReviewImage'
import { sourceLabels, type ReviewBatch, type ReviewSource, type SourceConfig } from './onlineReview'

type Connection = {id: string; can_configure: boolean; url: string}
const base = '/api/admin-review'
export function OnlineReviewPanel() {
  const [url, setUrl] = useState(''), [key, setKey] = useState(''), [connection, setConnection] = useState<Connection | null>(null)
  const [sources, setSources] = useState<ReviewSource[]>([]), [repo, setRepo] = useState(''), [packages, setPackages] = useState<{id: string}[]>([])
  const [pkg, setPkg] = useState(''), [size, setSize] = useState(10), [seed, setSeed] = useState(0)
  const [batch, setBatch] = useState<ReviewBatch | null>(null), [position, setPosition] = useState(0), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const source = sources.find(item => item.repo === repo)
  async function call<T>(operation: string, body: unknown = {}, active = connection) {
    if (!active) throw new Error('请先连接管理员 MCP')
    return json<T>(`${base}/${active.id}/${operation}`, {method: 'POST', body: JSON.stringify(body)})
  }
  async function act(fn: () => Promise<void>) {
    if (busy) return
    setBusy(true); setError('')
    try {await fn()} catch (error) {setError(String(error))} finally {setBusy(false)}
  }
  async function refresh(active = connection) {
    const result = await call<{repos: ReviewSource[]}>('sources', {}, active)
    setSources(result.repos)
    setRepo(old => result.repos.some(item => item.repo === old) ? old : result.repos.find(item => item.repo === 'MatchaCuratio/Anime-2024Dru768-8M')?.repo || result.repos[0]?.repo || '')
  }
  useEffect(() => {
    if (!connection || !repo) return
    let live = true
    setPackages([]); setPkg(''); setBatch(null)
    void call<{packages: {id: string}[]}>('packages', {repo}).then(result => {
      if (live) {setPackages(result.packages); setPkg(result.packages[0]?.id || '')}
    }).catch(error => {if (live) setError(String(error))})
    return () => {live = false}
  }, [connection?.id, repo])
  useEffect(() => {
    if (!connection || !source || !['queued', 'indexing'].includes(source.state)) return
    let live = true
    const timer = setInterval(() => {
      void call<{repos: ReviewSource[]}>('sources').then(result => {if (live) setSources(result.repos)}).catch(error => {if (live) setError(String(error))})
    }, 5000)
    return () => {live = false; clearInterval(timer)}
  }, [connection?.id, source?.state])
  async function save(config: SourceConfig) {
    await act(async () => {setBatch(null); await call('configure', {repo, config}); await refresh()})
  }
  return <SectionPanel title="在线图片质量抽查 · 管理员 MCP">
    <p className="mb-3 text-xs text-lx-muted">连接网页「AI 接口」签发的管理员 MCP 密钥，读取中心当前结果及母图。密钥仅在本次本地服务内存中保存；成员密钥不能使用。抽查不会启动模型或改写结果。</p>
    {!connection ? <form onSubmit={event => {event.preventDefault(); void act(async () => {
      const active = await json<Connection>(base + '/connect', {method: 'POST', body: JSON.stringify({url, key})})
      setConnection(active); setKey(''); await refresh(active)
    })}}>
      <div className="grid gap-3 sm:grid-cols-2"><label className="text-xs text-lx-muted">管理员 MCP 地址<input className="lx-input mt-1" required value={url} onChange={event => setUrl(event.target.value)} placeholder="https://调度中心/mcp"/></label>
        <label className="text-xs text-lx-muted">管理员 MCP 密钥<input className="lx-input mt-1" type="password" autoComplete="off" required value={key} onChange={event => setKey(event.target.value)} placeholder="lxm_…"/></label></div>
      <button className="lx-btn-primary my-3" disabled={busy} type="submit">{busy ? '正在连接…' : '连接管理员 MCP'}</button>
    </form> : <>
      <div className="mb-3 flex flex-wrap items-center gap-3"><span className="text-xs text-lx-muted">{connection.url} · {connection.can_configure ? '查询及操作' : '仅查询'}</span>
        <button className="lx-btn-ghost" disabled={busy} onClick={() => void act(async () => {await call('disconnect'); setConnection(null); setSources([]); setRepo(''); setBatch(null)})}>断开并清除密钥</button></div>
      <label className="block text-xs text-lx-muted">打标仓库<select className="lx-input mt-1" disabled={busy} value={repo} onChange={event => {setBatch(null); setRepo(event.target.value)}}>{sources.map(source => <option key={source.repo} value={source.repo}>{source.repo}</option>)}</select></label>
      {source && <><p role="status" className="my-3 text-xs text-lx-muted">{sourceLabels[source.state] || source.state} · 已索引 {source.rows.toLocaleString()} 条{source.config.manifest_bytes ? ` · ${(100 * source.scanned / source.config.manifest_bytes).toFixed(1)}%` : ''} · 重复 ID 记录 {source.duplicates}{source.error ? ` · ${source.error}` : ''}</p>
        <OnlineReviewSource source={source} disabled={busy || !connection.can_configure} save={save}/></>}
      <form onSubmit={event => {event.preventDefault(); void act(async () => {setBatch(null); const result = await call<ReviewBatch>('sample', {repo, package: pkg, sample_size: size, seed}); setBatch(result); setPosition(0)})}}>
        <div className="grid gap-3 sm:grid-cols-3"><label className="text-xs text-lx-muted">已回传分片<select className="lx-input mt-1" disabled={busy} value={pkg} onChange={event => {setPkg(event.target.value); setBatch(null)}}>{packages.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}</select></label>
          <label className="text-xs text-lx-muted">抽样数量<input className="lx-input mt-1" type="number" required min={1} max={30} value={size} onChange={event => setSize(event.target.valueAsNumber)}/></label>
          <label className="text-xs text-lx-muted">随机种子<input className="lx-input mt-1" type="number" required min={0} max={2147483647} value={seed} onChange={event => setSeed(event.target.valueAsNumber)}/></label></div>
        <div className="my-3 flex flex-wrap gap-2"><button className="lx-btn-primary" type="submit" disabled={busy || source?.state !== 'ready' || !pkg}>{busy ? '处理中…' : '随机抽查'}</button><button className="lx-btn-ghost" type="button" disabled={busy} onClick={() => void act(() => refresh())}>刷新来源状态</button></div>
      </form>
      {batch && <><p className="text-xs text-lx-muted">全片 {batch.population} 张 · 抽取 {batch.samples.length} 张 · 母图匹配 {batch.matched} 张 · 缺图 {batch.samples.length - batch.matched} 张</p>
        {!!batch.samples.length && <><div className="mt-4 flex items-center gap-3"><button className="lx-btn-ghost" disabled={position === 0} onClick={() => setPosition(position - 1)}>上一张</button><span className="text-xs">{position + 1} / {batch.samples.length}</span><button className="lx-btn-ghost" disabled={position + 1 >= batch.samples.length} onClick={() => setPosition(position + 1)}>下一张</button></div><OnlineReviewImage sid={connection.id} batch={batch} position={position}/></>}
      </>}
      <p className="mt-4 text-xs text-lx-muted">按当前分片全部预期图片均匀抽样，缺图不补抽。母图可能与打标用 768 图片的编码、尺寸不同。</p>
    </>}
    {error && <p role="alert" className="mt-3 text-xs text-lx-warning">{error}</p>}
  </SectionPanel>
}
