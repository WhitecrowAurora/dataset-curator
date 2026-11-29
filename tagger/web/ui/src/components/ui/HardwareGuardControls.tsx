import { useEffect, useState } from 'react'
import { CloudOff, Cpu } from 'lucide-react'
import { ToggleRow } from './controls'
import { SettingRow } from './launcher'

function GuardKnob({
  label,
  hint,
  suffix,
  value,
  min,
  max,
  step,
  disabled = false,
  onChange,
}: {
  label: string
  hint?: string
  suffix?: string
  value: number
  min: number
  max: number
  step: number
  disabled?: boolean
  onChange: (v: number) => void
}) {
  const [draft, setDraft] = useState(String(value))
  useEffect(() => setDraft(String(value)), [value])

  const commit = (raw: string) => {
    const n = Number(raw)
    if (raw.trim() === '' || !Number.isFinite(n)) {
      setDraft(String(value))
      return
    }
    const clamped = Math.min(max, Math.max(min, n))
    setDraft(String(clamped))
    if (clamped !== value) onChange(clamped)
  }

  return (
    <label className="flex flex-col gap-1">
      <span className="flex items-center justify-between gap-2 text-[11px] text-lx-secondary">
        <span className="truncate">{label}</span>
        <span className="flex shrink-0 items-baseline gap-1">
          <input
            type="number"
            className="lx-input w-20 px-1.5 py-1 text-right font-mono text-[11px] tabular-nums"
            min={min}
            max={max}
            step={step}
            disabled={disabled}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={(e) => commit(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commit((e.target as HTMLInputElement).value)
            }}
            aria-label={label}
          />
          {suffix && <span className="text-[10px] text-lx-dim">{suffix}</span>}
        </span>
      </span>
      {hint && <span className="text-[10px] leading-snug text-lx-dim">{hint}</span>}
    </label>
  )
}

