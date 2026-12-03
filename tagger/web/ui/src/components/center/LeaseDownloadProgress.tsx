import type { LeaseDownload } from '../../lib/api'
import { fmtBytes } from '../../lib/format'
import { ProgressBar } from '../ui/ProgressBar'

export function LeaseDownloadProgress({ transfer, prelock }: { transfer?: LeaseDownload; prelock: boolean }) {
  const done = transfer?.done_bytes
  const total = transfer?.total_bytes
  const ready = transfer?.status === 'ready'
  const percent = ready ? 100 : typeof total === 'number' && total > 0 && typeof done === 'number'
    ? Math.min(100, 100 * done / total) : undefined
  const labels = { ready: '已下载', interrupted: '下载已中断', failed: '下载失败',
    downloading: percent === 100 ? '等待校验' : '下载中' }
  const label = transfer ? labels[transfer.status] : prelock ? '等待预取' : '等待下载记录'
  return <div className="mt-2 grid gap-1.5" role="group" aria-label={prelock ? '预锁片下载' : '当前片下载'}>
    <div className="flex flex-wrap items-baseline justify-between gap-x-2 text-xs tabular-nums">
      <span className={ready ? 'text-lx-success' : transfer?.status === 'failed' ? 'text-lx-warning' : 'text-lx-secondary'}>{label}</span>
      <span className="text-lx-muted">
        {typeof done === 'number' && fmtBytes(done)}
        {typeof total === 'number' && total > 0 && ` / ${fmtBytes(total)}`}
        {percent !== undefined && <b className="ml-2 text-lx-secondary">{percent === 100 ? '100' : Math.floor(percent * 10) / 10}%</b>}
      </span>
    </div>
    {percent === undefined ? <div className="h-1 rounded-full" style={{ backgroundColor: 'var(--lx-bar-track)' }} />
      : <ProgressBar percent={percent} tone={ready ? 'success' : transfer?.status === 'failed' ? 'warning' : 'accent'} />}
  </div>
}
