// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import api from '../../services/api/client'
import type { CourseWebSearchPolicyResponse } from '../../services/api/course'
import ClassWebSearchSettings from './ClassWebSearchSettings'

vi.mock('../../services/api/client', () => ({ default: { get: vi.fn(), put: vi.fn() } }))

const get = vi.mocked(api.get)
const put = vi.mocked(api.put)
const initial: CourseWebSearchPolicyResponse = {
  policy: { learner_enabled: false, ai_fallback_enabled: true },
  platform_ready: { learner_enabled: false, ai_fallback_enabled: true },
}
const learner = () => screen.getByRole<HTMLInputElement>('checkbox', { name: '学生网页搜索' })
const fallback = () => screen.getByRole<HTMLInputElement>('checkbox', { name: 'AI 补充网页搜索' })
const button = (name = '保存网页搜索设置') => screen.getByRole<HTMLButtonElement>('button', { name })

function pendingResponse() {
  let resolve!: (response: { data: CourseWebSearchPolicyResponse }) => void
  const promise = new Promise<{ data: CourseWebSearchPolicyResponse }>(done => { resolve = done })
  return { promise, resolve }
}

afterEach(() => { cleanup(); vi.resetAllMocks() })

it('saves independent choices while the platform is unavailable and uses the returned readiness', async () => {
  get.mockResolvedValueOnce({ data: initial })
  const saved = {
    policy: { learner_enabled: true, ai_fallback_enabled: false },
    platform_ready: { learner_enabled: false, ai_fallback_enabled: false },
  }
  put.mockResolvedValueOnce({ data: saved })
  render(<ClassWebSearchSettings courseId="class/A" />)
  expect(await screen.findByRole('checkbox', { name: '学生网页搜索', description: '平台暂不可用' })).toBeTruthy()
  expect(get).toHaveBeenCalledWith('/courses/class%2FA/web-search-policy')
  expect(learner().checked).toBe(false)
  expect(fallback().checked).toBe(true)
  expect(button().disabled).toBe(true)

  fireEvent.click(learner())
  expect(fallback().checked).toBe(true)
  fireEvent.click(fallback())
  expect(learner().checked).toBe(true)
  expect(put).not.toHaveBeenCalled()
  fireEvent.click(button())

  await screen.findByText('网页搜索设置已保存。')
  expect(put).toHaveBeenCalledTimes(1)
  expect(put).toHaveBeenCalledWith('/courses/class%2FA/web-search-policy', saved.policy)
  expect(screen.getByRole('checkbox', { name: 'AI 补充网页搜索', description: '平台暂不可用' })).toBeTruthy()
  expect(button().disabled).toBe(true)
})

it('retries a failed load without offering defaults, and retries save without losing the draft', async () => {
  get.mockRejectedValueOnce(new Error('private diagnostics')).mockResolvedValueOnce({ data: initial })
  put.mockRejectedValueOnce(new Error('private diagnostics')).mockResolvedValueOnce({
    data: { ...initial, policy: { learner_enabled: true, ai_fallback_enabled: true } },
  })
  render(<ClassWebSearchSettings courseId="spring" />)
  await screen.findByText('无法加载网页搜索设置。')
  expect(screen.queryByRole('checkbox')).toBeNull()
  fireEvent.click(button('重试加载网页搜索设置'))
  fireEvent.click(await screen.findByRole('checkbox', { name: '学生网页搜索' }))
  fireEvent.click(button())
  await screen.findByText('未能确认保存网页搜索设置，请重试。')
  expect(learner().checked).toBe(true)
  expect(fallback().checked).toBe(true)
  expect(screen.queryByText('private diagnostics')).toBeNull()

  fireEvent.click(button('重试保存网页搜索设置'))
  await screen.findByText('网页搜索设置已保存。')
  expect(get.mock.calls).toEqual(Array.from({ length: 2 }, () => ['/courses/spring/web-search-policy']))
  expect(put.mock.calls).toEqual(Array.from({ length: 2 }, () => [
    '/courses/spring/web-search-policy', { learner_enabled: true, ai_fallback_enabled: true },
  ]))
})

it('ignores a late load from the previously selected class', async () => {
  const oldLoad = pendingResponse()
  get.mockImplementationOnce(() => oldLoad.promise).mockResolvedValueOnce({ data: initial })
  const { rerender } = render(<ClassWebSearchSettings courseId="fall" />)
  rerender(<ClassWebSearchSettings courseId="spring" />)
  await screen.findByRole('checkbox', { name: '学生网页搜索' })
  await act(async () => { oldLoad.resolve({ data: { ...initial, policy: { learner_enabled: true, ai_fallback_enabled: false } } }) })
  expect(learner().checked).toBe(false)
  expect(fallback().checked).toBe(true)
})

it('scopes an in-flight save to its original class and never shows its result in another class', async () => {
  const oldSave = pendingResponse()
  get.mockResolvedValue({ data: initial })
  put.mockImplementationOnce(() => oldSave.promise)
  const { rerender } = render(<ClassWebSearchSettings courseId="fall" />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '学生网页搜索' }))
  fireEvent.click(button())
  expect(button('正在保存…').disabled).toBe(true)

  rerender(<ClassWebSearchSettings courseId="spring" />)
  expect(screen.queryByRole('checkbox')).toBeNull()
  await screen.findByRole('checkbox', { name: '学生网页搜索' })
  fireEvent.click(fallback())
  await act(async () => { oldSave.resolve({ data: { ...initial, policy: { learner_enabled: true, ai_fallback_enabled: true } } }) })
  expect(learner().checked).toBe(false)
  expect(fallback().checked).toBe(false)
  expect(button().disabled).toBe(false)
  expect(screen.queryByText('网页搜索设置已保存。')).toBeNull()
  expect(put).toHaveBeenCalledWith('/courses/fall/web-search-policy', { learner_enabled: true, ai_fallback_enabled: true })
})
