import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api, type CenterLeaderboard } from '../../lib/api'
import { ErrorBox } from '../ui/controls'
import { SectionPanel } from '../ui/launcher'

const POLL_INTERVAL_MS = 30_000
const rateFormat = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 3 })

export function RepositoryLeaderboard({ active, userId }: { active: boolean; userId?: string }) {
  const [data, setData] = useState<CenterLeaderboard | null>(null)
  const [repo, setRepo] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!active || !userId) return
    const controller = new AbortController()
    let timer: number | undefined
    async function load() {
      setLoading(true)
      try {
        const result = await api.centerLeaderboard(controller.signal)
        if (!controller.signal.aborted) {
          setData(result)
          setError('')
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err))
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false)
          timer = window.setTimeout(load, POLL_INTERVAL_MS)
        }
      }
    }
    void load()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [active, userId, refresh])

  const selected = data?.repositories.find((item) => item.repo === repo) ?? data?.repositories[0]
  return <SectionPanel title="仓库打标排行榜" trailing={
    <button className="lx-btn-ghost" type="button" title="刷新排行" aria-label="刷新排行"
      disabled={!userId || loading} onClick={() => setRefresh((value) => value + 1)}>
      <RefreshCw size={14} className={loading ? 'animate-spin' : undefined} aria-hidden="true" />
    </button>
  }>
    {!userId && <p className="text-xs text-lx-muted">连接调度中心后可查看仓库排行。</p>}
    {loading && !data && !error && <p role="status" className="text-xs text-lx-muted">正在读取排行…</p>}
    {error && <ErrorBox error={error} />}
    {data && !selected && <p className="text-xs text-lx-muted">暂无可查看的仓库。</p>}
    {selected && <>
      <label className="mb-3 flex flex-wrap items-center gap-2 text-xs text-lx-muted">
        仓库
        <select className="lx-select min-w-0 max-w-full text-xs" value={selected.repo}
          onChange={(event) => setRepo(event.target.value)}>
          {data?.repositories.map((item) => <option key={item.repo}>{item.repo}</option>)}
        </select>
      </label>
      <p className="mb-2 text-xs text-lx-muted">按中心已确认的分项统计，同一 ID 的同一包只计一次。</p>
      {selected.entries.length === 0 ? <p className="py-4 text-xs text-lx-muted">该仓库暂无已确认的打标记录。</p> :
        <div className="max-h-96 overflow-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="sticky top-0 bg-lx-surface-raised text-lx-muted">
              <tr>
                <th scope="col" className="w-16 px-3 py-2 font-medium">名次</th>
                <th scope="col" className="px-3 py-2 font-medium">用户 ID</th>
                <th scope="col" className="w-28 px-3 py-2 text-right font-medium">完成包数</th>
                <th scope="col" className="w-28 whitespace-nowrap px-3 py-2 text-right font-medium">当前速度</th>
              </tr>
            </thead>
            <tbody>
              {selected.entries.map((entry, index) => <tr key={entry.user_id}
                className={`border-b border-lx ${entry.user_id === userId ? 'bg-lx-surface-raised' : ''}`}>
                <td className="px-3 py-2 tabular-nums text-lx-muted">{index + 1}</td>
                <td className="break-all px-3 py-2">{entry.user_id}
                  {entry.user_id === userId && <span className="ml-2 text-lx-muted">（我）</span>}
                </td>
                <td className="px-3 py-2 text-right font-medium tabular-nums">{entry.packages.toLocaleString()}</td>
                <td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">
                  {!error && entry.rate_per_s != null
                    ? <>{rateFormat.format(entry.rate_per_s)} <span className="text-lx-muted">张/秒</span></>
                    : <span className="text-lx-muted" aria-label="暂无速度数据">—</span>}
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>}
    </>}
  </SectionPanel>
}
