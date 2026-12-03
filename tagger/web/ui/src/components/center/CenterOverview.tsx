import { AlertTriangle, ChevronDown, PlugZap } from 'lucide-react'
import type { CenterState } from '../../lib/api'
import { centerConnection, connectionTextColor } from './connectionStatus'

function SummaryMetric({ label, value, detail }: { label: string; value: string | number; detail?: string }) {
  return <div className="min-w-0 rounded-lx-sm border border-lx bg-lx-surface-raised px-3 py-2.5">
    <div className="text-[10px] text-lx-muted">{label}</div>
    <div className="mt-1 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
      <strong className="font-mono text-base font-medium tabular-nums text-lx">{value}</strong>
      {detail && <span className="text-[10px] text-lx-dim">{detail}</span>}
    </div>
  </div>
}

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
  const activeLeases = leases.filter(l => l.kind === 'active').length
  const prefetchLeases = leases.filter(l => l.kind === 'prelock').length
  const issues: { label: string; message: string }[] = [
    { label: '调度中心连接', message: connection && ['error', 'unsupported', 'unavailable'].includes(connection.status)
      ? connection.error || connection.label : '' },
    { label: '客户端运行', message: runtime.error || (runtime.status === 'failed' ? runtime.message : '') },
    { label: '分片回传', message: state.delivery?.error ?? '' },
    { label: '客户端收尾', message: state.release?.error ?? '' },
    ...results.filter(r => r.error).map(r => ({ label: `指令 ${r.seq}`, message: r.error })),
  ].filter(item => item.message.trim()).filter((item, index, all) =>
    all.findIndex(other => other.message === item.message) === index)
  if (state.last_rc != null && state.last_rc !== 0) {
    issues.push({ label: '上次执行', message: `客户端上次退出码为 ${state.last_rc}。` })
  }

  return <div className="rounded-lx border border-lx bg-lx-surface text-xs">
    <details className="group">
      <summary className="grid cursor-pointer list-none gap-3.5 px-4 py-4 text-lx-muted sm:px-5 [&::-webkit-details-marker]:hidden">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <span className="inline-flex items-center gap-2 rounded-lx-sm border border-lx px-2.5 py-1.5">
              <PlugZap size={13} aria-hidden="true" />
              <span className={connectionTextColor(connection?.tone || 'neutral')}>{connection?.label}</span>
            </span>
            <span className="text-[11px]">{board?.stale ? '显示上次租约' : '当前租约'}</span>
          </div>
          <span className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-lx-secondary">
            <span className="group-open:hidden">查看连接详情</span>
            <span className="hidden group-open:inline">收起详情</span>
            <ChevronDown size={14} className="transition-transform group-open:rotate-180" aria-hidden="true" />
          </span>
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <SummaryMetric label="持有租约" value={board?.ok || board?.stale ? leases.length : '—'}
            detail={board?.ok || board?.stale ? `执行 ${activeLeases} · 预取 ${prefetchLeases}` : undefined} />
          {hasPool && <SummaryMetric label="全池剩余" value={pool.remaining} detail={`/ ${pool.total} 片`} />}
          {hasPool && <SummaryMetric label="TAG 剩余" value={pool.missing_tag} detail="片待处理" />}
          {hasPool && <SummaryMetric label="NL 剩余" value={pool.missing_nl} detail="片待处理" />}
        </div>
        {board?.stale && <div className="flex items-start gap-2 rounded-lx-sm border border-lx-warning/40 bg-lx-warning-subtle px-3 py-2 text-[11px] leading-relaxed text-lx-warning">
          同步延迟：目前显示 {Math.floor(board.last_updated_ago ?? 0)} 秒前的分片记录。
        </div>}
      </summary>
      <div className="grid gap-3 border-t border-lx px-4 py-4 sm:grid-cols-2 sm:px-5">
        <section className="min-w-0 rounded-lx-sm border border-lx p-3.5">
          <h3 className="mb-3 text-[11px] font-semibold text-lx-secondary">连接信息</h3>
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2 text-[11px] leading-relaxed text-lx-muted">
            <dt>中心地址</dt><dd className="m-0 break-all text-lx">{identity.server || '尚未配置'}</dd>
            {state.transport && <><dt>当前线路</dt><dd className="m-0 break-all text-lx">
              {state.transport.label} · {state.transport.url}
            </dd></>}
            <dt>连接状态</dt><dd className="m-0 text-lx">{connection?.label || '未知'}</dd>
            {managed && <><dt>托管连接</dt><dd className="m-0 text-lx">{managed.connection?.label || connection?.label || '未知'}</dd></>}
            <dt>租约分布</dt><dd className="m-0 text-lx">执行 {activeLeases} · 预取 {prefetchLeases}</dd>
          </dl>
          {board?.reason && <p className="mt-3 rounded-lx-sm bg-lx-warning-subtle px-2.5 py-2 text-[11px] leading-relaxed text-lx-warning">
            分片清单：{board.reason}
          </p>}
        </section>
        <section className="min-w-0 rounded-lx-sm border border-lx p-3.5">
          <h3 className="mb-3 text-[11px] font-semibold text-lx-secondary">全池进度</h3>
          <div className={`grid gap-2 ${hasPool ? 'grid-cols-2' : 'grid-cols-1'}`}>
            {hasPool && <div className="rounded-lx-sm bg-lx-surface-raised px-3 py-2">
              <div className="text-[10px] text-lx-muted">已完成</div>
              <div className="mt-1 font-mono text-sm tabular-nums text-lx">{pool.done} / {pool.total} 片</div>
            </div>}
            <div className="rounded-lx-sm bg-lx-surface-raised px-3 py-2">
              <div className="text-[10px] text-lx-muted">上次退出</div>
              <div className={`mt-1 font-mono text-sm tabular-nums ${state.last_rc == null ? 'text-lx-muted' : state.last_rc === 0 ? 'text-lx-success' : 'text-lx-danger'}`}>
                {state.last_rc == null ? '—' : state.last_rc === 0 ? '0 · 正常' : `${state.last_rc} · 异常`}
              </div>
            </div>
          </div>
          {hasPool
            ? <p className="mt-3 text-[10px] leading-relaxed text-lx-dim">TAG / NL 按缺少对应结果的分片计数；同一片可能同时计入两项。</p>
            : <p className="mt-3 text-[11px] text-lx-muted">暂时没有可用的全池分片统计。</p>}
        </section>
        {results.length > 0 && <section className="min-w-0 rounded-lx-sm border border-lx p-3.5 sm:col-span-2">
          <h3 className="mb-2 text-[11px] font-semibold text-lx-secondary">最近调度指令</h3>
          <ul className="grid gap-2 sm:grid-cols-3">
            {results.map(r => <li key={r.id} className="min-w-0 rounded-lx-sm bg-lx-surface-raised px-3 py-2 text-[11px]">
              <span className="text-lx-muted">指令 {r.seq}</span>
              <span className={`ml-2 ${r.status === 'failed' ? 'text-lx-danger' : 'text-lx-secondary'}`}>
                {({ accepted: '准备执行', applied: '已执行', failed: '失败', canceled: '已取消' } as Record<string, string>)[r.status] ?? r.status}
              </span>
            </li>)}
          </ul>
        </section>}
      </div>
    </details>
    {state.transport?.notice && <div role="status" className="border-t border-lx-warning/30 bg-lx-warning-subtle px-4 py-3 text-xs text-lx-warning sm:px-5">
      {state.transport.notice}
    </div>}
    {issues.length > 0 && <div role="alert" className="border-t border-lx-danger/30 bg-lx-danger-subtle px-4 py-3.5 text-lx-danger sm:px-5">
      <div className="flex items-start gap-2.5">
        <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-semibold">需要关注的错误 · {issues.length}</div>
          <ul className="mt-2 space-y-1.5 text-[11px] leading-relaxed">
            {issues.map((item, index) => <li key={`${item.label}-${index}`} className="grid min-w-0 gap-x-2 sm:grid-cols-[auto_minmax(0,1fr)]">
              <span className="font-medium">{item.label}</span>
              <span className="min-w-0 break-words">{item.message}</span>
            </li>)}
          </ul>
        </div>
      </div>
    </div>}
  </div>
}
