import { useEffect, useState } from 'react'
import { Activity, Cpu, Gauge, Images, Package, Terminal } from 'lucide-react'
import type { CenterState } from '../../lib/api'
import { executionMode } from './executionMode'
import { centerConnection } from './connectionStatus'
import { ConnectionBanner } from './ConnectionBanner'
import { ExecutionModel } from './ExecutionModel'
import '../../styles/center-monitor.css'

const number = (value?: number) => typeof value === 'number' && Number.isFinite(value)
  ? value.toLocaleString('zh-CN') : '—'
const percent = (value: number) => Math.min(100, Math.max(0, value))
const bytes = (value?: number) => {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '—'
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(0)} KB`
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`
  return `${(value / 1024 ** 3).toFixed(2)} GB`
}
const byteRate = (value: number) => value >= 1024 ** 2 ? `${(value / 1024 ** 2).toFixed(1)} MB`
  : value >= 1024 ? `${(value / 1024).toFixed(1)} KB` : `${Math.round(value)} B`
const duration = (seconds: number) => seconds < 60
  ? `${Math.ceil(seconds)} 秒`
  : seconds < 3600 ? `${Math.ceil(seconds / 60)} 分钟`
    : `${Math.floor(seconds / 3600)} 小时 ${Math.ceil(seconds % 3600 / 60)} 分钟`
type DownloadSample = { lease: string; done: number; at: number; bytesPerSecond: number }
type Gpu = NonNullable<NonNullable<CenterState['runtime']['telemetry']>['gpus']>[number]

function GpuReading({ gpu, stale }: { gpu: Gpu; stale: boolean }) {
  const memoryKnown = gpu.mem_total_mb > 0 && gpu.mem_used_mb >= 0
  const utilization = Number.isFinite(gpu.util) && gpu.util >= 0 ? percent(gpu.util) : undefined
  return <div className="center-monitor-gpu">
    <div className="center-monitor-device" title={`${gpu.device} · ${gpu.name}`}>
      <span>{gpu.name}</span><small>{gpu.device}</small>
    </div>
    <div className="center-monitor-reading">
      <strong>{stale ? '—' : number(utilization)}</strong><span>% 使用率</span>
    </div>
    <div className="center-monitor-memory">
      <span>显存</span><span>{!stale && memoryKnown
        ? `${(gpu.mem_used_mb / 1024).toFixed(1)} / ${(gpu.mem_total_mb / 1024).toFixed(1)} GB` : '待上报'}</span>
    </div>
    <div className="center-monitor-meter" aria-hidden="true">
      <span style={{ width: `${!stale && memoryKnown ? percent(gpu.mem_used_mb / gpu.mem_total_mb * 100) : 0}%` }} />
    </div>
  </div>
}

