import { FormSections } from '../components/ui/FormSections'
import { TagManage } from './TagManage'
import { Tools } from './Tools'

export function ArtifactTools({
  tab,
  onTab,
}: {
  tab: 'tag-manage' | 'tools'
  onTab: (tab: 'tag-manage' | 'tools') => void
}) {
  return (
    <div className="mx-auto lx-page-enter flex max-w-6xl flex-col gap-3.5">
      <FormSections
        label="产物整理"
        value={tab}
        onChange={(id) => onTab(id as 'tag-manage' | 'tools')}
        sections={[
          { id: 'tag-manage', title: 'JSON 合并', content: <TagManage embedded /> },
          { id: 'tools', title: 'JSONL 标签清洗', content: <Tools embedded /> },
        ]}
      />
    </div>
  )
}
