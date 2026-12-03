// 搬自 lulynx-trainer/backend/launcher/web/src/components/ui/launcher.tsx
// 按打标工作台整理公共面板与控件。
import { ChevronRight, CircleHelp } from 'lucide-react'
import type { ReactNode } from 'react'
import { motion } from 'framer-motion'
import { ProgressBar } from './ProgressBar'
import { FieldNotice } from './FieldNotice'
import { cardHover, cardTap, controlTransition } from '../../lib/motion'
import { cn as cx } from '../../lib/cn'

export type StatusTone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger'

/* tinted 无边框 pill：border 工具类保留（换皮时靠边框重新着色），classic 下透明 */
const chipToneClass: Record<StatusTone, string> = {
  neutral: 'border-transparent bg-lx-surface-raised text-lx-secondary',
  accent: 'border-transparent bg-lx-accent-subtle text-lx-accent',
  success: 'border-transparent bg-lx-success-subtle text-lx-success',
  warning: 'border-transparent bg-lx-warning-subtle text-lx-warning',
  danger: 'border-transparent bg-lx-danger-subtle text-lx-danger',
}

const iconToneClass: Record<StatusTone, string> = {
  neutral: 'text-lx-muted',
  accent: 'text-lx-accent',
  success: 'text-lx-success',
  warning: 'text-lx-warning',
  danger: 'text-lx-danger',
}

/** 可点击统计卡的方向提示；只读卡不显示导航装饰。 */
function MetricNavAffordance() {
  return <ChevronRight
    size={17}
    aria-hidden="true"
    className="absolute right-4 top-1/2 -translate-y-1/2 text-lx-dim transition-[color,transform] duration-150 group-hover:translate-x-0.5 group-hover:text-lx group-focus-visible:text-lx"
  />
}

export function PageHeader({
  eyebrow,
  title,
  description,
  badges,
  middle,
  actions,
  icon,
}: {
  eyebrow?: string
  title: string
  description?: string
  badges?: ReactNode
  middle?: ReactNode
  actions?: ReactNode
  icon?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-2 px-1">
      <div className="flex min-w-0 items-center gap-3">
        {icon && (
          <div
            className="grid h-9 w-9 shrink-0 place-items-center rounded-lx border border-lx bg-[color-mix(in_srgb,var(--lx-text)_5%,transparent)] text-lx-secondary"
            aria-hidden="true"
          >
            {icon}
          </div>
        )}
        <div className="min-w-0">
          {eyebrow && <div className="mb-0.5 text-[10.5px] text-lx-muted">{eyebrow}</div>}
          <h1 className="text-xl font-semibold leading-tight tracking-tight text-lx">{title}</h1>
          {description && <p className="mt-0.5 max-w-[62ch] text-[12.5px] text-lx-secondary">{description}</p>}
        </div>
      </div>
      {middle && <div className="min-w-0 flex-1 basis-[24rem] self-center">{middle}</div>}
      {(badges || actions) && (
        <div className="flex flex-wrap items-center gap-2">
          {badges}
          {actions}
        </div>
      )}
    </div>
  )
}

/** Sheet 标题行：标题 + 可选计数，右侧说明或操作。 */
export function SheetHead({
  id,
  title,
  count,
  hint,
  center,
  trailing,
}: {
  id?: string
  title: string
  count?: number | string
  hint?: ReactNode
  center?: ReactNode
  trailing?: ReactNode
}) {
  return (
    <div className={cx('flex flex-wrap justify-between gap-x-3 px-3.5 pb-2 pt-3.5 md:px-5',
      center ? 'items-center gap-y-2' : 'items-baseline gap-y-1')}>
      <div className="min-w-0">
        <h2 id={id} className="m-0 flex items-baseline gap-2 text-[15px] font-semibold text-lx">
          {title}
          {count !== undefined && (
            <span className="text-[13px] font-medium tabular-nums text-lx-muted">{count}</span>
          )}
        </h2>
        {hint && trailing && <p className="m-0 mt-0.5 text-xs text-lx-muted">{hint}</p>}
      </div>
      {center && <div className="min-w-[18rem] flex-1">{center}</div>}
      {trailing ? (
        <div className={cx('shrink-0 self-center', center ? 'ml-auto' : undefined)}>{trailing}</div>
      ) : (
        hint && <p className="m-0 text-xs text-lx-muted">{hint}</p>
      )}
    </div>
  )
}