export function ExecutionMonitor({ state, unavailable = false, onOpenConnection, onOpenLogs }: {
  state: CenterState | null; unavailable?: boolean; onOpenConnection?: () => void; onOpenLogs?: () => void
}) {
  const lines = (state?.log ?? []).slice(-2).flatMap(line => line.split(/\r?\n/)).filter(Boolean).slice(-2)
  const runtime = state?.runtime
  const p = state?.running ? state.progress : {}
  const delivery = state?.delivery
  const downloading = state?.running && delivery?.status === 'downloading'
  const totals = state?.totals
  const progressAge = downloading ? p.download_updated_ago_s : p.updated_ago_s
  const stale = unavailable || (typeof progressAge === 'number' && progressAge >= 120)
  const [downloadSample, setDownloadSample] = useState<DownloadSample | null>(null)
  useEffect(() => {
    const lease = p.lease_id
    const done = p.download_done_bytes
    if (!downloading || !lease || typeof done !== 'number' || stale) {
      setDownloadSample(null)
      return
    }
    const now = Date.now() / 1000
    setDownloadSample(previous => {
      if (!previous || previous.lease !== lease || done < previous.done) {
        return { lease, done, at: now, bytesPerSecond: 0 }
      }
      if (done === previous.done) return previous
      const elapsed = now - previous.at
      return elapsed > 0
        ? { lease, done, at: now, bytesPerSecond: (done - previous.done) / elapsed }
        : previous
    })
  }, [downloading, p.lease_id, p.download_done_bytes, stale])
  const speed = !stale && !downloading && typeof p.rate_per_s === 'number' && Number.isFinite(p.rate_per_s)
    ? Math.max(0, p.rate_per_s * 60).toFixed(1) : '—'
  const total = p.total_known && typeof p.total === 'number' && p.total > 0 ? p.total : undefined
  const completion = total !== undefined && typeof p.done === 'number' ? percent(p.done / total * 100) : undefined
  const downloadTotal = typeof p.download_total_bytes === 'number' && p.download_total_bytes > 0
    ? p.download_total_bytes : undefined
  const downloadCompletion = downloading && downloadTotal !== undefined && typeof p.download_done_bytes === 'number'
    ? percent(p.download_done_bytes / downloadTotal * 100) : undefined
  const downloadRate = downloadSample && downloadSample.lease === p.lease_id && !stale
    ? downloadSample.bytesPerSecond : 0
  const downloadEta = downloadTotal !== undefined && typeof p.download_done_bytes === 'number' && downloadRate > 0
    ? Math.max(0, (downloadTotal - p.download_done_bytes) / downloadRate) : undefined
  const prelockLease = state?.board.leases?.find(lease => lease.kind === 'prelock')
  const prefetch = p.prefetch?.lease_id === prelockLease?.lease_id ? p.prefetch : undefined
  const prefetchDone = prefetch?.download_done_bytes
  const prefetchTotal = prefetch?.download_total_bytes
  const prefetchCompletion = typeof prefetchDone === 'number' && typeof prefetchTotal === 'number' && prefetchTotal > 0
    ? percent(prefetchDone / prefetchTotal * 100) : undefined
  const prefetchStatus = !prefetch ? downloading ? '当前分片下载完成后开始预取' : '等待本机预取状态'
    : prefetch.status === 'ready' ? '下一片已下载完成'
      : prefetch.status === 'failed' ? '预取失败，轮到该片时自动重试'
        : prefetch.status === 'interrupted' ? '预取已暂停，保留断点续传'
          : typeof prefetch.download_updated_ago_s === 'number' && prefetch.download_updated_ago_s >= 120
            ? '预取进度暂未更新' : '正在后台下载下一片'
  const imageRemaining = total !== undefined && typeof p.done === 'number' ? Math.max(0, total - p.done) : undefined
  const imageRate = typeof p.rate_per_s === 'number' && Number.isFinite(p.rate_per_s) ? p.rate_per_s : 0
  const imageEta = !downloading && !stale && !p.finished && imageRemaining !== undefined && imageRemaining > 0 && imageRate > 0
    ? imageRemaining / imageRate : undefined
  const captionSamples = p.shard_nl_training_samples ?? p.nl_training_samples ?? 0
  const captionTokens = p.shard_nl_training_tokens ?? p.nl_training_tokens ?? 0
  const shortCaptions = p.shard_nl_below_120 ?? p.nl_below_120 ?? 0
  const captionAverage = captionSamples > 0 ? captionTokens / captionSamples : undefined
  const shortCaptionRatio = captionSamples > 0 ? shortCaptions / captionSamples * 100 : undefined
  const refinementProgress = p.refining && typeof p.refine_total === 'number' && p.refine_total > 0
    ? `${number(p.refine_done)} / ${number(p.refine_total)}` : undefined
  const phase = p.nl_language === 'zh' ? '中文 NL' : p.nl_language === 'en' ? '英文 NL'
    : ({ waiting_model: '等待模型', nl: 'NL', tag: 'TAG' } as Record<string, string>)[p.phase ?? '']
      ?? p.phase?.toUpperCase()
  const telemetry = runtime?.telemetry
  const gpuStale = unavailable || (typeof telemetry?.sampled_at === 'number' && Date.now() / 1000 - telemetry.sampled_at > 30)
  const gpus = telemetry?.gpus ?? []
  const { showNl, showTag } = executionMode(state)
  const workspace = runtime?.managed?.automation?.workspace
  const connection = centerConnection(state)
  const leaseHeartbeat = p.lease_id ? state?.heartbeat?.leases[p.lease_id] : undefined
  const heartbeatAge = leaseHeartbeat?.last_success_ago
  const deliveryStatus: Record<string, string> = {
    downloading: '正在下载分片',
    processing: p.refining ? `正在细化短描述${refinementProgress ? ` · ${refinementProgress}` : ''}`
      : p.finished ? '打标完成，正在收尾' : phase ? `正在推理 · ${phase}` : '正在准备或执行打标',
    waiting_model: '等待模型就绪',
    uploading: '正在回传文件', verifying: '等待中心验收', checked: '等待中心登记',
    pending: '等待中心核验', completed: '本片已完成', download_failed: '分片下载失败',
    retrying: '回传失败，等待重试', incomplete: '打标结果不完整，等待处理',
    rejected: '中心验收未通过', auth_failed: '回传身份校验失败', conflict: '回传与中心状态冲突',
    artist_review: '等待处理画师冲突',
  }
  const status = unavailable ? '本机状态暂未更新' : !state ? '正在读取'
    : state.watchdog?.wanted && !state.running ? '客户端工作进程重启中' : state.running && delivery?.status
    ? deliveryStatus[delivery.status] ?? (stale ? '阶段进度暂未更新' : '正在执行')
    : stale ? '进度未更新' : state.running ? '正在执行' : runtime?.preparing ? '准备中' : runtime?.managed?.automation?.desired === 'paused'
      ? '接单已暂停' : runtime?.active ? '等待任务' : '未运行'
  const diagnosis = unavailable ? '暂时无法读取本机状态，请确认客户端服务正在运行。'
    : state?.watchdog?.wanted && !state.running
      ? `工作进程已退出，看门狗将在 ${Math.max(0, state.watchdog.next_in ?? 0)} 秒后尝试重启。`
      : state?.running && typeof heartbeatAge === 'number' && heartbeatAge >= 120
        ? `工作进程仍在运行，但当前租约心跳已 ${Math.round(heartbeatAge)} 秒未成功。`
        : state?.running && p.finished && delivery?.status === 'processing' && stale
          ? `图片处理已完成，但分片收尾阶段 ${Math.round(progressAge ?? 0)} 秒未更新。`
          : state?.running && p.finished && delivery?.status === 'processing'
            ? '图片处理已完成，客户端正在执行分片收尾。'
        : state?.running && stale && typeof heartbeatAge === 'number' && heartbeatAge < 120
          ? `调度心跳正常，图片进度已 ${Math.round(progressAge ?? 0)} 秒未变化，当前阶段可能正在等待或执行较长操作。`
          : state?.running && stale && connection && connection.tone !== 'success'
            ? `调度中心连接状态为“${connection.label}”，本机工作进程仍在运行。`
            : state?.running && stale ? '工作进程仍在运行，但尚未收到当前租约的心跳和新进度。' : ''
  return <section className="center-monitor" aria-label="运行监控" data-active={Boolean(state?.running && !stale)}>
    <header className="center-monitor-heading">
      <div><Activity size={15} aria-hidden="true" /><h2>运行监控</h2><span className="center-monitor-local">本机</span></div>
      <span className={`center-monitor-status${stale ? ' is-stale' : ''}`}>
        <i aria-hidden="true" />{status}
        {typeof progressAge === 'number' && <small>{stale ? '进度 ' : ''}{Math.max(0, Math.round(progressAge))} 秒前更新</small>}
      </span>
    </header>
    {diagnosis && <p className="center-monitor-diagnosis" role="status">{diagnosis}</p>}
    {!unavailable && <ConnectionBanner connection={connection} onOpenConnection={onOpenConnection} />}
    <div className="center-monitor-grid">
      <div className="center-monitor-cell center-monitor-speed" role="group" aria-label="打标速度">
        <div className="center-monitor-label"><Gauge size={14} aria-hidden="true" />有效速度</div>
        <div className="center-monitor-reading"><strong>{speed}</strong></div>
        <div className="center-monitor-unit">张 / 分钟</div>
        <p className="center-monitor-hint">{downloading ? '下载期间暂不统计打标速度'
          : stale ? '等待新的进度上报' : state?.running ? '当前分片处理速度' : '开始打标后显示速度'}</p>
      </div>
      <div className="center-monitor-cell" role="group" aria-label={downloading ? '分片下载进度' : '图片进度'}>
        <div className="center-monitor-label"><Images size={14} aria-hidden="true" />{downloading ? '分片下载进度' : '图片进度'}</div>
        {downloading ? <>
          <div className="center-monitor-reading"><strong>{downloadCompletion !== undefined ? `${downloadCompletion.toFixed(1)}%` : '—'}</strong><span>已下载</span></div>
          <div className="center-monitor-progress-caption">
            <span>{bytes(p.download_done_bytes)} / {downloadTotal !== undefined ? bytes(downloadTotal) : '等待分片大小'}</span>
            {downloadEta !== undefined && <b>{byteRate(downloadRate)}/秒 · 约 {duration(downloadEta)} 剩余</b>}
          </div>
          {downloadCompletion !== undefined
            ? <div className="center-monitor-meter is-progress" role="progressbar" aria-label="分片下载进度" aria-valuenow={Number(downloadCompletion.toFixed(1))} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${downloadCompletion}%` }} />
            </div>
            : <div className="center-monitor-pending-line" aria-hidden="true" />}
        </> : <>
          <div className="center-monitor-reading"><strong>{number(p.done)}</strong><span>张已处理</span></div>
          <div className="center-monitor-progress-caption">
            <span>{p.total_known ? `共 ${number(p.total)} 张` : typeof p.total === 'number' ? `已读取 ${number(p.total)} 张 · 总量待确定` : '等待分片进度'}</span>
            {imageEta !== undefined
              ? <b>{completion?.toFixed(1)}% · 剩余约 ${number(imageRemaining)} 张 / ${duration(imageEta)}</b>
              : completion !== undefined && <b>{completion.toFixed(1)}%</b>}
          </div>
          {completion !== undefined
            ? <div className="center-monitor-meter is-progress" role="progressbar" aria-label="图片处理进度" aria-valuenow={Number(completion.toFixed(1))} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${completion}%` }} />
            </div>
            : <div className="center-monitor-pending-line" aria-hidden="true" />}
          {p.image_id && <p className="center-monitor-hint">最近上报图片 ID：<span className="font-mono">{p.image_id}</span></p>}
          {showNl && captionAverage !== undefined && <div className="center-monitor-caption-stats" aria-live="polite">
            <span>当前分片 NL 平均 <b>{captionAverage.toFixed(1)} token</b></span>
            <span>低于 120 <b>{number(shortCaptions)} 张</b>{shortCaptionRatio !== undefined ? `（${shortCaptionRatio.toFixed(1)}%）` : ''}</span>
            {p.refining && <span className="is-refining">正在细化 <b>{refinementProgress ?? '处理中'}</b></span>}
          </div>}
        </>}
        <div className="center-monitor-outcomes" title="保存在本机，切换分片或重启后保留。按图片去重，TAG / NL 合并；补标成功会更新原结果。">
          <span>累计成功 <b>{number(totals?.successful)}</b></span>
          <span>累计跳过 <b>{number(totals?.skipped)}</b></span>
          <span className={totals?.failed ? 'has-failures' : ''}>累计失败 <b>{number(totals?.failed)}</b></span>
        </div>
      </div>
      <div className="center-monitor-cell center-monitor-hardware" role="group" aria-label="GPU 与显存">
        <div className="center-monitor-label"><Cpu size={14} aria-hidden="true" />GPU 与显存{gpuStale && <span>采样待更新</span>}</div>
        {gpus.length ? gpus.map(gpu => <GpuReading key={gpu.device} gpu={gpu} stale={gpuStale} />)
          : <div className="center-monitor-empty"><Cpu size={24} strokeWidth={1.2} aria-hidden="true" /><span>暂无 GPU 数据</span><small>设备上报后显示负载与显存</small></div>}
        <ExecutionModel state={state} unavailable={unavailable} />
      </div>
    </div>
    <footer className="center-monitor-footer">
      <div className="center-monitor-task"><Package size={15} aria-hidden="true" />
        <div><strong title={p.package ? `${p.repo ?? ''}/${p.package}` : undefined}>{p.package || '暂无执行分片'}</strong>
          <span>{workspace?.name || workspace?.ws_id || connection?.label || '尚未连接调度中心'}
            {p.package_index ? ` · 本轮第 ${p.package_index} 片` : ''}{phase ? ` · ${phase}` : ''}
            {p.stage_total !== undefined ? ` ${number(p.stage_done)} / ${number(p.stage_total)}` : ''}</span>
        </div>
      </div>
      <div className="center-monitor-parallel">
        {showNl && runtime?.resolved.concurrency !== undefined && <span>实际 NL 并发 <b>{runtime.resolved.concurrency}</b></span>}
        {showTag && runtime?.resolved.tag_batch !== undefined && <span>TAG 批大小 <b>{runtime.resolved.tag_batch}</b></span>}
      </div>
      <button type="button" className="center-monitor-log" onClick={onOpenLogs}
        aria-label="查看完整调度日志" title="查看完整调度日志">
        <Terminal size={15} aria-hidden="true" />
        <span>{lines.length ? lines.map((line, index) =>
          <span key={index} title={line}>{line}</span>) : <span>等待运行日志</span>}</span>
      </button>
    </footer>
    {prelockLease && <div className="center-monitor-prefetch" role="status">
      <div className="center-monitor-prefetch-task">
        <Package size={14} aria-hidden="true" />
        <div><strong title={`${prelockLease.repo}/${prelockLease.package}`}>下一片 · {prelockLease.package}</strong>
          <span>{prefetchStatus}</span>
        </div>
      </div>
      {prefetch?.status === 'downloading' && <div className="center-monitor-prefetch-progress">
        <div><span>{bytes(prefetchDone)} / {prefetchTotal !== undefined ? bytes(prefetchTotal) : '等待分片大小'}</span>
          {prefetchCompletion !== undefined && <b>{prefetchCompletion.toFixed(1)}%</b>}</div>
        {prefetchCompletion !== undefined
          ? <div className="center-monitor-meter is-progress" role="progressbar" aria-label="下一片预取下载进度"
            aria-valuenow={Number(prefetchCompletion.toFixed(1))} aria-valuemin={0} aria-valuemax={100}>
            <span style={{ width: `${prefetchCompletion}%` }} />
          </div>
          : <div className="center-monitor-pending-line" aria-hidden="true" />}
      </div>}
    </div>}
  </section>
}
