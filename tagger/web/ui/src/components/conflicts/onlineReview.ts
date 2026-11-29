export type SourceConfig = {
  enabled: boolean
  original_repo: string
  original_revision: string
  manifest: string
  manifest_revision: string
  id_field: string
  shard_field: string
  directory: string
}
export type ReviewSource = {
  repo: string; config: SourceConfig & {manifest_bytes?: number}; state: string
  generation: string; scanned: number; rows: number; duplicates: number; error: string
}
export type ReviewSample = {
  image_id: string; tag: string; nl: string; image_state: string; image_error: string
  original_shard: string; conflicts: string[]; missing_result: boolean; outcomes: Record<string, unknown>
}
export type ReviewBatch = {
  repo: string; package: string; source_sha256: string; generation: string
  population: number; matched: number; seed: number; samples: ReviewSample[]
}
export type ReviewPicture = {
  bytes: number; sha256: string; original_repo: string; original_revision: string
  original_shard: string; member: string; image: {mimeType: string; data: string}
}
export const sourceLabels: Record<string, string> = {
  disabled: '未配置', queued: '等待建立索引', indexing: '正在建立索引', ready: '可抽查', failed: '索引失败', interrupted: '索引已中断',
}
export const druSource: SourceConfig = {
  enabled: true, original_repo: 'deepghs/danbooru2024-webp-4Mpixel', original_revision: 'main',
  manifest: 'manifest.jsonl', manifest_revision: 'main', id_field: 'image_id', shard_field: 'src_shard', directory: 'images',
}
export function sourceConfig(value: SourceConfig): SourceConfig {
  return Object.fromEntries(Object.keys(druSource).map(key => [key, value[key as keyof SourceConfig]])) as SourceConfig
}