export function SectionPanel({
  title,
  description,
  center,
  trailing,
  children,
  className,
}: {
  title?: string
  description?: string
  center?: ReactNode
  trailing?: ReactNode
  children: ReactNode
  className?: string
}) {
  const hasHead = Boolean(title || description || center || trailing)
  return (
    <section className={cx('lx-sheet', className)}>
      {hasHead && <SheetHead title={title ?? ''} hint={description} center={center} trailing={trailing} />}
      <div className={cx('px-3.5 pb-4 md:px-5', hasHead ? 'border-t border-lx pt-3' : 'pt-4')}>
        {children}
      </div>
    </section>
  )
}

export function SettingRow({
  label,
  description,
  help,
  icon,
  required = false,
  wide = false,
  notice,
  children,
}: {
  label: string
  /** 常驻说明。**只在真的会误操作时才用**，其余走 help；一句话，别写成段落。 */
  description?: string
  /** 参数含义与出错后果，一句话；归因/设计解释一律不写进 UI */
  help?: string
  icon?: ReactNode
  /**
   * 必填标记（标签后一个红 *）。
   *
   * 只给"不填就提交不了"的项用：满屏星号等于没有星号，用户照样一个个试。
   * 有默认值能跑起来的项（输出目录、批量、阈值）一律不标。
   */
  required?: boolean
  /**
   * 控件独占一整行（不挤右侧那 260~360px 的窄列）。
   *
   * 给"控件本身是一列卡片/列表"的项用（比如模型选择：每条要放名称、状态和
   * 一个「下载」按钮），塞进窄列只会全部折行。
   */
  wide?: boolean
  notice?: string
  children: ReactNode
}) {
  return (
    <div
      className={`lx-setting-row grid gap-3 border-b py-3.5 last:border-b-0 ${
        wide
          ? 'md:grid-cols-1'
          : 'md:grid-cols-[minmax(0,1fr)_minmax(260px,360px)] md:items-center'
      }`}
    >
      <div className="min-w-0">
        <div className="flex items-center gap-2 text-sm font-medium text-lx">
          {icon && <span className="text-lx-muted">{icon}</span>}
          <span>
            {label}
            {required && (
              <span className="ml-0.5 text-lx-danger" aria-label="必填" title="必填">
                *
              </span>
            )}
          </span>
          {help && (
            /* 用图标而不是"圈里一个 ?"的字符：字符的垂直位置由字体度量决定，
               15px 的圈里会跑到底部；SVG 是替换元素，居中由几何决定。 */
            <span className="inline-flex shrink-0 cursor-help items-center" title={help}>
              <CircleHelp
                size={14}
                strokeWidth={1.6}
                role="img"
                aria-label={help}
                className="text-lx-dim transition-colors hover:text-lx-muted"
              />
            </span>
          )}
        </div>
        {description && (
          <p className="mt-1 max-w-2xl text-xs leading-relaxed text-lx-muted">{description}</p>
        )}
      </div>
      <div className="min-w-0">{children}<FieldNotice message={notice} /></div>
    </div>
  )
}

export function StatusChip({
  tone = 'neutral',
  icon,
  children,
  title,
  onClick,
}: {
  tone?: StatusTone
  icon?: ReactNode
  children: ReactNode
  title?: string
  onClick?: () => void
}) {
  const className = cx(
    'inline-flex max-w-full items-center gap-1.5 rounded-lx-sm border px-2.5 py-1 text-[11px] font-semibold',
    chipToneClass[tone],
    onClick &&
      'cursor-pointer transition hover:border-lx-accent hover:bg-lx-surface hover:text-lx-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-lx-accent/35',
  )

  if (onClick) {
    return (
      <button type="button" title={title} onClick={onClick} className={className}>
        {icon}
        <span className="truncate">{children}</span>
      </button>
    )
  }

  return (
    <span title={title} className={className}>
      {icon}
      <span className="truncate">{children}</span>
    </span>
  )
}

