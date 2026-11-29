import { useEffect, useState } from 'react'
import { druSource, sourceConfig, type ReviewSource, type SourceConfig } from './onlineReview'

const fields: [Exclude<keyof SourceConfig, 'enabled'>, string][] = [
  ['original_repo', '母仓库 ID'], ['original_revision', '母仓库版本'], ['manifest', '总表路径'],
  ['manifest_revision', '总表仓库版本'], ['id_field', '原始图片 ID 字段'], ['shard_field', '原始分片字段'], ['directory', '母仓库索引目录'],
]
export function OnlineReviewSource({source, disabled, save}: {
  source: ReviewSource; disabled: boolean; save: (config: SourceConfig) => Promise<void>
}) {
  const [config, setConfig] = useState(() => sourceConfig(source.config))
  useEffect(() => setConfig(sourceConfig(source.config)), [source.repo, source.generation])
  return <details className="my-3 rounded-lx-sm border border-lx p-3">
    <summary className="cursor-pointer text-sm">管理员图片来源配置 · Dru 原型</summary>
    <p className="my-3 text-xs text-lx-muted">支持 deepghs TAR + JSON 逐图索引。保存时固定仓库版本，后台流式建立 ID 对照表；仅缓存索引，图片按需读取。</p>
    <form onSubmit={event => {event.preventDefault(); void save(config)}}>
      <fieldset disabled={disabled}>
        <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={config.enabled} onChange={event => setConfig({...config, enabled: event.target.checked})}/>启用此仓库的图片抽查</label>
        <div className="my-3 grid gap-3 sm:grid-cols-2">{fields.map(([key, title]) => <label key={key} className="text-xs text-lx-muted">{title}
          <input className="lx-input mt-1" required={key !== 'original_repo' || config.enabled} value={config[key]} onChange={event => setConfig({...config, [key]: event.target.value})}/>
        </label>)}</div>
        <div className="flex flex-wrap gap-2"><button type="button" className="lx-btn-ghost" onClick={() => setConfig({...druSource})}>填入 Dru 来源示例</button><button type="submit" className="lx-btn-primary">保存并建立索引</button></div>
      </fieldset>
    </form>
  </details>
}
