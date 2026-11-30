import { useEffect, useRef, useState, type FormEvent } from 'react'
import { isAxiosError } from 'axios'
import { BookmarkPlus, Check, ExternalLink, Loader2, Search } from 'lucide-react'
import api from '../../../../services/api/client'
import { Button } from '../../../ui/button'

interface SearchResult {
  source_id: string
  title: string
  url: string
  snippet: string
  result_token: string
}

interface SearchResponse {
  results: SearchResult[]
  can_save: boolean
}

type SearchAccess = 'available' | 'course_disabled' | 'platform_disabled' | 'provider_unavailable'

const unavailableLabel = {
  course_disabled: '本班未启用学生网页检索。',
  platform_disabled: '平台尚未开放学生网页检索。',
  provider_unavailable: '网页检索服务暂不可用。',
}

function deniedAccess(error: unknown) {
  const data = isAxiosError<{ error?: { message?: string }; detail?: string }>(error) ? error.response?.data : undefined
  const detail = data?.error?.message ?? data?.detail
  return detail === 'course_disabled' || detail === 'platform_disabled' || detail === 'provider_unavailable' ? detail : null
}

function searchError(error: unknown) {
  switch (isAxiosError(error) ? error.response?.status : undefined) {
    case 403: return '学生网页检索尚未启用。'
    case 404: return '当前小组不可用。'
    case 429: return '检索过于频繁，请稍后再试。'
    case 502:
    case 503: return '网页检索服务暂不可用，请稍后再试。'
    default: return '检索失败，请重试。'
  }
}

function actionError(error: unknown, action: 'open' | 'save') {
  const status = isAxiosError(error) ? error.response?.status : undefined
  if (status === 404) return '检索结果已失效，请重新搜索。'
  if (status === 403) return '当前小组知识沉淀为只读。'
  if (status === 429) return '操作过于频繁，请稍后再试。'
  return action === 'open' ? '原文打开操作未能记录。' : '保存失败，请重试。'
}

