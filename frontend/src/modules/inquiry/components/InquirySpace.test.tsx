// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactFlowProps } from 'reactflow';
import { useInquiryStore } from '../store/useInquiryStore';
import type { InquiryNodeData, InquiryNodeType } from '../types';
import { InquirySpace } from './InquirySpace';

const mocks = vi.hoisted(() => ({
    actions: {
        canEdit: true, isHydrated: true, isConnected: true, loadError: null as string | null,
        projectId: 'group-a', createNode: vi.fn(), updateNode: vi.fn(), deleteNode: vi.fn(),
        onNodesChange: vi.fn(), onConnect: vi.fn(), retryLoad: vi.fn(),
        convertCardToNode: vi.fn(), trackInquiryResearchEvent: vi.fn(),
    },
    upload: vi.fn(),
    trackBehavior: vi.fn(),
    flow: { current: {} as ReactFlowProps },
}));

vi.mock('./InquiryContext', () => ({
    InquiryProvider: ({ children }: { children: React.ReactNode }) => children,
    useInquiryActions: () => mocks.actions,
}));
vi.mock('reactflow', async (importOriginal) => {
    const actual = await importOriginal<typeof import('reactflow')>();
    const { useEffect } = await import('react');
    const instance = { screenToFlowPosition: (point: { x: number; y: number }) => point };
    const Empty = () => null;
    function MockReactFlow(props: ReactFlowProps) {
        mocks.flow.current = props;
        const { onInit } = props;
        useEffect(() => { onInit?.(instance as never); }, [onInit]);
        return null;
    }
    return {
        ...actual, Background: Empty, Controls: Empty, MiniMap: Empty,
        default: MockReactFlow,
    };
});
vi.mock('../../../hooks/common/useBehaviorTracking', () => ({
    useBehaviorTracking: () => ({ trackBehavior: mocks.trackBehavior }),
}));
vi.mock('../../../services/tracking/TrackingService', () => ({
    trackingService: { trackResearchEvent: mocks.actions.trackInquiryResearchEvent },
}));
vi.mock('../../../services/api/storage', () => ({
    storageService: {
        uploadResourceFile: mocks.upload,
        getResourceViewUrl: (id: string) => `/api/v1/storage/resources/${id}/view`,
    },
}));

const resourceId = '0123456789abcdef01234567';
const store = useInquiryStore.getState;
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const newCard = (name: string) => { click('新建'); click(name); };
const board = () => <InquirySpace projectId="group-a" />;
const events = (type: string) => mocks.actions.trackInquiryResearchEvent.mock.calls
    .filter(([name]) => name === type).map(([, payload]) => payload);

beforeEach(() => {
    vi.resetAllMocks();
    Object.assign(mocks.actions, { canEdit: true, isHydrated: true, loadError: null });
    store().setFullState([], [], [], 'group-a');
    mocks.actions.createNode.mockImplementation((type: InquiryNodeType, position, data: InquiryNodeData) => {
        const before = store();
        const id = `node-${before.nodes.length + 1}`;
        before.setFullState([...before.nodes, { id, type, position, data }], before.edges, before.scrapbook);
        return id;
    });
    mocks.actions.updateNode.mockImplementation((id: string, patch: { data: Partial<InquiryNodeData> }) => {
        const before = store();
        before.setFullState(before.nodes.map(node => node.id === id
            ? { ...node, data: { ...node.data, ...patch.data } } : node), before.edges, before.scrapbook);
    });
    mocks.actions.deleteNode.mockImplementation((id: string) => {
        const before = store();
        before.setFullState(before.nodes.filter(node => node.id !== id),
            before.edges.filter(edge => edge.source !== id && edge.target !== id), before.scrapbook);
    });
});
afterEach(cleanup);

