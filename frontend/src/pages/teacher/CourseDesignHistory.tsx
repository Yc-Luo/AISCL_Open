import { useEffect, useState } from 'react'
import { isAxiosError } from 'axios'
import { History } from 'lucide-react'
import { Button } from '../../components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from '../../components/ui/dialog'
import { courseService, type DesignRevisionInfo, type DesignSnapshot, type LearningDesign, type LearningDesignRole } from '../../services/api/course'

const shortRevision = (revision: string) => revision.slice(0, 8)
export const designTimestamp = (value: string) => new Date(value).toLocaleString('zh-CN')

type Props = {
  courseId: string
  current: DesignSnapshot
  dirty: boolean
  modeName: (mode: LearningDesign['orchestration_mode']) => string
  roleName: (role: LearningDesignRole) => string
  modelName: (id?: string | null) => string
  onRestored: (design: DesignSnapshot) => void
}

export default function CourseDesignHistory(props: Props) {
  const [open, setOpen] = useState(false)
  const [restoring, setRestoring] = useState(false)
  return (
    <Dialog open={open} onOpenChange={value => { if (!restoring) setOpen(value) }}>
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline" className="gap-1.5"><History size={15} aria-hidden="true" />版本历史</Button>
      </DialogTrigger>
      {open && <HistoryDialog {...props} restoring={restoring} setRestoring={setRestoring} onRestored={design => {
        props.onRestored(design)
        setOpen(false)
      }} />}
    </Dialog>
  )
}

function HistoryDialog(props: Props & { restoring: boolean; setRestoring: (value: boolean) => void }) {
  const { courseId, current, dirty, restoring, setRestoring, onRestored } = props
  const [revisions, setRevisions] = useState<DesignRevisionInfo[]>([])
  const [skip, setSkip] = useState(0)
  const [nextSkip, setNextSkip] = useState<number | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState(false)
  const [selected, setSelected] = useState('')
  const [comparison, setComparison] = useState<DesignSnapshot | null>(null)
  const [comparisonError, setComparisonError] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [restoreError, setRestoreError] = useState('')

  useEffect(() => {
    let active = true
    courseService.listLearningDesignRevisions(courseId, skip).then(({ revisions: rows, next_skip }) => {
      if (!active) return
      setRevisions(values => [...values, ...rows.filter(row => !values.some(value => value.revision === row.revision))])
      setNextSkip(next_skip)
      setLoading(false)
    }, () => {
      if (active) { setListError(true); setLoading(false) }
    })
    return () => { active = false }
  }, [courseId, skip, attempt])

  useEffect(() => {
    if (!selected) return
    let active = true
    courseService.getLearningDesignRevision(courseId, selected).then(result => {
      if (active) setComparison(result)
    }, () => { if (active) setComparisonError(true) })
    return () => { active = false }
  }, [courseId, selected])

  async function restore() {
    if (!comparison || comparison.revision !== selected || dirty || restoring) return
    setRestoring(true)
    setRestoreError('')
    try {
      onRestored(await courseService.restoreLearningDesignRevision(courseId, selected, current.revision))
    } catch (error) {
      const status = isAxiosError(error) ? error.response?.status : undefined
      setRestoreError(status === 409 ? '班级方案已变化，请重新加载后再恢复。'
        : status === 422 ? '历史版本引用的模型已不可用，未执行恢复。'
          : '未能恢复学习设计，请重试。')
    } finally {
      setRestoring(false)
    }
  }

  return (
    <DialogContent className="max-h-[90vh] w-[calc(100%_-_2rem)] max-w-3xl overflow-y-auto rounded-lg">
      <DialogTitle className="pr-6">班级学习设计版本</DialogTitle>
      <DialogDescription>恢复会保存为一个新班级版本，现有小组继续使用各自已应用的版本。</DialogDescription>
      <ul className="max-h-52 divide-y divide-slate-200 overflow-y-auto">
        {revisions.map(row => {
          const isCurrent = row.revision === current.revision
          return (
            <li key={row.revision} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
              <div className="min-w-0">
                <p className="font-medium"><code title={row.revision}>{shortRevision(row.revision)}</code>{isCurrent ? ' · 当前班级版本' : ''}</p>
                <p className="break-words text-xs text-slate-600">
                  {row.published_at ? designTimestamp(row.published_at) : '发布时间未记录'} · {props.modeName(row.orchestration_mode)}
                  {row.restored_from ? ` · 恢复自 ${shortRevision(row.restored_from)}` : ''}
                </p>
              </div>
              {!isCurrent && <Button type="button" size="sm" variant="outline" aria-pressed={selected === row.revision}
                disabled={restoring} onClick={() => {
                  if (selected !== row.revision) {
                    setComparison(null); setComparisonError(false); setSelected(row.revision)
                  }
                  setConfirming(false); setRestoreError('')
                }}>对比 {shortRevision(row.revision)}</Button>}
            </li>
          )
        })}
      </ul>
      {loading && <p role="status" className="text-sm">正在加载版本…</p>}
      {!loading && !listError && revisions.length === 1 && <p className="text-sm text-slate-600">尚无更早的版本。</p>}
      {listError && <div className="flex flex-wrap items-center gap-2 text-sm">
        <p role="alert">无法加载版本。</p><Button type="button" size="sm" variant="outline"
          onClick={() => { setListError(false); setLoading(true); setAttempt(value => value + 1) }}>重试</Button>
      </div>}
      {!loading && !listError && nextSkip !== null && <Button type="button" size="sm" variant="outline" disabled={restoring}
        onClick={() => { setLoading(true); setSkip(nextSkip) }}>加载更多版本</Button>}
      {selected && !comparison && <p role={comparisonError ? 'alert' : 'status'} className="text-sm">
        {comparisonError ? '无法读取对比版本，请关闭后重试。' : '正在加载对比内容…'}
      </p>}
      {comparison?.revision === selected && <section aria-label="方案差异" className="min-w-0 space-y-3 border-t border-slate-200 pt-3">
        <h3 className="text-sm font-semibold">方案差异</h3>
        <DesignComparison {...props} previous={comparison} />
        {dirty && <p className="text-sm text-slate-600">请先处理未保存的修改，再恢复历史版本。</p>}
        {confirming && <p className="text-sm">确认将 {shortRevision(selected)} 恢复为新的班级方案版本？</p>}
        <div className="flex flex-wrap justify-end gap-2">
          {confirming && <Button type="button" variant="outline" size="sm" disabled={restoring}
            onClick={() => { setConfirming(false); setRestoreError('') }}>取消恢复</Button>}
          <Button type="button" size="sm" disabled={dirty || restoring}
            onClick={() => confirming ? void restore() : setConfirming(true)}>
            {restoring ? '正在恢复…' : confirming ? '确认恢复' : '恢复为新版本'}
          </Button>
        </div>
        {restoreError && <p role="alert" className="text-sm text-red-700">{restoreError}</p>}
      </section>}
    </DialogContent>
  )
}

