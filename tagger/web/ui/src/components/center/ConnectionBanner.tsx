import type { CenterConnection } from '../../lib/api'
import { connectionDotColor, connectionTextColor } from './connectionStatus'

const age = (seconds: number) => seconds < 60 ? `${Math.floor(seconds)} 秒` : seconds < 3600
  ? `${Math.floor(seconds / 60)} 分钟` : `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds % 3600 / 60)} 分钟`

export function ConnectionBanner({ connection, onOpenConnection }: {
  connection: CenterConnection | null; onOpenConnection?: () => void
}) {
  if (!connection) return null
  const c = connection
  const affected = !['online', 'released'].includes(c.status)
  return <div className="border-b border-lx px-[22px] py-2.5 text-[11px]" aria-label="中心通信状态">
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <span className={`inline-flex items-center gap-2 ${connectionTextColor(c.tone)}`}>
        <i className={`h-1.5 w-1.5 rounded-full ${connectionDotColor(c.tone)}`} aria-hidden="true" />{c.label}
      </span>
      {affected && <span className="text-lx-muted">{c.last_success_ago === null ? '尚未成功通信'
        : `上次成功通信：${age(c.last_success_ago)}前`}
        {c.in_flight ? ' · 正在尝试连接' : c.next_in !== null ? ` · 下次重试：${c.next_in} 秒后` : ''}</span>}
      {['unavailable', 'error', 'unsupported'].includes(c.status) && onOpenConnection &&
        <button type="button" className="lx-btn-ghost ml-auto text-xs" onClick={onOpenConnection}>
          {c.status === 'unavailable' ? '检查网络／代理' : '查看连接配置'}
        </button>}
    </div>
    {c.error && (c.status === 'error' || c.status === 'unsupported'
      ? <p className={`mt-2 break-words ${connectionTextColor(c.tone)}`}>{c.error}</p>
      : <details className="mt-1 text-lx-muted"><summary className="cursor-pointer">连接详情</summary>
        <p className="mt-1 break-words">{c.error}</p></details>)}
  </div>
}
