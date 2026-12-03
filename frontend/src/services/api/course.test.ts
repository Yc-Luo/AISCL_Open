import { afterEach, expect, it, vi } from 'vitest'
import api from './client'
import { courseService, type LearningDesign } from './course'

vi.mock('./client', () => ({ default: { get: vi.fn(), put: vi.fn(), post: vi.fn() } }))

afterEach(() => { vi.clearAllMocks() })

it('requests the course catalog and exposes only model IDs and names', async () => {
  vi.mocked(api.get).mockResolvedValue({ data: { models: [
    { id: 'model-1', name: 'Model One', api_key: 'private', base_url: 'https://private.example' },
  ] } })

  await expect(courseService.getLearningDesignModels('class/one')).resolves.toEqual([{ id: 'model-1', name: 'Model One' }])
  expect(api.get).toHaveBeenCalledWith('/courses/class%2Fone/learning-design/models')
})

it('preserves the distinction between omitted assignments and an explicit clear on PUT', async () => {
  const design: LearningDesign = { roles: [], orchestration_mode: 'adaptive', stages: [] }
  const clear = { ...design, model_assignments: { default_model_id: null, role_model_ids: {} } }
  const saved = { ...design, revision: 'r1', model_assignments: null }
  vi.mocked(api.put).mockResolvedValue({ data: { design: saved } })

  await expect(courseService.saveLearningDesign('class/one', design, null)).resolves.toEqual(saved)
  await courseService.saveLearningDesign('class/one', clear, 'r1')
  expect(api.put).toHaveBeenNthCalledWith(1, '/courses/class%2Fone/learning-design', design, { params: { expected_revision: '' } })
  expect(api.put).toHaveBeenNthCalledWith(2, '/courses/class%2Fone/learning-design', clear, { params: { expected_revision: 'r1' } })
})

it('sends the reviewed current revision when applying or restoring', async () => {
  vi.mocked(api.post).mockResolvedValue({ data: { design: { revision: 'latest' } } })
  await courseService.applyLearningDesign('class/one', 'group/two', 'current')
  await courseService.restoreLearningDesignRevision('class/one', 'previous', 'current')
  expect(api.post).toHaveBeenNthCalledWith(1, '/courses/class%2Fone/learning-design/projects/group%2Ftwo', undefined,
    { params: { expected_revision: 'current' } })
  expect(api.post).toHaveBeenNthCalledWith(2, '/courses/class%2Fone/learning-design/revisions/previous/restore', undefined,
    { params: { expected_revision: 'current' } })
})