export default function LearnerWebSearch({ projectId }: { projectId: string }) {
  const endpoint = `/projects/${projectId}/web-search`
  const [access, setAccess] = useState<SearchAccess | 'loading' | 'error'>('loading')
  const [accessCheck, setAccessCheck] = useState(0)
  const [query, setQuery] = useState('')
  const [response, setResponse] = useState<SearchResponse | null>(null)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState('')
  const [activeSource, setActiveSource] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [saved, setSaved] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const searchRequest = useRef<AbortController | null>(null)

  useEffect(() => () => searchRequest.current?.abort(), [])

  useEffect(() => {
    const controller = new AbortController()
    void api.get<{ state: SearchAccess }>(endpoint, { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setAccess(data.state)
    }, () => {
      if (!controller.signal.aborted) setAccess('error')
    })
    return () => controller.abort()
  }, [endpoint, accessCheck])

  const handleAccessChange = (failure: unknown) => {
    const status = deniedAccess(failure)
    if (!status) return false
    setAccess(status)
    setResponse(null)
    setActiveSource(null)
    return true
  }

  const runSearch = async (event: FormEvent) => {
    event.preventDefault()
    const requestQuery = query.trim()
    if (access !== 'available' || requestQuery.length < 2 || searching || saving) return
    const controller = new AbortController()
    searchRequest.current?.abort()
    searchRequest.current = controller
    setSearching(true)
    setResponse(null)
    setActiveSource(null)
    setError('')
    try {
      const { data } = await api.post<SearchResponse>(endpoint, { query: requestQuery }, { signal: controller.signal })
      if (!controller.signal.aborted) setResponse(data)
    } catch (failure) {
      if (!controller.signal.aborted && !handleAccessChange(failure)) setError(searchError(failure))
    } finally {
      if (!controller.signal.aborted) setSearching(false)
    }
  }

  const openSource = (result: SearchResult) => {
    void api.post(`${endpoint}/open`, { result_token: result.result_token }).catch((failure: unknown) => {
      setError(actionError(failure, 'open'))
    })
  }

  const saveSource = async (result: SearchResult) => {
    if (access !== 'available' || saving) return
    setSaving(true)
    setError('')
    try {
      const { data } = await api.post<{ already_saved: boolean }>(`${endpoint}/save`, {
        result_token: result.result_token,
        note: note.trim(),
      })
      setSaved((previous) => ({
        ...previous,
        [result.source_id]: data.already_saved ? '已在本组知识沉淀' : '已保存到知识沉淀',
      }))
      setActiveSource(null)
    } catch (failure) {
      if (!handleAccessChange(failure)) setError(actionError(failure, 'save'))
    } finally {
      setSaving(false)
    }
  }

  if (access !== 'available') {
    return (
      <div className="flex flex-wrap items-center gap-2 p-4 text-sm text-slate-600">
        <p role={access === 'error' ? 'alert' : 'status'}>
          {access === 'loading' ? '正在检查网页检索权限…' :
            access === 'error' ? '无法检查网页检索权限。' : unavailableLabel[access]}
        </p>
        {access !== 'loading' && (
          <Button type="button" variant="outline" size="sm" onClick={() => {
            setAccess('loading')
            setAccessCheck(value => value + 1)
          }}>重新检查</Button>
        )}
      </div>
    )
  }

  return (
    <div className="mx-auto w-full max-w-3xl px-3 py-4 sm:px-5">
      <form onSubmit={(event) => void runSearch(event)} className="flex items-center gap-2">
        <input
          aria-label="搜索网页"
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          maxLength={240}
          placeholder="输入检索关键词"
          className="h-9 min-w-0 flex-1 rounded-md border border-slate-300 bg-white px-3 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-500"
        />
        <Button type="submit" size="sm" disabled={searching || saving || query.trim().length < 2} className="shrink-0 gap-1.5">
          {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
          {searching ? '搜索中' : '搜索'}
        </Button>
      </form>

      {error && <p role="alert" className="mt-3 text-sm text-rose-700">{error}</p>}
      {response?.results.length === 0 && <p role="status" className="mt-4 text-sm text-slate-500">未找到网页结果。</p>}
      {!!response?.results.length && (
        <ol className="mt-3 divide-y divide-slate-200 border-y border-slate-200">
          {response.results.map((result) => (
            <li key={result.source_id} className="py-3">
              <a
                href={result.url}
                target="_blank"
                rel="noopener noreferrer"
                onClick={() => openSource(result)}
                className="inline-flex max-w-full items-baseline gap-1.5 text-sm font-semibold text-indigo-700 hover:underline"
              >
                <span className="min-w-0 break-words">{result.title}</span>
                <ExternalLink className="h-3.5 w-3.5 shrink-0 self-center" />
              </a>
              <p className="mt-0.5 truncate text-xs text-slate-500" title={result.url}>{result.url}</p>
              {result.snippet && <p className="mt-1.5 break-words text-sm leading-5 text-slate-700">{result.snippet}</p>}
              {saved[result.source_id] ? (
                <p role="status" className="mt-2 inline-flex items-center gap-1 text-xs text-emerald-700">
                  <Check className="h-4 w-4" />{saved[result.source_id]}
                </p>
              ) : response.can_save && (activeSource === result.source_id ? (
                <div className="mt-2 space-y-2">
                  <textarea
                    aria-label="学习者笔记（选填）"
                    placeholder="这条来源能为小组的哪个观点提供依据？（选填）"
                    value={note}
                    onChange={(event) => setNote(event.target.value)}
                    maxLength={800}
                    rows={2}
                    className="w-full rounded-md border border-slate-300 px-2.5 py-2 text-sm"
                  />
                  <div className="flex flex-wrap gap-2">
                    <Button type="button" size="sm" disabled={saving} onClick={() => void saveSource(result)}>保存来源</Button>
                    <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={() => setActiveSource(null)}>取消</Button>
                  </div>
                </div>
              ) : (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={saving}
                  className="mt-1.5 gap-1.5 text-slate-600"
                  onClick={() => { setError(''); setNote(''); setActiveSource(result.source_id) }}
                >
                  <BookmarkPlus className="h-4 w-4" />保存到知识沉淀
                </Button>
              ))}
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
