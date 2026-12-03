import { useCallback, useEffect, useId, useState, type FormEvent } from 'react'
import { isAxiosError } from 'axios'
import { ChevronDown, Plus, RotateCcw, Save, Trash2, Users } from 'lucide-react'
import { Button } from '../../components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from '../../components/ui/dialog'
import { courseService, type BuiltinLearningDesignRole, type BuiltinRoleId, type CustomLearningDesignRole, type DesignSnapshot, type LearningDesign, type LearningDesignGroup, type LearningDesignModelAssignments, type LearningDesignModelOption, type LearningDesignRole, type StageItem } from '../../services/api/course'
import CourseDesignHistory, { designTimestamp } from './CourseDesignHistory'
import TeacherModelConnections from './TeacherModelConnections'

const roles: { id: BuiltinRoleId; label: string; example: string }[] = [
  { id: 'evidence_researcher', label: '资料研究员', example: '示例：请帮助小组核对资料来源，指出还需要补充的证据。' },
  { id: 'viewpoint_challenger', label: '观点挑战者', example: '示例：请针对小组的解释提出反例，引导成员检验原有假设。' },
  { id: 'feedback_prompter', label: '反馈追问者', example: '示例：请基于小组当前论证提出一项具体的修改建议和一个追问。' },
  { id: 'problem_progressor', label: '问题推进者', example: '示例：请帮助小组明确当前问题，邀请成员提出下一步行动。' },
]
const maxCustomRoles = 6
const maxRolePromptLength = 2500

const stages: { id: StageItem['id']; label: string; example: string }[] = [
  { id: 'problem_construction', label: '问题构建', example: '示例：从任务情境中提出候选问题，与同伴商定共同探究的问题。' },
  { id: 'meaning_exploration', label: '意义探索', example: '示例：分工查找资料，记录来源并比较不同证据能够支持的解释。' },
  { id: 'explanation_integration', label: '解释整合', example: '示例：比较组内解释，整合可用证据并记录尚未解决的分歧。' },
  { id: 'application_solution', label: '应用解决', example: '示例：将共同解释用于设计方案，依据任务约束检验并修订方案。' },
]

const modes = {
  adaptive: '自适应协作',
  single: '单角色回应',
  parallel: '多角色并行',
  debate: '多角色辩论',
  pipeline: '多角色接力',
}
const field = 'w-full min-w-0 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-sm placeholder:text-slate-500 focus:placeholder:text-transparent'
type Notice = { message: string; error?: boolean }
type DesignDraft = LearningDesign & { model_assignments: LearningDesignModelAssignments }
type ModelCatalog = { status: 'loading' | 'error' } | { status: 'ready'; models: LearningDesignModelOption[] }

function defaultRole(id: BuiltinRoleId): BuiltinLearningDesignRole {
  return { id, enabled: true, prompt: '' }
}

function isCustomRole(role: LearningDesignRole): role is CustomLearningDesignRole {
  return 'routing_anchor' in role
}

function customRoleId(): CustomLearningDesignRole['id'] {
  const bytes = crypto.getRandomValues(new Uint8Array(8))
  return `custom_${Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')}`
}

function withCurrentRoleModels(draft: DesignDraft): DesignDraft {
  const { default_model_id, role_model_ids } = draft.model_assignments
  return {
    ...draft,
    model_assignments: {
      default_model_id,
      role_model_ids: Object.fromEntries(draft.roles.flatMap(({ id }) =>
        role_model_ids[id] ? [[id, role_model_ids[id]]] : [])),
    },
  }
}

function assignedModelIds(assignments: LearningDesign['model_assignments']): string[] {
  if (!assignments) return []
  const roleIds = Object.values(assignments.role_model_ids)
  return assignments.default_model_id ? [assignments.default_model_id, ...roleIds] : roleIds
}

function editorValues(snapshot: DesignSnapshot | null): DesignDraft {
  return withCurrentRoleModels({
    roles: [
      ...roles.map(({ id }) => {
        const saved = snapshot?.roles.find(role => role.id === id)
        return saved ? { id, enabled: saved.enabled, prompt: saved.prompt } : defaultRole(id)
      }),
      ...(snapshot?.roles.filter(isCustomRole) ?? []),
    ],
    orchestration_mode: snapshot?.orchestration_mode ?? 'adaptive',
    stages: stages.map(({ id, label }) => {
      const saved = snapshot?.stages.find(stage => stage.id === id)
      return { id, name: saved?.name === label ? '' : saved?.name ?? '', activity_guidance: saved?.activity_guidance ?? '' }
    }),
    model_assignments: snapshot?.model_assignments ?? { default_model_id: null, role_model_ids: {} },
  })
}

