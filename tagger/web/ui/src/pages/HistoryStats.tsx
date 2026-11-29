import { FormSections } from '../components/ui/FormSections'
import { History } from './History'
import { Stats } from './Stats'

export function HistoryStats({
  tab,
  onTab,
  currentId,
  onOpenRun,
  onOpenResults,
}: {
  tab: 'history' | 'stats'
  onTab: (tab: 'history' | 'stats') => void
  currentId: string
  onOpenRun: (id: string) => void
  onOpenResults: (id: string) => void
}) {
  return (
    <div className="mx-auto lx-page-enter flex max-w-6xl flex-col gap-3.5">
      <FormSections
        label="历史与统计"
        value={tab}
        onChange={(id) => onTab(id as 'history' | 'stats')}
        sections={[
          {
            id: 'history',
            title: '历史任务',
            content: (
              <History
                embedded
                currentId={currentId}
                onOpenRun={onOpenRun}
                onOpenResults={onOpenResults}
              />
            ),
          },
          {
            id: 'stats',
            title: '质检统计',
            content: <Stats embedded />,
          },
        ]}
      />
    </div>
  )
}