export function MetricCard({
  icon,
  label,
  value,
  detail,
  tone = 'neutral',
  progress,
}: {
  icon: ReactNode
  label: string
  value: string
  detail?: string
  tone?: StatusTone
  /** 0-100 容量条；null/undefined 不渲染 */
  progress?: number | null
}) {
  return (
    <div className="lx-sheet min-w-0 px-[18px] py-4 md:px-6">
      <div className="flex items-center gap-2 text-[11.5px] text-lx-muted">
        <span className={iconToneClass[tone]}>{icon}</span>
        <span className="truncate">{label}</span>
      </div>
      <div
        className="mt-2 truncate font-display text-2xl font-semibold tabular-nums leading-none text-lx"
        title={value}
      >
        {value}
      </div>
      {detail && (
        <div className="mt-1.5 truncate text-xs text-lx-secondary" title={detail}>
          {detail}
        </div>
      )}
      {typeof progress === 'number' && Number.isFinite(progress) && (
        <ProgressBar percent={progress} tone={tone} autoTone className="mt-3 w-full" />
      )}
    </div>
  )
}

export function MiniMetricCard({
  icon,
  label,
  value,
  detail,
  tone = 'neutral',
  layout = 'stack',
  onClick,
}: {
  icon: ReactNode
  label: string
  value: string
  detail?: string
  tone?: StatusTone
  /** stack: 竖排（窄网格用，默认）；row: 横排（宽单列用，标签左·读数右） */
  layout?: 'stack' | 'row'
  /** 有 onClick 时 row 卡变为可点，并显示方向提示。 */
  onClick?: () => void
}) {
  if (layout === 'row') {
    const interactive = typeof onClick === 'function'
    const body = (
      <>
        {interactive && <MetricNavAffordance />}
        <div className="relative z-10 flex min-w-0 items-center gap-2 pr-5">
          <span className={cx('shrink-0', iconToneClass[tone])}>{icon}</span>
          <span className="min-w-0 truncate text-[12.5px] font-medium text-lx-secondary">{label}</span>
        </div>
        <div className="relative z-10 mt-2.5 flex min-w-0 items-baseline gap-2 pr-5">
          <span
            className="shrink-0 font-display text-[28px] font-semibold tabular-nums tracking-tight leading-none text-lx"
            title={value}
          >
            {value}
          </span>
          {detail && (
            <span className="min-w-0 truncate text-xs text-lx-muted" title={detail}>
              {detail}
            </span>
          )}
        </div>
      </>
    )

    const shellClass = cx(
      'lx-sheet group relative min-w-0 overflow-hidden px-[18px] py-4 text-left transition-colors duration-200 md:px-6',
      interactive && 'w-full cursor-pointer hover:border-lx-hover',
    )

    if (interactive) {
      return (
        <motion.button
          type="button"
          onClick={onClick}
          className={shellClass}
          whileHover={cardHover}
          whileTap={cardTap}
          transition={controlTransition}
        >
          {body}
        </motion.button>
      )
    }

    return (
      <div className={shellClass}>{body}</div>
    )
  }

  return (
    <div className="min-w-0 rounded-lx-sm border border-lx bg-lx-surface px-3 py-2">
      <div className="flex items-center gap-2">
        <span className={cx('shrink-0', iconToneClass[tone])}>{icon}</span>
        <span className="min-w-0 truncate text-[11px] text-lx-muted">{label}</span>
      </div>
      <div className="mt-1 truncate font-display text-base font-semibold tabular-nums text-lx" title={value}>
        {value}
      </div>
      {detail && (
        <div className="mt-0.5 truncate text-[11px] text-lx-muted" title={detail}>
          {detail}
        </div>
      )}
    </div>
  )
}

export function ActionTile({
  icon,
  label,
  detail,
  onClick,
  disabled = false,
}: {
  icon: ReactNode
  label: string
  detail: string
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <motion.button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="group rounded-lx-sm border border-lx bg-lx-surface px-4 py-3.5 text-left transition-colors hover:border-lx-accent disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-lx"
      whileTap={disabled ? undefined : cardTap}
      transition={controlTransition}
    >
      <div className="flex items-center gap-2 text-[13px] font-semibold text-lx">
        <span className="shrink-0 text-lx-muted transition-colors group-hover:text-lx-accent">{icon}</span>
        <span className="min-w-0 truncate">{label}</span>
      </div>
      <div className="mt-1.5 text-xs leading-5 text-lx-muted">{detail}</div>
    </motion.button>
  )
}
