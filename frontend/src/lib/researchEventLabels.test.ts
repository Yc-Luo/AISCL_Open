import { describe, expect, it } from 'vitest'
import type { ResearchEventRow } from '../services/api/analytics'
import { buildReadableResearchEventRow } from './researchEventLabels'

const readable = (event_type: string, payload?: ResearchEventRow['payload']) =>
  buildReadableResearchEventRow({
    id: 'event-1',
    project_id: 'project-1',
    actor_type: 'ai_assistant',
    event_domain: 'rag',
    event_type,
    event_time: '2026-12-03T00:00:00Z',
    created_at: '2026-12-03T00:00:00Z',
    payload,
  })

describe('RAG web fallback event labels', () => {
  const counts = { result_count: 3, wiki_result_count: 1 }
  const countDetail = '检索结果：3条，其中Wiki 1条'

  it.each([
    ['not_requested', '未请求'],
    ['role_restricted', '角色不允许'],
    ['local_evidence', '已找到本地证据'],
    ['query_ineligible', '查询不符合条件'],
    ['course_disabled', '班级未启用'],
    ['platform_disabled', '平台未启用'],
    ['provider_unavailable', '搜索服务不可用'],
    ['succeeded', '成功'],
    ['no_results', '无结果'],
    ['failed', '失败'],
  ])('appends the readable status for %s to the retrieval counts', (status, label) => {
    expect(readable('retrieval_requested', { ...counts, web_fallback_status: status }).event_detail_label)
      .toBe(`${countDetail}；网页兜底：${label}`)
  })

  it('leaves historical retrieval details unchanged even when fallback was used', () => {
    expect(readable('retrieval_requested', { ...counts, web_fallback_used: true }).event_detail_label)
      .toBe(countDetail)
  })

  it.each([['future_status'], ['toString'], [['failed']], [null]])('ignores unrecognized status %j', (status) => {
    expect(readable('retrieval_requested', { ...counts, web_fallback_status: status }).event_detail_label)
      .toBe(countDetail)
  })

  it.each([
    ['succeeded', 2],
    ['no_results', 0],
    ['failed', 0],
  ])('labels a %s AI attempt and only shows its count in the detail', (status, result_count) => {
    expect(readable('web_search_requested', {
      web_fallback_status: status,
      result_count,
      query: 'private query',
      error: 'internal provider error',
    })).toMatchObject({
      event_type_label: 'AI网页兜底搜索',
      event_detail_label: `网页结果：${result_count}条`,
      event_description: 'AI 在检索时尝试使用网页搜索补充证据。',
      analysis_category: '检索增强',
    })
  })

  it('keeps learner-initiated searches distinct', () => {
    expect(readable('learner_web_search', { result_count: 2 })).toMatchObject({
      event_type_label: '学生搜索网页',
      event_detail_label: '',
    })
  })
})