function ModelSelect({ label, inherited, value, catalog, onChange }: {
  label: string
  inherited: string
  value: string
  catalog: ModelCatalog
  onChange: (value: string) => void
}) {
  const models = catalog.status === 'ready' ? catalog.models : []
  const unmatched = !!value && !models.some(model => model.id === value)
  return (
    <label className="block text-sm font-medium">{label}
      <select className={`${field} mt-1`} value={value} onChange={event => onChange(event.target.value)}
        aria-invalid={unmatched && catalog.status === 'ready'} disabled={catalog.status !== 'ready' && !value}>
        <option value="">{inherited}</option>
        {unmatched && <option value={value} disabled>{catalog.status === 'ready' ? '原选模型已不可用' : '原选模型待核验'}</option>}
        {models.map(model => <option key={model.id} value={model.id}>{model.name}</option>)}
      </select>
    </label>
  )
}

export default function CourseLearningDesign({ courseId }: { courseId: string }) {
  const panelId = useId()
  const [expanded, setExpanded] = useState(false)
  const [started, setStarted] = useState(false)

  return (
    <section className="border-b border-slate-200 pb-3">
      <h2>
        <button type="button" aria-expanded={expanded} aria-controls={panelId}
          className="flex w-full items-center justify-between gap-2 py-2 text-left font-semibold hover:text-indigo-700"
          onClick={() => { setExpanded(!expanded); setStarted(true) }}>
          班级学习设计 <ChevronDown size={18} aria-hidden="true" className={`shrink-0 ${expanded ? 'rotate-180' : ''}`} />
        </button>
      </h2>
      <div id={panelId} hidden={!expanded}>
        {started && <DesignEditor key={courseId} courseId={courseId} />}
      </div>
    </section>
  )
}

