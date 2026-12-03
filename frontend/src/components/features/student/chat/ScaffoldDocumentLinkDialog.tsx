import { useEffect, useState, type FormEvent } from 'react'
import { Button } from '../../../ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '../../../ui/dialog'
import { chatService, type ScaffoldDocumentVersion } from '../../../../services/api/chat'

export default function ScaffoldDocumentLinkDialog({ projectId, messageId, onClose, onLinked }: {
  projectId: string
  messageId: string
  onClose: () => void
  onLinked: () => void
}) {
  const [versions, setVersions] = useState<ScaffoldDocumentVersion[] | null>(null)
  const [revisionId, setRevisionId] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [loadingError, setLoadingError] = useState(false)
  const [saveError, setSaveError] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    chatService.getScaffoldDocumentVersions(projectId, messageId, controller.signal).then(rows => {
      if (!controller.signal.aborted) setVersions(rows)
    }, () => {
      if (!controller.signal.aborted) setLoadingError(true)
    })
    return () => controller.abort()
  }, [projectId, messageId, attempt])

  const available = versions?.filter(version => !version.linked) ?? []
  const linked = versions?.filter(version => version.linked) ?? []

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving || !available.some(version => version.revision_id === revisionId)) return
    setSaving(true)
    setSaveError(false)
    try {
      await chatService.linkScaffoldDocumentVersion(projectId, messageId, revisionId)
      onLinked()
    } catch {
      setSaveError(true)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !saving) onClose() }}>
      <DialogContent className="max-h-[90vh] w-[calc(100%_-_2rem)] overflow-y-auto rounded-lg">
        <DialogTitle className="pr-6">关联共享文档版本</DialogTitle>
        <DialogDescription>只记录这条消息与你选择的保存版本有关，不标记为采纳。</DialogDescription>
        {!versions && !loadingError && <p role="status" className="text-sm">正在加载可关联版本…</p>}
        {loadingError && <div className="flex flex-wrap items-center gap-2 text-sm">
          <p role="alert">无法载入可关联版本。</p>
          <Button size="sm" variant="outline" onClick={() => { setLoadingError(false); setAttempt(value => value + 1) }}>重试</Button>
        </div>}
        {versions && !versions.length && <p className="text-sm text-slate-600">这条 AI 消息之后，暂无由你保存的共享文档版本。</p>}
        {linked.length > 0 && <section aria-label="已关联版本" className="min-w-0 space-y-1 text-sm">
          <h3 className="font-medium">已关联</h3>
          <ul className="max-h-32 list-disc overflow-y-auto pl-5">
            {linked.map(version => <li className="break-words" key={version.revision_id}>{version.document_title} · 版本 {version.version_number}</li>)}
          </ul>
        </section>}
        {available.length > 0 && <form onSubmit={submit} className="min-w-0 space-y-3">
          <label className="grid min-w-0 gap-1 text-sm font-medium">保存版本
            <select value={revisionId} disabled={saving} onChange={event => { setRevisionId(event.target.value); setSaveError(false) }}
              className="w-full min-w-0 rounded-md border border-slate-300 px-2 py-2">
              <option value="">请选择共享文档的保存版本</option>
              {available.map(version => <option key={version.revision_id} value={version.revision_id}>
                {version.document_title} · 版本 {version.version_number} · {new Date(version.saved_at).toLocaleString('zh-CN')}
              </option>)}
            </select>
          </label>
          {saveError && <p role="alert" className="text-sm text-red-700">未能关联该版本，请重试。</p>}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" size="sm" variant="outline" disabled={saving} onClick={onClose}>取消</Button>
            <Button type="submit" size="sm" disabled={!revisionId || saving}>{saving ? '正在关联…' : '确认关联'}</Button>
          </div>
        </form>}
      </DialogContent>
    </Dialog>
  )
}
