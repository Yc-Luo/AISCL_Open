// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ModelConfigTestResult } from '../../../../services/api/admin'
import api from '../../../../services/api/client'
import SystemConfig from './SystemConfig'

vi.mock('../../../../services/api/client', () => ({
    default: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}))

const get = vi.mocked(api.get)
const post = vi.mocked(api.post)
const put = vi.mocked(api.put)
const basePath = '/admin/system-configs'
const llm = '对话模型服务 (Chat LLM)'
const embedding = '向量模型服务 (Embedding)'
const webSearch = '联网检索（可选）'
const documentParse = '文档解析服务 (MinerU)'
const modelPlaceholder = /如：Qwen\/Qwen3-235B/

const section = (name: string) => within(screen.getByRole('heading', { name }).parentElement!.parentElement!)
const testButton = (name: string) => section(name).getByRole<HTMLButtonElement>('button', { name: '测试当前配置' })
const saveButton = (name: string) => section(name).getByRole<HTMLButtonElement>('button', { name: '保存配置' })
const change = (placeholder: string | RegExp, value: string) => {
    fireEvent.change(screen.getByPlaceholderText(placeholder), { target: { value } })
}
const select = (name: string, value: string) => {
    fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } })
}
const load = async () => {
    render(<SystemConfig />)
    await screen.findByRole('heading', { name: '系统配置' })
}

function pendingProbe() {
    let resolve!: (response: { data: ModelConfigTestResult }) => void
    const promise = new Promise<{ data: ModelConfigTestResult }>(done => { resolve = done })
    post.mockReturnValueOnce(promise)
    return resolve
}

beforeEach(() => {
    get.mockResolvedValue({ data: [] })
    put.mockResolvedValue({ data: {} })
})

afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.resetAllMocks()
})

const probes = [
    {
        name: llm, service: 'llm', path: 'test-llm',
        edit: () => {
            change(/如：openai_compatible、openai、deepseek/, 'deepseek')
            change(/如：https:\/\/api.siliconflow/, 'https://llm.example.test/v1')
            change(modelPlaceholder, 'draft-llm')
            change(/如：sk-\.\.\.；已配置/, '********')
            change(/多个 Key 用英文逗号/, 'draft-key-a\ndraft-key-b')
        },
        body: { provider: 'deepseek', base_url: 'https://llm.example.test/v1', model: 'draft-llm', api_key: '********', api_key_pool: 'draft-key-a\ndraft-key-b' },
    },
    {
        name: embedding, service: 'embedding', path: 'test-embedding',
        edit: () => {
            change(/如：minimax、openai_compatible/, 'openai_compatible')
            change(/如：https:\/\/api.minimax.chat/, 'https://embedding.example.test/v1')
            change(/如：embo-01/, 'draft-embedding')
            change(/可填写独立 Embedding Key/, 'draft-embedding-key')
            change(/MiniMax 常用/, 'query')
            change(/MiniMax 需要填写 Group ID/, 'draft-group')
            change(/如：1024、1536/, '1024')
        },
        body: { provider: 'openai_compatible', base_url: 'https://embedding.example.test/v1', model: 'draft-embedding', api_key: 'draft-embedding-key', embedding_type: 'query', group_id: 'draft-group', dimensions: 1024 },
    },
    {
        name: webSearch, service: 'web_search', path: 'test-web-search',
        edit: () => {
            change(/如：searxng、tavily/, 'tavily')
            change(/如：https:\/\/your-searxng/, 'https://search.example.test')
            change(/Tavily\/Brave\/Bing/, 'draft-search-key')
            select('学生主动检索', 'true')
            change('3', '5')
        },
        body: { provider: 'tavily', base_url: 'https://search.example.test', api_key: 'draft-search-key', enabled: false, learner_enabled: true, max_results: 5 },
    },
    {
        name: documentParse, service: 'document_parse', path: 'test-document-parse',
        edit: () => {
            change('mineru 或 none', 'mineru')
            change('https://mineru.net', 'https://parse.example.test')
            change(/Bearer Token/, 'draft-parse-token')
            change('vlm 或 pipeline', 'pipeline')
            change('ch', 'en')
            const [table, formula] = section(documentParse).getAllByPlaceholderText('true 或 false')
            fireEvent.change(table, { target: { value: 'false' } })
            fireEvent.change(formula, { target: { value: 'yes' } })
            change('扫描件可填 true', 'true')
        },
        body: { provider: 'mineru', base_url: 'https://parse.example.test', api_token: 'draft-parse-token', model_version: 'pipeline', language: 'en', enable_table: false, enable_formula: true, is_ocr: true },
    },
]

it.each(probes)('sends the exact $service draft without writes on success or failure', async ({ name, service, path, edit, body }) => {
    const consoleError = vi.spyOn(console, 'error')
    post.mockResolvedValueOnce({ data: { success: true, service } })
        .mockResolvedValueOnce({ data: { success: false, service, error: '供应商不可用' } })
        .mockRejectedValueOnce({ config: { data: body }, response: { data: { detail: 'private-draft-diagnostics' } } })
    await load()
    edit()

    for (const status of ['连通性测试通过', '测试失败：供应商不可用', '测试失败：请求测试接口失败']) {
        fireEvent.click(testButton(name))
        await section(name).findByText(status)
        expect(section(name).getByText('测试不修改已保存配置')).toBeTruthy()
        expect(put).not.toHaveBeenCalled()
    }
    expect(post.mock.calls).toEqual(Array.from({ length: 3 }, () => [`${basePath}/${path}`, body]))
    expect(screen.queryByText('private-draft-diagnostics')).toBeNull()
    expect(consoleError).not.toHaveBeenCalled()
})

