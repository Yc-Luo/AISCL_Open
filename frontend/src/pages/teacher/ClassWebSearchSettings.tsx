import { useEffect, useId, useState, type FormEvent } from 'react'
import { Button } from '../../components/ui/button'
import { courseService, type CourseWebSearchPolicy, type CourseWebSearchPolicyResponse } from '../../services/api/course'

const options = [
  { key: 'learner_enabled', label: '学生网页搜索' },
  { key: 'ai_fallback_enabled', label: 'AI 补充网页搜索' },
] as const

export default function ClassWebSearchSettings({ courseId }: { courseId: string }) {
  return <WebSearchForm key={courseId} courseId={courseId} />
}

function WebSearchForm({ courseId }: { courseId: string }) {
  const id = useId()
  const [result, setResult] = useState<CourseWebSearchPolicyResponse | 'error' | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [draft, setDraft] = useState<CourseWebSearchPolicy | null>(null)
  const [saveState, setSaveState] = useState<'saving' | 'saved' | 'error' | null>(null)

  useEffect(() => {
    let active = true
    courseService.getCourseWebSearchPolicy(courseId).then(
      response => { if (active) setResult(response) },
      () => { if (active) setResult('error') },
    )
    return () => { active = false }
  }, [courseId, attempt])

  const settings = result && result !== 'error' ? result : null
  const policy = draft ?? settings?.policy
  const saving = saveState === 'saving'
  const changed = settings && policy && options.some(({ key }) => policy[key] !== settings.policy[key])

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!policy || saving || (!changed && saveState !== 'error')) return
    setSaveState('saving')
    try {
      const response = await courseService.updateCourseWebSearchPolicy(courseId, policy)
      setResult(response)
      setDraft(null)
      setSaveState('saved')
    } catch {
      setSaveState('error')
    }
  }

  return (
    <section aria-labelledby={id} className="space-y-3 border-b border-slate-200 pb-5">
      <h2 id={id} className="font-semibold">班级网页搜索</h2>
      <p className="text-sm text-slate-600">设置适用于本班所有小组（含已有小组）。平台暂不可用时仍可保存设置。</p>
      {result === null && <p role="status" className="text-sm text-slate-600">正在加载网页搜索设置…</p>}
      {result === 'error' && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-red-700">无法加载网页搜索设置。</p>
          <Button type="button" variant="outline" size="sm" onClick={() => {
            setResult(null)
            setAttempt(current => current + 1)
          }}>重试加载网页搜索设置</Button>
        </div>
      )}
      {settings && policy && (
        <form onSubmit={save} className="space-y-3">
          <fieldset disabled={saving} className="flex min-w-0 flex-wrap gap-x-8 gap-y-3 text-sm">
            {options.map(({ key, label }) => (
              <div key={key} className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <label className="flex items-center gap-2">
                  <input type="checkbox" checked={policy[key]} aria-describedby={`${id}-${key}`}
                    onChange={event => {
                      setDraft({ ...policy, [key]: event.target.checked })
                      if (saveState !== 'error') setSaveState(null)
                    }} />
                  {label}
                </label>
                <span id={`${id}-${key}`} className="text-xs text-slate-600">
                  {settings.platform_ready[key] ? '平台可用' : '平台暂不可用'}
                </span>
              </div>
            ))}
          </fieldset>
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" size="sm" disabled={saving || (!changed && saveState !== 'error')}>
              {saving ? '正在保存…' : saveState === 'error' ? '重试保存网页搜索设置' : '保存网页搜索设置'}
            </Button>
            {saveState === 'saved' && <p role="status" className="text-sm text-emerald-700">网页搜索设置已保存。</p>}
            {saveState === 'error' && <p role="alert" className="text-sm text-red-700">未能确认保存网页搜索设置，请重试。</p>}
          </div>
        </form>
      )}
    </section>
  )
}
