import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api, type CenterLeaderboard } from '../../lib/api'
import { ErrorBox } from '../ui/controls'
import { SectionPanel } from '../ui/launcher'

const POLL_INTERVAL_MS = 30_000
const rateFormat = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 3 })
const countFormat = new Intl.NumberFormat()
const percentFormat = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 })
const formatPercent = (value: number | null | undefined) => value == null ? '—' : percentFormat.format(value)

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

  useEffect(() => {
    if (!active || !userId) return
    let lastRefreshAt = 0
    const refreshWhenVisible = () => {
      if (document.visibilityState !== 'visible') return
      const now = Date.now()
      if (now - lastRefreshAt < 1000) return
      lastRefreshAt = now
      setRefresh((value) => value + 1)
    }
    window.addEventListener('focus', refreshWhenVisible)
    document.addEventListener('visibilitychange', refreshWhenVisible)
    return () => {
      window.removeEventListener('focus', refreshWhenVisible)
      document.removeEventListener('visibilitychange', refreshWhenVisible)
    }
  }, [active, userId])

  const selected = data?.repositories.find((item) => item.repo === repo) ?? data?.repositories[0]
  const tagStats = data?.tag_language_stats
  const tagLanguageText = !tagStats ? '当前调度中心版本未提供' : tagStats.status === 'disabled' ? '暂无（未启用 TAG）'
    : tagStats.denominator ? `中文 ${formatPercent(tagStats.ratios.zh)} · 英文 ${formatPercent(tagStats.ratios.en)}`
      : tagStats.status === 'calculating' ? '统计中' : tagStats.status === 'no_data' ? '暂无' : '暂不可用'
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
      <div className="mb-3 rounded-lx-sm border border-lx bg-lx-surface-raised px-3 py-2">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-xs">
          <span className="text-lx-muted">调度中心 TAG 中英文比例</span>
          <span className="font-medium tabular-nums">{tagLanguageText}</span>
        </div>
        {tagStats && tagStats.status !== 'disabled' && tagStats.denominator > 0 && <>
          <p className="mt-1 text-[11px] text-lx-muted">
            已覆盖 {countFormat.format(tagStats.denominator)} 张图：混合 {countFormat.format(tagStats.counts.mixed)} · 其他 {countFormat.format(tagStats.counts.other)} · 未知 {countFormat.format(tagStats.counts.unknown)}
          </p>
          {(tagStats.coverage.pending > 0 || tagStats.coverage.errors > 0) && <p className="mt-1 text-[11px] text-lx-muted">
            {tagStats.coverage.pending > 0 && `后台正在统计 ${countFormat.format(tagStats.coverage.cached)}/${countFormat.format(tagStats.coverage.snapshots)} 个分片`}
            {tagStats.coverage.pending > 0 && tagStats.coverage.errors > 0 && ' · '}
            {tagStats.coverage.errors > 0 && `${countFormat.format(tagStats.coverage.errors)} 个分片统计失败`}
          </p>}
        </>}
      </div>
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