it('discards late and displayed results on relevant edits while other probes stay independent', async () => {
    const finishLLM = pendingProbe()
    post.mockResolvedValueOnce({ data: { success: true, service: 'embedding' } })
    await load()
    fireEvent.click(testButton(llm))
    expect(saveButton(llm).disabled).toBe(true)
    expect(screen.getByRole<HTMLButtonElement>('button', { name: '保存并生效' }).disabled).toBe(true)
    expect(saveButton(embedding).disabled).toBe(false)
    fireEvent.click(testButton(embedding))
    await section(embedding).findByText('连通性测试通过')
    expect(post).toHaveBeenLastCalledWith(`${basePath}/test-embedding`, expect.objectContaining({ dimensions: null }))

    change(modelPlaceholder, 'edited-model')
    change(modelPlaceholder, 'gpt-4o')
    expect(saveButton(llm).disabled).toBe(true)
    await act(async () => { finishLLM({ data: { success: true, service: 'llm' } }) })
    expect(section(llm).queryByRole('status')).toBeNull()
    expect(saveButton(llm).disabled).toBe(false)
    expect(section(embedding).getByText('连通性测试通过')).toBeTruthy()
    change(/如：embo-01/, 'edited-embedding')
    expect(section(embedding).queryByRole('status')).toBeNull()
    expect(put).not.toHaveBeenCalled()
})

it('clears displayed results and discards pending results when configs are reset', async () => {
    post.mockResolvedValueOnce({ data: { success: true, service: 'embedding' } })
    const finishParse = pendingProbe()
    await load()
    fireEvent.click(testButton(embedding))
    await section(embedding).findByText('连通性测试通过')
    fireEvent.click(testButton(documentParse))
    fireEvent.click(screen.getByRole('button', { name: '重置' }))
    await screen.findByRole('heading', { name: '系统配置' })
    expect(get).toHaveBeenCalledTimes(2)
    expect(section(embedding).queryByRole('status')).toBeNull()
    await act(async () => { finishParse({ data: { success: false, service: 'document_parse', error: 'late failure' } }) })
    expect(section(documentParse).queryByRole('status')).toBeNull()
    expect(put).not.toHaveBeenCalled()
})

it('saves both disabled web search flags with a blank provider without probing', async () => {
    get.mockResolvedValue({ data: [
        { key: 'web_search_enabled', value: 'true' },
        { key: 'web_search_learner_enabled', value: 'true' },
    ] })
    await load()
    select('AI 联网兜底', 'false')
    select('学生主动检索', 'false')
    change(/如：searxng、tavily/, '')
    expect(put).not.toHaveBeenCalled()
    fireEvent.click(saveButton(webSearch))

    await screen.findByRole('dialog', { name: '联网搜索配置已同步' })
    expect(post).not.toHaveBeenCalled()
    expect(put.mock.calls).toEqual([
        [`${basePath}/web_search_enabled`, 'false'],
        [`${basePath}/web_search_learner_enabled`, 'false'],
        [`${basePath}/web_search_provider`, ''],
        [`${basePath}/web_search_key`, ''],
        [`${basePath}/web_search_base_url`, ''],
        [`${basePath}/web_search_max_results`, '3'],
    ].map(([url, value]) => [url, expect.objectContaining({ value })]))
})

it('only adds a candidate to the local model pool after its own probe succeeds', async () => {
    post.mockResolvedValueOnce({ data: { success: false, service: 'llm', error: '候选模型不可用' } })
        .mockResolvedValueOnce({ data: { success: true, service: 'llm' } })
    await load()
    fireEvent.click(screen.getByRole('button', { name: '添加模型' }))
    const dialog = within(screen.getByRole('dialog', { name: '添加自定义模型' }))
    change('如：智谱 GLM-4', 'Draft Candidate')
    change(/如：deepseek-chat、MiniMax/, 'draft-candidate')
    change('https://api.example.com/v1', 'https://candidate.example.test/v1')
    change('sk-...', 'draft-candidate-key')

    fireEvent.click(dialog.getByRole('button', { name: '测试通过并添加' }))
    await dialog.findByText('测试失败：候选模型不可用')
    expect(screen.getByText('暂无模型池配置，点击上方按钮添加')).toBeTruthy()
    fireEvent.click(dialog.getByRole('button', { name: '测试通过并添加' }))
    await screen.findByText('Draft Candidate', { selector: 'p' })

    expect(post.mock.calls).toEqual(Array.from({ length: 2 }, () => [`${basePath}/test-llm-model`, {
        id: 'draft-candidate', provider: 'openai_compatible', base_url: 'https://candidate.example.test/v1', api_key: 'draft-candidate-key',
    }]))
    expect(put).not.toHaveBeenCalled()
})
