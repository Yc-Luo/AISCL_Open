// @vitest-environment jsdom
import { cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import * as Y from 'yjs'
import { fromUint8Array } from '../../utils/encoding'
import { useDocumentSync } from './useDocumentSync'

const events = vi.hoisted(() => ({ connect: vi.fn(), destroy: vi.fn() }))
vi.mock('../../stores/authStore', () => ({ useAuthStore: () => ({ user: null }) }))
vi.mock('../../modules/document/DocumentPersistence', () => ({ DocumentPersistence: { saveSnapshot: vi.fn(async () => {}) } }))
vi.mock('../../services/sync/SyncService', () => ({ syncService: { init: vi.fn(async () => {}) } }))
vi.mock('../../services/sync/SyncServiceYjsProvider', () => ({
  SyncServiceYjsProvider: class {
    constructor(readonly roomId: string, readonly doc: Y.Doc) {}
    on() {}
    off() {}
    connect = events.connect
    destroy = events.destroy
  },
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

it('keeps the same live editor after a save response and isolates the next document', async () => {
  const seed = new Y.Doc()
  seed.getText('body').insert(0, 'Initial draft')
  const initial = fromUint8Array(Y.encodeStateAsUpdate(seed))
  const { result, rerender } = renderHook(({ id, state, updatedAt: _updatedAt }) => useDocumentSync(id, state), {
    initialProps: { id: 'doc-a', state: initial, updatedAt: 'before-save' },
  })
  await waitFor(() => expect(events.connect).toHaveBeenCalledTimes(1))
  const { provider, ydoc } = result.current
  expect(ydoc.getText('body').toString()).toBe('Initial draft')
  ydoc.getText('body').insert(13, ' with edits')

  rerender({ id: 'doc-a', state: initial, updatedAt: 'after-save' })
  expect(result.current.provider).toBe(provider)
  expect(result.current.ydoc).toBe(ydoc)
  expect(ydoc.getText('body').toString()).toBe('Initial draft with edits')
  expect(events.destroy).not.toHaveBeenCalled()

  rerender({ id: 'doc-b', state: '', updatedAt: 'other-doc' })
  await waitFor(() => expect(events.connect).toHaveBeenCalledTimes(2))
  expect(result.current.ydoc.getText('body').toString()).toBe('')
  expect(result.current.isSynced).toBe(true)
})
