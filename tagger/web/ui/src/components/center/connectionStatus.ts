import type { CenterBrief, CenterConnection, CenterState } from '../../lib/api'

export function centerConnection(state: CenterState | null): CenterConnection | null {
  if (!state) return null
  if (state.connection) return state.connection
  if (state.runtime.active && state.runtime.managed?.connection) return state.runtime.managed.connection
  const managed = state.runtime.active ? state.runtime.managed : null
  if (managed && ['error', 'unsupported', 'retrying'].includes(managed.status)) {
    const label = managed.status === 'error' ? '连接或同步需要处理' : managed.status === 'unsupported' ? '等待服务端升级' : '正在重连'
    return { status: managed.status, label, tone: managed.status === 'error' ? 'danger' : 'warning',
      last_success_ago: null, waiting_seconds: 0, failures: 0, next_in: null, in_flight: false, error: managed.error }
  }
  const online = managed ? managed.status === 'online' : state.board?.ok
  return { status: online ? 'online' : 'connecting', label: online ? '已连接中心' : state.identity.device_id ? '正在连接中心' : '未连接中心',
    tone: online ? 'success' : 'neutral', last_success_ago: null, waiting_seconds: 0, failures: 0,
    next_in: null, in_flight: false, error: managed?.error || '' }
}

export function briefConnection(center: CenterBrief | null) {
  return center?.connection ?? { label: center?.online ? '已连接中心' : center?.linked ? '正在连接中心' : '未连接中心',
    tone: center?.online ? 'success' : 'neutral', error: '' }
}

export const connectionTextColor = (tone: string) => ({ success: 'text-lx-success', neutral: 'text-lx-muted',
  warning: 'text-lx-warning', danger: 'text-lx-danger' })[tone] || 'text-lx-muted'
export const connectionDotColor = (tone: string) => ({ success: 'bg-lx-success', neutral: 'bg-[var(--lx-text-muted)]',
  warning: 'bg-lx-warning', danger: 'bg-lx-danger' })[tone] || 'bg-[var(--lx-text-muted)]'
