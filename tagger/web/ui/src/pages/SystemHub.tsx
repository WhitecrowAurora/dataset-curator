import { ShieldCheck } from 'lucide-react'
import { FormSections } from '../components/ui/FormSections'
import { Deps } from './Deps'
import { Settings } from './Settings'

export function SystemHub({
  tab,
  onTab,
  progressInterval,
  onProgressInterval,
  onOpenSelfCheck,
}: {
  tab: 'settings' | 'deps'
  onTab: (tab: 'settings' | 'deps') => void
  progressInterval: number
  onProgressInterval: (ms: number) => void
  onOpenSelfCheck: () => void
}) {
  return (
    <div className="mx-auto lx-page-enter flex max-w-6xl flex-col gap-3.5">
      <FormSections
        label="系统与环境"
        value={tab}
        onChange={(id) => onTab(id as 'settings' | 'deps')}
        trailing={
          <button
            type="button"
            className="lx-btn-ghost inline-flex shrink-0 items-center gap-1.5 text-xs"
            onClick={onOpenSelfCheck}
          >
            <ShieldCheck size={14} />
            部署自检
          </button>
        }
        sections={[
          {
            id: 'settings',
            title: '偏好与磁盘设置',
            content: (
              <Settings
                embedded
                progressInterval={progressInterval}
                onProgressInterval={onProgressInterval}
              />
            ),
          },
          {
            id: 'deps',
            title: '依赖检测',
            content: <Deps embedded />,
          },
        ]}
      />
    </div>
  )
}
