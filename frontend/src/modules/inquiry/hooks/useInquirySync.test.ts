// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAuthStore } from '../../../stores/authStore';
import { useInquiryStore } from '../store/useInquiryStore';
import type { BoardResponse } from '../../../services/api/inquiry';
import { useInquirySync } from './useInquirySync';

const api = vi.hoisted(() => ({ getBoard: vi.fn(), changeBoard: vi.fn() }));
vi.mock('../../../services/api/inquiry', () => ({ inquiryService: api }));
vi.mock('../../../services/sync/SyncService', () => ({
    syncService: { on: vi.fn(), off: vi.fn(), joinRoom: async () => undefined, leaveRoom: vi.fn() },
}));

const node = (id: string) => ({ id, type: 'note', position: { x: 0, y: 0 }, data: { label: id } });
function snapshot(version: number, ids: string[], canEdit = true): BoardResponse {
    return { version, can_edit: canEdit, updated_at: null, board: { nodes: ids.map(node), edges: [], scrapbook: [] } };
}
const idsOnScreen = () => useInquiryStore.getState().nodes.map(item => item.id);

beforeEach(() => {
    useAuthStore.setState({ user: { id: 'me', username: 'Learner', role: 'student', email: '',
        settings: {}, is_active: true, created_at: '2026-06-04T00:00:00Z' } });
});
afterEach(() => {
    cleanup();
    useAuthStore.setState({ user: null });
    vi.resetAllMocks();
});

it('retries the same object mutation after reconnecting and retains a peer node', async () => {
    let localId = '';
    api.getBoard.mockResolvedValueOnce(snapshot(10, ['existing']));
    api.changeBoard.mockRejectedValueOnce(new Error('temporarily offline'));
    const view = renderHook(() => useInquirySync('project-one'));
    await waitFor(() => expect(view.result.current.isHydrated).toBe(true));
    act(() => { localId = view.result.current.createNode('note', { x: 20, y: 40 }, { content: 'New idea' }) ?? ''; });
    await waitFor(() => expect(view.result.current.saveError).toContain('会重试'));
    expect(idsOnScreen()).toEqual(['existing', localId]);
    expect(view.result.current.isDirty).toBe(true);

    api.getBoard.mockResolvedValue(snapshot(11, ['existing', 'peer']));
    api.changeBoard.mockResolvedValue(snapshot(12, ['existing', 'peer', localId]));
    act(() => window.dispatchEvent(new Event('online')));
    await waitFor(() => expect(view.result.current.isDirty).toBe(false));
    expect(idsOnScreen()).toEqual(['existing', 'peer', localId]);
    expect(api.changeBoard.mock.calls[1]).toEqual(api.changeBoard.mock.calls[0]);
});

it('never opens an empty editing canvas on a failed load or applies a previous group response', async () => {
    let finish: (data: BoardResponse) => void = () => {};
    api.getBoard.mockImplementationOnce(() => new Promise<BoardResponse>(resolve => { finish = resolve; }));
    api.getBoard.mockRejectedValueOnce(new Error('load failed'));
    const view = renderHook(({ project }) => useInquirySync(project), { initialProps: { project: 'old-group' } });
    view.rerender({ project: 'new-group' });
    await waitFor(() => expect(view.result.current.loadError).toContain('加载失败'));
    await act(async () => { finish(snapshot(7, ['private-old-card'])); });
    expect(idsOnScreen()).toEqual([]);
    expect(view.result.current.isHydrated).toBe(false);
    expect(view.result.current.createNode('note', { x: 0, y: 0 })).toBeNull();
    expect(api.changeBoard).not.toHaveBeenCalled();

    api.getBoard.mockResolvedValue(snapshot(1, ['new-card'], false));
    await act(async () => { await view.result.current.retryLoad(); });
    expect(idsOnScreen()).toEqual(['new-card']);
    expect(view.result.current.canEdit).toBe(false);
    expect(view.result.current.createNode('note', { x: 0, y: 0 })).toBeNull();
});
