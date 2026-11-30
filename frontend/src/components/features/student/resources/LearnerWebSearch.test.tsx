// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import LearnerWebSearch from './LearnerWebSearch'

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('../../../../services/api/client', () => ({ default: { get, post } }))

afterEach(() => { cleanup(); get.mockReset(); post.mockReset() })

it('searches on submit, records opening the original, and saves only on confirmation', async () => {
  const path = '/projects/group-a/web-search'
  get.mockResolvedValueOnce({ data: { state: 'available' } })
  post
    .mockResolvedValueOnce({ data: {
      can_save: true,
      results: [{
        source_id: 'web:one', title: '光学论文', url: 'https://example.test/paper',
        snippet: '关于衍射的资料', result_token: 'signed-result',
      }],
    } })
    .mockResolvedValueOnce({})
    .mockResolvedValueOnce({ data: { already_saved: false } })
  render(<LearnerWebSearch projectId="group-a" />)

  const search = await screen.findByRole('button', { name: '搜索' })
  expect((search as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索网页' }), { target: { value: ' 衍射研究 ' } })
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(search)
  expect(post).toHaveBeenCalledWith(path, { query: '衍射研究' }, expect.objectContaining({ signal: expect.any(AbortSignal) }))
  const link = await screen.findByRole('link', { name: '光学论文' })
  expect(link.getAttribute('href')).toBe('https://example.test/paper')
  expect(link.getAttribute('target')).toBe('_blank')
  fireEvent.click(link)
  expect(post).toHaveBeenLastCalledWith(`${path}/open`, { result_token: 'signed-result' })

  fireEvent.click(screen.getByRole('button', { name: '保存到知识沉淀' }))
  fireEvent.change(screen.getByRole('textbox', { name: '学习者笔记（选填）' }), { target: { value: '补充依据' } })
  expect(post).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getByRole('button', { name: '保存来源' }))
  await screen.findByText('已保存到知识沉淀')
  expect(post).toHaveBeenLastCalledWith(`${path}/save`, { result_token: 'signed-result', note: '补充依据' })
  expect(screen.queryByRole('button', { name: '保存来源' })).toBeNull()
})

it('checks permission without sending a keyword and can retry after the class enables search', async () => {
  get.mockResolvedValueOnce({ data: { state: 'course_disabled' } })
  render(<LearnerWebSearch projectId="group-b" />)
  await screen.findByText('本班未启用学生网页检索。')
  expect(screen.queryByRole('searchbox')).toBeNull()
  expect(post).not.toHaveBeenCalled()
  get.mockResolvedValueOnce({ data: { state: 'available' } })
  fireEvent.click(screen.getByRole('button', { name: '重新检查' }))
  await screen.findByRole('searchbox')

  post.mockRejectedValueOnce({ isAxiosError: true, response: {
    status: 403, data: { error: { code: 403, message: 'course_disabled', type: 'http_exception' } },
  } })
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '衍射研究' } })
  fireEvent.click(screen.getByRole('button', { name: '搜索' }))
  await screen.findByText('本班未启用学生网页检索。')
  await waitFor(() => expect(screen.queryByRole('button', { name: '保存到知识沉淀' })).toBeNull())
})