function DesignComparison({ current, previous, modeName, roleName, modelName }: Props & { previous: DesignSnapshot }) {
  const model = (design: DesignSnapshot) => design.model_assignments?.default_model_id
  const roleText = (design: DesignSnapshot, role?: LearningDesignRole) => {
    if (!role) return '未配置'
    const override = design.model_assignments?.role_model_ids[role.id]
    return [roleName(role), role.enabled ? '启用' : '停用',
      'routing_anchor' in role ? `路由：${roleName({ id: role.routing_anchor, enabled: true, prompt: '' })}` : '',
      override ? `模型：${modelName(override)}` : '模型：跟随班级默认', role.prompt || '沿用平台提示词'].filter(Boolean).join('\n')
  }
  const roles = new Set([...current.roles.map(role => role.id), ...previous.roles.map(role => role.id)])
  const rows: { key: string; title: string; before: string; after: string }[] = [
    { key: 'mode', title: '编排方式', before: modeName(current.orchestration_mode), after: modeName(previous.orchestration_mode) },
    { key: 'model', title: '班级默认模型', before: modelName(model(current)), after: modelName(model(previous)) },
    { key: 'order', title: '角色顺序', before: current.roles.map(roleName).join('、'), after: previous.roles.map(roleName).join('、') },
  ]
  for (const id of roles) {
    const before = current.roles.find(role => role.id === id)
    const after = previous.roles.find(role => role.id === id)
    const role = before ?? after
    if (role) rows.push({ key: id, title: roleName(role), before: roleText(current, before), after: roleText(previous, after) })
  }
  for (const stage of current.stages) {
    const selected = previous.stages.find(item => item.id === stage.id)
    const text = (item: typeof stage) => `${item.name}\n${item.activity_guidance || '无活动建议'}`
    rows.push({ key: stage.id, title: stage.name, before: text(stage), after: selected ? text(selected) : '未配置' })
  }
  const changes = rows.filter(row => row.before !== row.after)
  return changes.length === 0 ? <p className="text-sm text-slate-600">两版配置相同。</p> : (
    <dl className="max-h-80 divide-y divide-slate-200 overflow-y-auto text-sm">
      {changes.map(change => (
        <div key={change.key} className="space-y-1 py-2">
          <dt className="font-medium">{change.title}</dt>
          <dd className="grid gap-2 sm:grid-cols-2">
            <div className="min-w-0"><p className="text-xs text-slate-600">当前班级版本</p><p className="whitespace-pre-wrap break-words">{change.before}</p></div>
            <div className="min-w-0"><p className="text-xs text-slate-600">所选历史版本</p><p className="whitespace-pre-wrap break-words">{change.after}</p></div>
          </dd>
        </div>
      ))}
    </dl>
  )
}
