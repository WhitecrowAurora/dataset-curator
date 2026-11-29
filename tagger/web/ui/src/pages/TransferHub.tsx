import { FormSections } from '../components/ui/FormSections'
import { Manifests } from './Manifests'
import { Upload } from './Upload'

export function TransferHub({
  tab,
  onTab,
}: {
  tab: 'upload' | 'manifests'
  onTab: (tab: 'upload' | 'manifests') => void
}) {
  return (
    <div className="mx-auto lx-page-enter flex max-w-6xl flex-col gap-3.5">
      <FormSections
        label="回传与清单"
        value={tab}
        onChange={(id) => onTab(id as 'upload' | 'manifests')}
        sections={[
          { id: 'upload', title: '产物回传', content: <Upload embedded /> },
          { id: 'manifests', title: '打标清单', content: <Manifests embedded /> },
        ]}
      />
    </div>
  )
}