/** 硬件保护开关与占空比 / 温度 / PID 阈值面板，「新建任务」与「调度中心」共用。 */
export function HardwareGuardControls({
  guard,
  onGuard,
  guardPolicy,
  onPolicy,
  defaultsGuard,
  disabled = false,
  policyTitle = '阈值',
  hideDuty = false,
}: {
  guard: boolean
  onGuard: (v: boolean) => void
  guardPolicy: Record<string, number>
  onPolicy: (next: Record<string, number>) => void
  defaultsGuard?: Record<string, number> | null
  disabled?: boolean
  policyTitle?: string
  hideDuty?: boolean
}) {
  const val = (key: string, fallback: number) =>
    guardPolicy[key] ?? defaultsGuard?.[key] ?? fallback
  const setKnob = (key: string, value: number) =>
    onPolicy({ ...(defaultsGuard ?? {}), ...guardPolicy, [key]: value })
  const dutyDisplay = guardPolicy.duty_cycle ?? defaultsGuard?.duty_cycle

  return (
    <>
      <SettingRow
        label="硬件保护"
        icon={guard ? <Cpu size={14} /> : <CloudOff size={14} />}
      >
        <ToggleRow
          checked={guard}
          onChange={onGuard}
          disabled={disabled}
          label="按占空比与温度限流"
        />
      </SettingRow>

      {guard && (
        <div className="border-b border-lx py-3.5 last:border-b-0">
          <div className="mb-2.5 flex items-center justify-between gap-3">
            <span className="text-xs font-medium text-lx-secondary">
              {policyTitle}
            </span>
            <button
              type="button"
              className="lx-btn-ghost px-2 py-1 text-[11px]"
              disabled={disabled || !defaultsGuard}
              onClick={() => onPolicy({ ...(defaultsGuard ?? {}) })}
            >
              恢复默认
            </button>
          </div>

          {!hideDuty && <label className="mb-3 flex flex-col gap-1.5">
            <span className="flex items-baseline justify-between gap-2 text-[11px] text-lx-secondary">
              <span>占空比</span>
              <span className="font-mono tabular-nums text-lx">
                {dutyDisplay != null ? dutyDisplay.toFixed(2) : '—'}
                <span className="ml-1 text-[10px] text-lx-dim">
                  {dutyDisplay != null
                    ? `（空闲 ${Math.round((1 - dutyDisplay) * 100)}%）`
                    : ''}
                </span>
              </span>
            </span>
            <input
              type="range"
              className="lx-slider"
              min={0.2}
              max={1}
              step={0.05}
              disabled={disabled}
              value={val('duty_cycle', 0.7)}
              onChange={(e) => setKnob('duty_cycle', Number(e.target.value))}
              aria-label="占空比"
            />
          </label>}

          <div className="grid gap-x-6 gap-y-2.5 sm:grid-cols-2">
            <GuardKnob
              label="温度闭环目标"
              suffix="°C"
              min={0}
              max={95}
              step={1}
              disabled={disabled}
              value={val('target_temp_c', 0)}
              onChange={(v) => setKnob('target_temp_c', v)}
              hint="0 = 关闭闭环"
            />
            <GuardKnob
              label="警告温度"
              suffix="°C"
              min={30}
              max={100}
              step={1}
              disabled={disabled}
              value={val('temp_warn_c', 72)}
              onChange={(v) => setKnob('temp_warn_c', v)}
            />
            <GuardKnob
              label="熔断温度"
              suffix="°C"
              min={40}
              max={110}
              step={1}
              disabled={disabled}
              value={val('temp_cutoff_c', 82)}
              onChange={(v) => setKnob('temp_cutoff_c', v)}
            />
            <GuardKnob
              label="恢复温度"
              suffix="°C"
              min={30}
              max={105}
              step={1}
              disabled={disabled}
              value={val('temp_resume_c', 70)}
              onChange={(v) => setKnob('temp_resume_c', v)}
              hint="需低于熔断温度"
            />
            <GuardKnob
              label="连续运行"
              suffix="分钟"
              min={0}
              max={1440}
              step={10}
              disabled={disabled}
              value={val('continuous_minutes', 0)}
              onChange={(v) => setKnob('continuous_minutes', v)}
              hint="0 = 不限"
            />
            <GuardKnob
              label="单次休息"
              suffix="分钟"
              min={0}
              max={240}
              step={1}
              disabled={disabled}
              value={val('rest_minutes', 5)}
              onChange={(v) => setKnob('rest_minutes', v)}
            />
          </div>

          <details className="mt-3 border-t border-lx pt-3">
            <summary className="cursor-pointer select-none text-[11px] uppercase tracking-wide text-lx-muted hover:text-lx-secondary">
              闭环 PID 细调
            </summary>
            <div className="mt-2.5 grid gap-x-6 gap-y-2.5 sm:grid-cols-2">
              <GuardKnob
                label="比例 kp"
                min={0}
                max={1}
                step={0.01}
                disabled={disabled}
                value={val('kp', 0.04)}
                onChange={(v) => setKnob('kp', v)}
              />
              <GuardKnob
                label="积分 ki"
                min={0}
                max={0.5}
                step={0.001}
                disabled={disabled}
                value={val('ki', 0.004)}
                onChange={(v) => setKnob('ki', v)}
              />
              <GuardKnob
                label="死区"
                suffix="°C"
                min={0.5}
                max={10}
                step={0.5}
                disabled={disabled}
                value={val('temp_deadband_c', 2)}
                onChange={(v) => setKnob('temp_deadband_c', v)}
              />
              <GuardKnob
                label="最低占空比"
                min={0.02}
                max={1}
                step={0.02}
                disabled={disabled}
                value={val('min_duty', 0.2)}
                onChange={(v) => setKnob('min_duty', v)}
              />
              <GuardKnob
                label="单次让步上限"
                suffix="秒"
                min={1}
                max={120}
                step={1}
                disabled={disabled}
                value={val('max_sleep_s', 30)}
                onChange={(v) => setKnob('max_sleep_s', v)}
              />
            </div>
          </details>
        </div>
      )}
    </>
  )
}
