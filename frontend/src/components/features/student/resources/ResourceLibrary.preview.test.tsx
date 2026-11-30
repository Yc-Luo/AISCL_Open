// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ResourceLibrary from './ResourceLibrary'

const storage = vi.hoisted(() => ({ getResources: vi.fn(), previewResourcePdf: vi.fn(), downloadResource: vi.fn() }))
vi.mock('../../../../services/api/storage', () => ({ storageService: storage }))
vi.mock('../../../../services/tracking/TrackingService', () => ({ trackingService: { track: vi.fn() } }))
vi.mock('./PdfPreview', () => ({
  default: ({ file }: { file: Blob }) => <p>PDF canvas: {file.size} bytes</p>,
}))

const resources = [
  { id: 'pdf', filename: 'paper.pdf', mime_type: 'application/pdf' },
  { id: 'word', filename: 'outline.docx', mime_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
].map((file) => ({ ...file, size: 30, uploaded_at: '2026-06-04T00:00:00Z', parse_status: 'indexed' }))

beforeEach(() => {
  storage.getResources.mockResolvedValue({ resources })
})
afterEach(() => { cleanup(); vi.resetAllMocks() })

it.each(resources)('renders $filename via the authenticated PDF preview route', async ({ filename, id }) => {
  storage.previewResourcePdf.mockResolvedValue(new Blob(['%PDF']))
  render(<ResourceLibrary projectId="group-a" />)
  fireEvent.click(await screen.findByRole('button', { name: filename }))
  expect(await screen.findByText('PDF canvas: 4 bytes')).toBeTruthy()
  expect(storage.previewResourcePdf).toHaveBeenCalledWith(id, expect.any(AbortSignal))
  expect(storage.downloadResource).not.toHaveBeenCalled()
  expect(screen.getByRole('dialog').querySelector('iframe')).toBeNull()
})

it('aborts an in-flight preview and ignores a response received after closing it', async () => {
  let finish: (blob: Blob) => void = () => {}
  storage.previewResourcePdf.mockImplementation(() => new Promise<Blob>((resolve) => { finish = resolve }))
  render(<ResourceLibrary projectId="group-a" />)
  fireEvent.click(await screen.findByRole('button', { name: 'outline.docx' }))
  const signal: AbortSignal = storage.previewResourcePdf.mock.calls[0][1]
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  expect(signal.aborted).toBe(true)
  await act(async () => { finish(new Blob(['%PDF'])) })
  expect(screen.queryByRole('dialog')).toBeNull()
})
