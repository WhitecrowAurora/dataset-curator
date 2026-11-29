import { FormSections } from '../components/ui/FormSections'
import { Dedup } from './Dedup'
import { Downloads } from './Downloads'

export function PrepHub({
  tab,
  onTab,
}: {
  tab: 'dedup' | 'downloads'
  onTab: (tab: 'dedup' | 'downloads') => void
}) {
  return (
    <div className="mx-auto lx-page-enter flex max-w-6xl flex-col gap-3.5">
      <FormSections
        label="素材准备"
        value={tab}
        onChange={(id) => onTab(id as 'dedup' | 'downloads')}
        sections={[
          { id: 'dedup', title: '素材查重', content: <Dedup embedded /> },
          { id: 'downloads', title: '分片下载', content: <Downloads embedded /> },
        ]}
      />
    </div>
  )
}