describe('inquiry whiteboard', () => {
    it('offers all five text-card types and records their actual node IDs', () => {
        render(board());
        for (const label of ['核心主张', '证据', '相反观点', '反驳', '便签']) newCard(label);
        expect(store().nodes.map(node => node.type)).toEqual(['claim', 'evidence', 'counter-argument', 'rebuttal', 'note']);
        expect(events('node_add').map(event => event.node_id)).toEqual(store().nodes.map(node => node.id));
        const nodes = store().nodes;
        for (const [index, node] of nodes.entries()) {
            expect(nodes.slice(0, index).every(previous =>
                Math.abs(node.position.x - previous.position.x) >= 240 ||
                Math.abs(node.position.y - previous.position.y) >= 100
            )).toBe(true);
        }
    });

    it('uploads a scoped image resource and tracks the image card and resource IDs together', async () => {
        mocks.upload.mockResolvedValue({ id: resourceId, filename: 'diagram.png' });
        render(board());
        const input = screen.getByLabelText('选择画布图片');
        const file = new File(['bytes'], 'diagram.png', { type: 'image/png' });
        fireEvent.change(input, { target: { files: [file] } });
        await waitFor(() => expect(events('node_add')).toEqual([expect.objectContaining({
            node_id: 'node-1', node_type: 'image', resource_id: resourceId, action_source: 'file_picker',
        })]));
        expect(mocks.upload).toHaveBeenCalledWith({ file, project_id: 'group-a', source_type: 'inquiry_material' });
        expect(store().nodes[0].data.imageUrl).toBe(`/api/v1/storage/resources/${resourceId}/view`);
    });

    it('saves only the edited text once and preserves the latest source fields', () => {
        render(board());
        newCard('便签');
        const textbox = screen.getByRole('textbox', { name: '文本' });
        fireEvent.change(textbox, { target: { value: 'fir' } });
        fireEvent.change(textbox, { target: { value: 'final' } });
        fireEvent.blur(textbox);
        expect(mocks.actions.updateNode).not.toHaveBeenCalled();
        expect(events('node_content_commit')).toEqual([]);
        act(() => store().setFullState(store().nodes.map(node =>
            ({ ...node, data: { ...node.data, sourceTitle: 'Remote metadata' } })), [], []));
        click('保存内容');
        expect(mocks.actions.updateNode.mock.calls).toEqual([['node-1', { data: { content: 'final' } }]]);
        expect(store().nodes[0].data.sourceTitle).toBe('Remote metadata');
        expect(events('node_content_commit')).toEqual([{
            node_id: 'node-1', node_type: 'note', content_length: 5, previous_content_length: 0,
        }]);
    });

    it('does not save a conflicting draft when the inspector closes', () => {
        render(board());
        newCard('便签');
        fireEvent.change(screen.getByRole('textbox', { name: '文本' }), { target: { value: 'draft' } });
        act(() => store().setFullState(store().nodes.map(node =>
            ({ ...node, data: { ...node.data, content: 'remote' } })), [], []));
        expect(screen.getByRole('alert').textContent).toContain('组员已更新');
        expect((screen.getByRole('button', { name: '保存内容' }) as HTMLButtonElement).disabled).toBe(true);
        click('关闭节点详情');
        expect(mocks.actions.updateNode).not.toHaveBeenCalled();
        expect(events('node_content_commit')).toEqual([]);
        expect(store().nodes[0].data.content).toBe('remote');
    });

    it('tracks successful connections and keyboard deletion using node and edge IDs once', () => {
        render(board());
        newCard('核心主张');
        newCard('证据');
        const connection = { source: 'node-1', target: 'node-2', sourceHandle: 'r-s', targetHandle: 'l-t' };
        mocks.actions.onConnect.mockReturnValueOnce('edge-1').mockReturnValueOnce(null);
        const before = store();
        act(() => before.setFullState(before.nodes, [{ ...connection, id: 'edge-1', data: { label: 'supports' } }], []));
        act(() => {
            mocks.flow.current.onConnect?.(connection);
            mocks.flow.current.onConnect?.(connection);
        });
        expect(events('edge_add')).toEqual([expect.objectContaining({ edge_id: 'edge-1', source_id: 'node-1', target_id: 'node-2' })]);
        click('框选');
        expect(mocks.flow.current.selectionOnDrag).toBe(true);
        expect(mocks.flow.current.panOnDrag).toEqual([1, 2]);
        fireEvent.keyDown(screen.getByRole('region', { name: '论证白板' }), { key: 'Delete' });
        click('删除');
        expect(events('node_delete')).toEqual([expect.objectContaining({ node_id: 'node-2' })]);
        expect(events('edge_delete')).toEqual([expect.objectContaining({ edge_id: 'edge-1', action_source: 'node_delete_cascade' })]);
        expect(events('node_remove')).toEqual([]);
    });

    it('shows retry on a load failure and prevents mutation in view-only mode', () => {
        Object.assign(mocks.actions, { canEdit: false, isHydrated: false, loadError: '白板加载失败' });
        const { rerender } = render(board());
        expect(screen.getByRole('alert').textContent).toBe('白板加载失败');
        click('重新加载');
        expect(mocks.actions.retryLoad).toHaveBeenCalledTimes(1);
        Object.assign(mocks.actions, { isHydrated: true, loadError: null });
        rerender(board());
        expect(screen.getByText('只读')).toBeTruthy();
        expect(screen.queryByRole('button', { name: '新建' })).toBeNull();
        expect(screen.queryByRole('button', { name: '保存白板' })).toBeNull();
        expect(mocks.flow.current.nodesDraggable).toBe(false);
        expect(mocks.flow.current.nodesConnectable).toBe(false);
        click('素材池');
        expect(screen.queryByRole('button', { name: '新增素材' })).toBeNull();
    });
});
