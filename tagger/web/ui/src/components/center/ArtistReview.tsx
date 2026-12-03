import { useEffect, useRef, useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { api, type CenterBrief } from '../../lib/api'

export function ArtistReview({ notice, refresh }: { notice: CenterBrief['artist_review']; refresh: () => Promise<void> }) {
  const key = notice?.lease_id ?? ''
  const [dismissed, setDismissed] = useState(() => {
    try { return localStorage.getItem('tagger.center.artist-review.dismissed') ?? '' } catch { return '' }
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const available = Boolean(notice?.available)
  const automaticIgnored = Boolean(notice?.automatic_ignored)
  useEffect(() => {
    const el = dialog.current
    if ((available || automaticIgnored) && dismissed !== key) {
      if (el && !el.open) el.showModal()
    } else if (el?.open) el.close()
  }, [available, automaticIgnored, dismissed, key])
  useEffect(() => { setError('') }, [key])
  if (!notice) return null
  const { review } = notice
  const ids = review.image_ids ?? [...new Set(review.review_samples.map(r => r.image_id))]
  const count = review.image_count ?? ids.length
  const partial = review.image_count == null && review.image_ids == null && review.review_count > review.review_samples.length
  function dismiss() {
    setDismissed(key)
    try { localStorage.setItem('tagger.center.artist-review.dismissed', key) } catch { /* 页面内仍保持已读 */ }
  }
  async function resolve(policy: 'force' | 'ignore') {
    setBusy(true)
    setError('')
    try {
      await api.centerArtistReview(key, policy)
      await refresh()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  return <>
    <div className="flex flex-wrap items-center gap-3 rounded-lx border border-lx p-3 text-sm">
      <AlertTriangle size={17} className="text-lx-warning" />
      <span>{automaticIgnored ? '画师冲突待手动核对' : '画师待核对'} · {notice.package}</span>
      <button className="lx-btn-ghost" disabled={!available && !automaticIgnored} onClick={() => setDismissed('')}>{automaticIgnored ? '查看冲突' : '查看并处理'}</button>
      {notice.message && <small role="status">{notice.message}</small>}
    </div>
    <dialog ref={dialog} aria-labelledby="artist-review-title" onCancel={() => setDismissed(key)}
      className="m-auto max-h-[85vh] w-[min(92vw,34rem)] overflow-auto rounded-lx border border-lx bg-lx-surface p-6 text-lx shadow-xl backdrop:bg-black/65">
      <h2 id="artist-review-title" className="text-lg font-semibold">{automaticIgnored ? '画师冲突已保留并继续' : `发现${partial ? '至少' : ''} ${count} 张图片出现画师冲突`}</h2>
      <p className="my-3 break-all text-sm text-lx-muted">{notice.package} · {review.review_count} 项。{automaticIgnored ? '原文已保留，分片已补报并继续派工，请手动核对这些图片。' : '按表注入会备份原文件并更新画师，随后自动补报。'}</p>
      <details className="my-4 text-xs"><summary className="cursor-pointer">查看图片 ID 和冲突明细</summary>
        <p className="my-2 select-all break-words font-mono">{ids.join('、')}</p>
        {review.review_samples.map(r => <p key={r.image_id + r.part} className="mt-1 break-all">{r.image_id} · {r.part.toUpperCase()} · {r.existing_prefix} → {r.artists.join('、')}</p>)}
      </details>
      {!automaticIgnored && <p className="mb-4 text-xs text-lx-muted">选择「仅记录并继续」会保留冲突项的原文，并继续核验分片。</p>}
      {(error || notice.message) && <p role="status" className="mb-3 break-words text-xs text-lx-warning">{error || notice.message}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        {automaticIgnored ? <button className="lx-btn-primary" autoFocus onClick={dismiss}>我知道了，稍后手动处理</button> : <>
          <button className="lx-btn-ghost" autoFocus disabled={busy} onClick={() => setDismissed(key)}>暂不处理</button>
          <button className="lx-btn-ghost" disabled={busy} onClick={() => void resolve('ignore')}>仅记录并继续</button>
          <button className="lx-btn-primary" disabled={busy} onClick={() => void resolve('force')}>按表强制注入并继续</button>
        </>}
      </div>
    </dialog>
  </>
}
