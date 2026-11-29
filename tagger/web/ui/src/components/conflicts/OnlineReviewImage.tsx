import { useEffect, useState } from 'react'
import { json } from '../../lib/api'
import type { ReviewBatch, ReviewPicture } from './onlineReview'

export function OnlineReviewImage({sid, batch, position}: {sid: string; batch: ReviewBatch; position: number}) {
  const item = batch.samples[position]
  const [picture, setPicture] = useState<{url: string; meta: ReviewPicture} | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true, url = ''
    setPicture(null); setError('')
    if (item.image_state === 'matched') {
      void json<ReviewPicture>(`/api/admin-review/${sid}/image`, {method: 'POST', body: JSON.stringify({
        repo: batch.repo, package: batch.package, image_id: item.image_id,
        generation: batch.generation, source_sha256: batch.source_sha256,
      })}).then(result => {
        if (!live) return
        const bytes = Uint8Array.from(atob(result.image.data), character => character.charCodeAt(0))
        url = URL.createObjectURL(new Blob([bytes], {type: result.image.mimeType}))
        setPicture({url, meta: result})
      }).catch(error => {if (live) setError(String(error))})
    }
    return () => {live = false; if (url) URL.revokeObjectURL(url)}
  }, [sid, batch, item.image_id, item.image_state])
  return <div className="mt-4 grid gap-5 md:grid-cols-2">
    <div>
      <p role="status" className="mb-2 text-xs text-lx-muted">{item.image_error || error || (picture ? `母图 SHA256 已校验 · ${(picture.meta.bytes / 1024).toFixed(1)} KiB` : '正在按需读取母图并校验 SHA256…')}</p>
      {picture && <img src={picture.url} alt={`母图 ${item.image_id}`} className="max-h-[65vh] w-full rounded-lx-sm object-contain" onError={() => setError('图片解码失败')}/>}
      <p className="mt-2 break-all text-xs text-lx-muted">{picture ? `${picture.meta.original_repo}@${picture.meta.original_revision.slice(0, 12)} / ${picture.meta.original_shard} → ${picture.meta.member}` : item.original_shard}</p>
    </div>
    <div className="min-w-0 space-y-3"><h3 className="break-all font-mono text-sm">{item.image_id}</h3>
      {(item.missing_result || item.conflicts.length > 0) && <p className="text-xs text-lx-warning">{item.missing_result ? '当前快照缺少结果。 ' : ''}{item.conflicts.length ? `待决冲突：${item.conflicts.join(' / ')}` : ''}</p>}
      <p className="break-all text-xs text-lx-muted">{JSON.stringify(item.outcomes)}</p>
      <label className="block text-xs text-lx-muted">TAG<textarea readOnly className="lx-input mt-1 min-h-28" value={item.tag || '无 TAG 正文'}/></label>
      <label className="block text-xs text-lx-muted">NL<textarea readOnly className="lx-input mt-1 min-h-56" value={item.nl || '无 NL 正文'}/></label>
    </div>
  </div>
}