function DesignEditor({ courseId }: { courseId: string }) {
  const formId = useId()
  const [load, setLoad] = useState<'loading' | 'error' | 'ready'>('loading')
  const [attempt, setAttempt] = useState(0)
  const [saved, setSaved] = useState<DesignSnapshot | null>(null)
  const [draft, setDraft] = useState(() => editorValues(null))
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [catalog, setCatalog] = useState<ModelCatalog>({ status: 'loading' })
  const [catalogAttempt, setCatalogAttempt] = useState(0)
  const savedValues = editorValues(saved)
  const savedModelIds = assignedModelIds(saved?.model_assignments)
  const orphans = savedModelIds.length !== assignedModelIds(savedValues.model_assignments).length
  const dirty = orphans || JSON.stringify(draft) !== JSON.stringify(savedValues)
  const modelIds = assignedModelIds(draft.model_assignments)
  const modelsValid = !modelIds.length || (catalog.status === 'ready'
    && modelIds.every(id => catalog.models.some(model => model.id === id)))
  const hasEnabledRole = draft.roles.some(role => role.enabled)
  const customRoles = draft.roles.filter(isCustomRole)
  const customNames = customRoles.map(role => role.name.trim().toLowerCase())
  const customErrors = customRoles.map((role, index) => {
    const name = role.name.trim()
    const nameKey = customNames[index]
    const nameError = !name || [...name].length > 40 || /[\r\n\v\f\u0085\u2028\u2029]/.test(role.name)
      ? '请输入 1–40 个字符的单行名称。'
      : roles.some(({ label }) => label.toLowerCase() === nameKey)
        || customNames.some((other, i) => i !== index && other === nameKey)
        ? '角色名称不可与内置或其他自定义角色重复。'
        : ''
    const promptError = !role.prompt.trim() || role.prompt.length > maxRolePromptLength
      ? '请输入非空提示词，最多 2500 个字符。'
      : ''
    return { nameError, promptError }
  })
  const canSave = !saving && hasEnabledRole && customRoles.length <= maxCustomRoles
    && !customErrors.some(({ nameError, promptError }) => nameError || promptError)
    && modelsValid && (!saved || dirty)

  useEffect(() => {
    let active = true
    courseService.getLearningDesign(courseId).then(design => {
      if (!active) return
      setSaved(design)
      setDraft(editorValues(design))
      setLoad('ready')
    }, () => { if (active) setLoad('error') })
    return () => { active = false }
  }, [courseId, attempt])

  useEffect(() => {
    let active = true
    courseService.getLearningDesignModels(courseId).then(models => {
      if (active) setCatalog({ status: 'ready', models })
    }, () => { if (active) setCatalog({ status: 'error' }) })
    return () => { active = false }
  }, [courseId, catalogAttempt])

  const reloadModelCatalog = useCallback(() => {
    setCatalog({ status: 'loading' })
    setCatalogAttempt(current => current + 1)
  }, [])

  function edit(update: (current: DesignDraft) => DesignDraft) {
    setDraft(current => withCurrentRoleModels(update(current)))
    setNotice(null)
  }

  function withRoleModel(current: DesignDraft, id: string, modelId: string): DesignDraft {
    const role_model_ids = { ...current.model_assignments.role_model_ids }
    if (modelId) role_model_ids[id] = modelId
    else delete role_model_ids[id]
    return { ...current, model_assignments: { ...current.model_assignments, role_model_ids } }
  }

  function editRole(id: LearningDesignRole['id'], patch: Partial<Omit<CustomLearningDesignRole, 'id'>>, resetModel = false) {
    edit(current => ({
      ...(resetModel ? withRoleModel(current, id, '') : current),
      roles: current.roles.map(role => role.id === id ? { ...role, ...patch } : role),
    }))
  }

  function roleModelSelect(id: LearningDesignRole['id'], label: string) {
    return <ModelSelect label={`${label}模型`} inherited="跟随班级默认" catalog={catalog}
      value={draft.model_assignments.role_model_ids[id] ?? ''}
      onChange={modelId => edit(current => withRoleModel(current, id, modelId))} />
  }

  function addCustomRole() {
    let id = customRoleId()
    while (customRoles.some(role => role.id === id)) id = customRoleId()
    edit(current => current.roles.filter(isCustomRole).length >= maxCustomRoles ? current : ({
      ...current,
      roles: [...current.roles, { id, enabled: true, prompt: '', name: '', routing_anchor: roles[0].id }],
    }))
  }

  function editStage(id: StageItem['id'], patch: Partial<Omit<StageItem, 'id'>>) {
    edit(current => ({ ...current, stages: current.stages.map(stage => stage.id === id ? { ...stage, ...patch } : stage) }))
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setNotice(null)
    try {
      const design = await courseService.saveLearningDesign(courseId, {
        orchestration_mode: draft.orchestration_mode,
        // An explicit blank prompt uses the runtime default without copying system text into the editor.
        roles: draft.roles.map(role => isCustomRole(role) ? { ...role, name: role.name.trim() } : role),
        stages: draft.stages.filter(stage => stage.name !== '' || stage.activity_guidance !== ''),
        ...(modelIds.length || savedModelIds.length ? { model_assignments: draft.model_assignments } : {}),
      }, saved?.revision ?? null)
      if (!design) throw new Error('Missing saved learning design')
      setSaved(design)
      setDraft(editorValues(design))
      setNotice({ message: '班级学习设计已保存，现有小组未更改。' })
    } catch (error) {
      const changed = isAxiosError(error) && error.response?.status === 409
      setNotice({ error: true, message: changed ? '班级方案已在其他位置修改，请重新加载后再编辑。' : '未能确认保存学习设计，请重试。' })
    } finally {
      setSaving(false)
    }
  }

  if (load === 'loading') return <p role="status" className="py-2 text-sm text-slate-600">正在加载学习设计…</p>
  if (load === 'error') return (
    <div className="flex flex-wrap items-center gap-2 py-2">
      <p role="alert" className="text-sm text-red-700">无法加载学习设计。</p>
      <Button type="button" size="sm" variant="outline" onClick={() => {
        setLoad('loading')
        setAttempt(current => current + 1)
      }}>重试加载</Button>
    </div>
  )

  return (
    <div className="space-y-3 pb-2 pt-1">
      <TeacherModelConnections onChanged={reloadModelCatalog} />
      <form id={formId} onSubmit={save}>
        <fieldset disabled={saving} className="min-w-0 space-y-4">
          <fieldset className="min-w-0 space-y-2">
            <legend className="mb-2 text-sm font-semibold">模型设置</legend>
            <div className="grid gap-2 sm:grid-cols-2">
              <ModelSelect label="班级默认模型" inherited="沿用平台模型设置" catalog={catalog}
                value={draft.model_assignments.default_model_id ?? ''}
                onChange={modelId => edit(current => ({ ...current, model_assignments: {
                  ...current.model_assignments, default_model_id: modelId || null,
                } }))} />
            </div>
            {catalog.status === 'loading' && <p role="status" className="text-sm text-slate-600">正在加载可用模型…</p>}
            {catalog.status === 'error' && <div className="flex flex-wrap items-center gap-2">
              <p role="alert" className="text-sm text-red-700">无法加载可用模型。</p>
              <Button type="button" size="sm" variant="outline" onClick={reloadModelCatalog}>重试加载模型</Button>
            </div>}
            {catalog.status === 'ready' && !modelsValid && <p role="alert" className="text-sm text-red-700">原选模型已不可用，请重新选择或清除后再保存或应用。</p>}
            <Button type="button" size="sm" variant="outline" className="whitespace-normal"
              disabled={!Object.keys(draft.model_assignments.role_model_ids).length}
              onClick={() => edit(current => ({ ...current, model_assignments: {
                ...current.model_assignments, role_model_ids: {},
              } }))}>所有角色使用班级默认</Button>
          </fieldset>
          <fieldset className="min-w-0">
            <legend className="mb-2 text-sm font-semibold">AI 角色</legend>
            <div className="grid gap-x-5 gap-y-3 sm:grid-cols-2">
              {roles.map(({ id, label, example }, index) => {
                const role = draft.roles[index]
                return (
                  <div key={id} className="min-w-0 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <label className="flex items-center gap-2 text-sm font-medium">
                        <input type="checkbox" checked={role.enabled} onChange={event => editRole(id, { enabled: event.target.checked })} />
                        {label}
                      </label>
                      <Button type="button" size="icon" variant="ghost" className="h-8 w-8 shrink-0"
                        title={`恢复${label}默认设置`} aria-label={`恢复${label}默认设置`}
                        disabled={role.enabled && !role.prompt && !draft.model_assignments.role_model_ids[id]}
                        onClick={() => editRole(id, { enabled: true, prompt: '' }, true)}>
                        <RotateCcw size={15} aria-hidden="true" />
                      </Button>
                    </div>
                    <textarea aria-label={`${label}提示词`} rows={3} maxLength={maxRolePromptLength} className={field}
                      value={role.prompt} placeholder={example} onChange={event => editRole(id, { prompt: event.target.value })} />
                    {roleModelSelect(id, label)}
                  </div>
                )
              })}
            </div>
            <div className="mt-3 space-y-3 border-t border-slate-200 pt-3">
              <div className="flex flex-wrap items-center gap-2">
                <Button type="button" size="sm" variant="outline" className="gap-1.5"
                  disabled={customRoles.length >= maxCustomRoles} onClick={addCustomRole}>
                  <Plus size={15} aria-hidden="true" />添加自定义角色
                </Button>
                <span className="text-sm text-slate-600">自定义角色 {customRoles.length}/{maxCustomRoles}</span>
              </div>
              {customRoles.map((role, index) => {
                const { nameError, promptError } = customErrors[index]
                const example = roles.find(({ id }) => id === role.routing_anchor)?.example
                const nameErrorId = `${formId}-${role.id}-name-error`
                const promptErrorId = `${formId}-${role.id}-prompt-error`
                return (
                  <fieldset key={role.id} className="min-w-0 space-y-2 border-t border-slate-200 pt-2">
                    <legend className="pr-2 text-sm font-medium">自定义角色 {index + 1}</legend>
                    <div className="grid gap-2 sm:grid-cols-2">
                      <div>
                        <label className="block text-sm font-medium">角色名称
                          <input value={role.name} className={`${field} mt-1`}
                            aria-invalid={!!nameError} aria-describedby={nameError ? nameErrorId : undefined}
                            onChange={event => editRole(role.id, { name: event.target.value })} />
                        </label>
                        {nameError && <span id={nameErrorId} className="mt-1 block text-xs text-red-700">{nameError}</span>}
                      </div>
                      <label className="block text-sm font-medium">路由类别
                        <select value={role.routing_anchor} className={`${field} mt-1`}
                          onChange={event => editRole(role.id, { routing_anchor: event.target.value as BuiltinRoleId })}>
                          {roles.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
                        </select>
                      </label>
                    </div>
                    <div>
                      <label className="block text-sm font-medium">提示词
                        <textarea rows={3} maxLength={maxRolePromptLength} className={`${field} mt-1`}
                          value={role.prompt} placeholder={example}
                          aria-invalid={!!promptError} aria-describedby={promptError ? promptErrorId : undefined}
                          onChange={event => editRole(role.id, { prompt: event.target.value })} />
                      </label>
                      {promptError && <span id={promptErrorId} className="block text-xs text-red-700">{promptError}</span>}
                    </div>
                    {roleModelSelect(role.id, role.name.trim() || `自定义角色 ${index + 1}`)}
                    <div className="flex items-center justify-between gap-2">
                      <label className="flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={role.enabled} onChange={event => editRole(role.id, { enabled: event.target.checked })} />
                        启用
                      </label>
                      <Button type="button" size="icon" variant="ghost" className="h-8 w-8 shrink-0"
                        title="移除自定义角色" aria-label="移除自定义角色"
                        onClick={() => edit(current => ({ ...current, roles: current.roles.filter(item => item.id !== role.id) }))}>
                        <Trash2 size={15} aria-hidden="true" />
                      </Button>
                    </div>
                  </fieldset>
                )
              })}
            </div>
          </fieldset>
          <fieldset className="min-w-0 border-t border-slate-200 pt-2">
            <legend className="pr-2 text-sm font-semibold">角色编排方式</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {(Object.keys(modes) as LearningDesign['orchestration_mode'][]).map(mode => (
                <label key={mode} className="flex items-center gap-1.5 text-sm">
                  <input type="radio" name="orchestration" checked={draft.orchestration_mode === mode}
                    onChange={() => edit(current => ({ ...current, orchestration_mode: mode }))} />
                  {modes[mode]}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="min-w-0 border-t border-slate-200 pt-2">
            <legend className="pr-2 text-sm font-semibold">学习阶段</legend>
            <div className="grid gap-x-5 gap-y-3 sm:grid-cols-2">
              {stages.map(({ id, label, example }, index) => (
                <div key={id} className="min-w-0 space-y-1">
                  <label className="block text-sm font-medium">{label} · 阶段名称
                    <input value={draft.stages[index].name} placeholder={label} maxLength={48} className={`${field} mt-1`}
                      onChange={event => editStage(id, { name: event.target.value })} />
                  </label>
                  <textarea aria-label={`${label}活动指导`} rows={3} maxLength={1600} className={field}
                    value={draft.stages[index].activity_guidance} placeholder={example}
                    onChange={event => editStage(id, { activity_guidance: event.target.value })} />
                </div>
              ))}
            </div>
          </fieldset>
        </fieldset>
      </form>
      {!hasEnabledRole && <p role="alert" className="text-sm text-red-700">请至少启用一个 AI 角色。</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" form={formId} size="sm" className="gap-1.5" disabled={!canSave}><Save size={15} aria-hidden="true" />{saving ? '正在保存…' : '保存学习设计'}</Button>
        <ApplyDesign courseId={courseId} revision={saved?.revision ?? ''} enabled={!!saved && !dirty && !saving && modelsValid} onApplied={setNotice} />
        {saved && <CourseDesignHistory key={saved.revision} courseId={courseId} current={saved} dirty={dirty || saving}
          modeName={mode => modes[mode]} roleName={role => isCustomRole(role) ? role.name : roles.find(item => item.id === role.id)?.label ?? role.id}
          modelName={id => !id ? '沿用平台模型设置' : (catalog.status === 'ready' ? catalog.models.find(model => model.id === id)?.name : undefined) ?? `原模型（${id}）`}
          onRestored={design => {
            setSaved(design)
            setDraft(editorValues(design))
            setNotice({ message: '历史方案已恢复为新班级版本，现有小组未更改。' })
          }} />}
        <span className="text-sm text-slate-600">{dirty ? '有未保存的修改' : !saved ? '尚未保存' : '已保存'}</span>
      </div>
      {notice && <p role={notice.error ? 'alert' : 'status'} className={`break-words text-sm ${notice.error ? 'text-red-700' : 'text-emerald-700'}`}>{notice.message}</p>}
    </div>
  )
}

function ApplyDesign({ courseId, revision, enabled, onApplied }: {
  courseId: string; revision: string; enabled: boolean; onApplied: (notice: Notice) => void
}) {
  const [open, setOpen] = useState(false)
  const [applying, setApplying] = useState(false)

  return (
    <Dialog open={open} onOpenChange={next => { if (!applying && (!next || enabled)) setOpen(next) }}>
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline" className="gap-1.5" disabled={!enabled}><Users size={15} aria-hidden="true" />应用到小组</Button>
      </DialogTrigger>
      {open && <ApplyDesignDialog courseId={courseId} revision={revision} enabled={enabled} applying={applying} setApplying={setApplying}
        onCancel={() => setOpen(false)} onApplied={message => { setOpen(false); onApplied({ message }) }} />}
    </Dialog>
  )
}

function ApplyDesignDialog({ courseId, revision, enabled, applying, setApplying, onCancel, onApplied }: {
  courseId: string
  revision: string
  enabled: boolean
  applying: boolean
  setApplying: (value: boolean) => void
  onCancel: () => void
  onApplied: (message: string) => void
}) {
  const [groups, setGroups] = useState<LearningDesignGroup[]>([])
  const [projectId, setProjectId] = useState('')
  const [skip, setSkip] = useState(0)
  const [nextSkip, setNextSkip] = useState<number | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [applyError, setApplyError] = useState(false)
  const selected = groups.find(group => group.id === projectId)

  useEffect(() => {
    let active = true
    courseService.listLearningDesignGroups(courseId, skip).then(({ groups: matches, next_skip }) => {
      if (!active) return
      setGroups(current => [...current, ...matches.filter(project => !current.some(group => group.id === project.id))])
      setNextSkip(next_skip)
      setLoading(false)
    }, () => {
      if (!active) return
      setLoadError(true)
      setLoading(false)
    })
    return () => { active = false }
  }, [courseId, skip, attempt])

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!enabled || applying || !selected) return
    setApplying(true)
    setApplyError(false)
    try {
      const { revision: applied } = await courseService.applyLearningDesign(courseId, selected.id, revision)
      onApplied(`已将学习设计应用到「${selected.name}」（版本：${applied}）。`)
    } catch {
      setApplyError(true)
    } finally {
      setApplying(false)
    }
  }

  return (
    <DialogContent className="max-h-[90vh] w-[calc(100%_-_2rem)] overflow-y-auto rounded-lg sm:rounded-lg">
      <DialogTitle className="pr-6">应用学习设计到小组</DialogTitle>
      <DialogDescription>将班级版本 {revision.slice(0, 8)} 应用到所选小组。其他小组和设置不变。</DialogDescription>
      <form onSubmit={confirm} className="min-w-0 space-y-3">
        <fieldset disabled={applying} className="min-w-0 space-y-2">
          <label className="block text-sm font-medium">本班小组
            <select value={projectId} onChange={event => { setProjectId(event.target.value); setApplyError(false) }}
              className={`${field} mt-1`} disabled={!groups.length}>
              <option value="">请选择小组</option>
              {groups.map(group => <option key={group.id} value={group.id}>{group.name}</option>)}
            </select>
          </label>
          {selected && <p className="text-sm text-slate-600">
            {selected.revision ? `当前使用 ${selected.revision.slice(0, 8)} · ${selected.effective_at ? designTimestamp(selected.effective_at) : '生效时间未记录'}` : '该小组尚未应用班级学习设计。'}
          </p>}
          {loading && <p role="status" className="text-sm text-slate-600">正在加载小组…</p>}
          {!loading && !loadError && !nextSkip && !groups.length && <p role="status" className="text-sm text-slate-600">本班暂无可应用的小组。</p>}
          {!loading && !loadError && nextSkip !== null && <Button type="button" variant="outline" size="sm" onClick={() => {
            setLoading(true)
            setSkip(nextSkip)
          }}>加载更多小组</Button>}
          {loadError && <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-red-700">无法加载小组。</p>
            <Button type="button" variant="outline" size="sm" onClick={() => {
              setLoading(true)
              setLoadError(false)
              setAttempt(current => current + 1)
            }}>重试加载小组</Button>
          </div>}
        </fieldset>
        {applyError && <p role="alert" className="text-sm text-red-700">未能确认应用学习设计。请检查小组状态后重试。</p>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" size="sm" variant="outline" disabled={applying} onClick={onCancel}>取消</Button>
          <Button type="submit" size="sm" disabled={!enabled || applying || !selected}>{applying ? '正在应用…' : '确认应用'}</Button>
        </div>
      </form>
    </DialogContent>
  )
}
