import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Loader2, Minus, Plus } from 'lucide-react'
import { AnnotationMode, getDocument, GlobalWorkerOptions, version } from 'pdfjs-dist'
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { Button } from '../../../ui/button'

GlobalWorkerOptions.workerSrc = workerUrl
const assets = `${import.meta.env.BASE_URL}assets/pdfjs-${version}/`

export default function PdfPreview({ file }: { file: Blob }) {
  const [document, setDocument] = useState<PDFDocumentProxy | null>(null)
  const [pageNumber, setPageNumber] = useState(1)
  const [zoom, setZoom] = useState(1)
  const [width, setWidth] = useState(0)
  const [drawing, setDrawing] = useState(true)
  const [error, setError] = useState('')
  const scroller = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const element = scroller.current
    if (!element) return
    // Its border-box width is unchanged when the painted page creates scrollbars.
    const resize = () => setWidth(Math.max(1, element.offsetWidth - 40))
    const observer = new ResizeObserver(resize)
    observer.observe(element)
    resize()
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    let active = true
    let task: PDFDocumentLoadingTask | undefined
    void file.arrayBuffer().then((data) => {
      if (!active) return
      // Only render the original pages; don't enable document scripts, forms or external links.
      task = getDocument({
        data,
        cMapUrl: `${assets}cmaps/`,
        standardFontDataUrl: `${assets}standard_fonts/`,
        iccUrl: `${assets}iccs/`,
        wasmUrl: `${assets}wasm/`,
      })
      return task.promise
    }).then((pdf) => {
      if (active && pdf) setDocument(pdf)
    }).catch((failure: unknown) => {
      if (!active) return
      setError(failure instanceof Error && failure.name === 'PasswordException'
        ? '此 PDF 有密码保护，请下载后打开。'
        : '无法读取此 PDF，请下载后查看。')
    })
    return () => {
      active = false
      void task?.destroy().catch(() => {})
    }
  }, [file])

  useEffect(() => {
    const element = canvas.current
    if (!document || !element || !width) return
    let active = true
    let renderTask: RenderTask | undefined
    setDrawing(true)
    setError('')
    void document.getPage(pageNumber).then((page) => {
      if (!active) return
      const original = page.getViewport({ scale: 1 })
      const fit = Math.min(width, 1024) / original.width
      const viewport = page.getViewport({ scale: fit * zoom })
      // Bound the backing canvas even for unusually large or long pages.
      const scale = Math.min(window.devicePixelRatio || 1, 2, 4096 / Math.max(viewport.width, viewport.height))
      element.width = Math.max(1, Math.floor(viewport.width * scale))
      element.height = Math.max(1, Math.floor(viewport.height * scale))
      element.style.width = `${Math.round(viewport.width)}px`
      element.style.height = `${Math.round(viewport.height)}px`
      renderTask = page.render({
        canvas: element,
        viewport,
        transform: [scale, 0, 0, scale, 0, 0],
        annotationMode: AnnotationMode.ENABLE,
      })
      return renderTask.promise
    }).catch(() => {
      if (active) setError('无法显示这一页，请翻页或下载文件查看。')
    }).finally(() => {
      if (active) setDrawing(false)
    })
    return () => {
      active = false
      renderTask?.cancel()
    }
  }, [document, pageNumber, width, zoom])

  const changePage = (number: number) => {
    setPageNumber(number)
    if (scroller.current) scroller.current.scrollTop = 0
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {document && (
        <div className="flex shrink-0 flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-slate-200 bg-white px-2 py-1">
          <div className="flex items-center gap-1">
            <Button type="button" variant="ghost" size="icon" aria-label="上一页" title="上一页" disabled={pageNumber === 1} onClick={() => changePage(pageNumber - 1)}>
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <span role="status" className="min-w-16 text-center text-xs tabular-nums text-slate-700">{pageNumber} / {document.numPages}</span>
            <Button type="button" variant="ghost" size="icon" aria-label="下一页" title="下一页" disabled={pageNumber === document.numPages} onClick={() => changePage(pageNumber + 1)}>
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
          <div className="flex items-center gap-1">
            <Button type="button" variant="ghost" size="icon" aria-label="缩小" title="缩小" disabled={zoom <= 0.75} onClick={() => setZoom(zoom - 0.25)}>
              <Minus className="h-4 w-4" />
            </Button>
            <span className="min-w-10 text-center text-xs tabular-nums text-slate-700">{zoom * 100}%</span>
            <Button type="button" variant="ghost" size="icon" aria-label="放大" title="放大" disabled={zoom >= 2} onClick={() => setZoom(zoom + 0.25)}>
              <Plus className="h-4 w-4" />
            </Button>
          </div>
        </div>
      )}
      <div ref={scroller} aria-busy={drawing && !error} className="relative min-h-0 flex-1 overflow-auto bg-slate-100 p-3 [scrollbar-gutter:stable]">
        {error && <p role="alert" className="py-6 text-center text-sm text-rose-700">{error}</p>}
        {!error && drawing && (
          <p role="status" className="sticky top-2 z-10 flex items-center justify-center gap-2 text-sm text-slate-600">
            <Loader2 className="h-4 w-4 animate-spin" />正在渲染预览…
          </p>
        )}
        <canvas
          ref={canvas}
          role="img"
          aria-label={`PDF 第 ${pageNumber} 页`}
          className={error || drawing ? 'hidden' : 'mx-auto block max-w-none bg-white shadow-sm'}
        />
      </div>
    </div>
  )
}
