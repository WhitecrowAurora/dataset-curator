import { ChevronDown, Layers3, PlugZap } from 'lucide-react'
import type { CenterState } from '../../lib/api'
import { centerConnection, connectionTextColor } from './connectionStatus'

export function CenterOverview({ state }: { state: CenterState | null }) {
  if (!state) return null
  const { board, identity, runtime } = state
  const leases = board?.leases ?? []
  const pool = board?.ok || board?.stale ? board.parts : undefined
  const hasPool = pool && ['remaining', 'total', 'done', 'missing_nl', 'missing_tag'].every(key =>
    typeof pool[key as keyof typeof pool] === 'number')
  const managed = runtime.managed
  const connection = centerConnection(state)
  const results = managed?.results.slice(-3) ?? []
  return <div className="rounded-lx border border-lx bg-lx-surface text-xs">
    <details className="group">
      <summary className="flex cursor-pointer list-none flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 text-lx-muted [&::-webkit-details-marker]:hidden">
        <span className="flex items-center gap-2"><PlugZap size={13} aria-hidden="true" />
          <span className={connectionTextColor(connection?.tone || 'neutral')}>{connection?.label}</span>
        </span>
        <span>{board?.stale ? '上次租约' : '持有租约'} <b className="ml-1 font-mono font-medium text-lx">{board?.ok || board?.stale ? leases.length : '—'}</b></span>
        {board?.stale && <span className="text-lx-warning">同步延迟 · 显示 {Math.floor(board.last_updated_ago ?? 0)} 秒前的记录</span>}
        {hasPool && <span className="flex items-center gap-2"><Layers3 size={13} aria-hidden="true" />
          全池剩余 <b className="font-mono font-medium text-lx">{pool.remaining}</b><span className="text-lx-dim">/ {pool.total} 片</span>
        </span>}
        {hasPool && <span>TAG 剩余 <b className="font-mono font-medium text-lx">{pool.missing_tag}</b> 片</span>}
        {hasPool && <span>NL 剩余 <b className="font-mono font-medium text-lx">{pool.missing_nl}</b> 片</span>}
        <span className="ml-auto flex items-center gap-2 text-[10px]">连接与全池详情<ChevronDown size={12} className="transition-transform group-open:rotate-180" aria-hidden="true" /></span>
      </summary>
      <div className="grid gap-3 border-t border-lx px-4 py-3 text-[11px] leading-relaxed text-lx-muted sm:grid-cols-2">
        <div className="space-y-1">
          <p className="break-all">中心地址：{identity.server || '尚未配置'}</p>
          {board?.reason && <p>分片列表暂未更新：{board.reason}</p>}
          <p>租约：执行 {leases.filter(l => l.kind === 'active').length} · 预取 {leases.filter(l => l.kind === 'prelock').length}</p>
          {hasPool && <p>全池已完成 {pool.done} 片；TAG / NL 按缺少对应结果的分片计数，同一片可同时计入两项。</p>}
          <p>上次退出码：{state.last_rc ?? '—'}{state.last_rc === 0 ? ' · 正常结束' : ''}</p>
        </div>
        <div className="space-y-1">
          {managed && <p>托管连接：{managed.connection?.label || connection?.label}</p>}
          {results.map(r => <p key={r.id}>指令 {r.seq}：{({ accepted: '准备执行', applied: '已执行', failed: '失败', canceled: '已取消' } as Record<string, string>)[r.status] ?? r.status}</p>)}
        </div>
      </div>
    </details>
    {results.some(r => r.error) && <div className="space-y-1 border-t border-lx px-4 py-3 text-xs text-lx-warning">
      {results.filter(r => r.error).map(r => <p className="break-words" key={r.id}>指令 {r.seq}：{r.error}</p>)}
    </div>}
  </div>
}
