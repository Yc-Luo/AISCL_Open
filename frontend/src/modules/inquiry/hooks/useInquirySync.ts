import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isAxiosError } from 'axios';
import { applyNodeChanges, type Connection, type Edge, type EdgeChange, type Node, type NodeChange, type XYPosition } from 'reactflow';
import { v4 as uuid } from 'uuid';
import { inquiryService, type BoardResponse } from '../../../services/api/inquiry';
import { syncService } from '../../../services/sync/SyncService';
import { useAuthStore } from '../../../stores/authStore';
import { useSyncStore } from '../../../stores/syncStore';
import { applyBoardChanges, emptyBoard } from '../store/boardChanges';
import { useInquiryStore } from '../store/useInquiryStore';
import type { BoardChange, BoardMutation, InquiryBoard, InquiryCardType, InquiryEdgeData, InquiryNodeData, InquiryNodeType } from '../types';

interface Outbox {
    pending: BoardMutation[];
    running: Promise<void> | null;
}

const outboxes = new Map<string, Outbox>();
useAuthStore.subscribe((state, previous) => {
    if (state.user?.id !== previous.user?.id) outboxes.clear();
});

function projectOutbox(actorId: string, projectId: string): Outbox {
    const key = `${actorId}:${projectId}`;
    let queue = outboxes.get(key);
    if (!queue) {
        queue = { pending: [], running: null };
        outboxes.set(key, queue);
    }
    return queue;
}

export function useInquirySync(projectId: string) {
    const actorId = useAuthStore(state => state.user?.id || '');
    const username = useAuthStore(state => state.user?.username || '');
    const connectionStatus = useSyncStore(state => state.connectionStatus);
    const queue = useMemo(() => projectOutbox(actorId, projectId), [actorId, projectId]);
    const actor = useMemo(() => ({ id: actorId, username }), [actorId, username]);

    const [isHydrated, setIsHydrated] = useState(false);
    const [canEdit, setCanEdit] = useState(false);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);
    const [lastSavedAt, setLastSavedAt] = useState<string | null>(null);
    const [isDirty, setIsDirty] = useState(false);
    const [isSavingSnapshot, setIsSavingSnapshot] = useState(false);
    const active = useRef(false);
    const session = useRef<AbortController | null>(null);
    const version = useRef<number>();
    const committed = useRef<InquiryBoard>(emptyBoard());
    const editAllowed = useRef(false);

    const optimisticBoard = useCallback(() => queue.pending.reduce(
        (board, mutation) => applyBoardChanges(board, mutation.changes, actor), committed.current,
    ), [queue, actor]);

    const paint = useCallback(() => {
        if (!active.current) return;
        const board = optimisticBoard();
        const store = useInquiryStore.getState();
        const previous = new Map((store.projectId === projectId ? store.nodes : []).map(node => [node.id, node]));
        const nodes = board.nodes.map(node => {
            const local = previous.get(node.id);
            return { ...node, selected: local?.selected ?? false, width: local?.width, height: local?.height,
                dragging: local?.dragging, position: local?.dragging ? local.position : node.position };
        });
        const selectedEdges = new Set((store.projectId === projectId ? store.edges : []).filter(edge => edge.selected).map(edge => edge.id));
        store.setFullState(nodes, board.edges.map(edge => ({ ...edge, selected: selectedEdges.has(edge.id) })), board.scrapbook, projectId);
        setIsDirty(queue.pending.length > 0);
    }, [optimisticBoard, projectId, queue]);

    const accept = useCallback((response: BoardResponse, signal?: AbortSignal) => {
        if (!active.current || signal?.aborted || (version.current !== undefined && response.version < version.current)) return;
        editAllowed.current = response.can_edit;
        setCanEdit(response.can_edit);
        setLastSavedAt(response.updated_at);
        setLoadError(null);
        if (response.board) {
            version.current = response.version;
            committed.current = response.board;
            setIsHydrated(true);
        }
        paint();
    }, [paint]);

    const refresh = useCallback(async (signal?: AbortSignal) => {
        if (!active.current || !actorId || !projectId) return;
        try {
            const response = await inquiryService.getBoard(projectId, version.current, signal);
            accept(response, signal);
        } catch (failure) {
            if (!active.current || signal?.aborted) return;
            const status = isAxiosError(failure) ? failure.response?.status : undefined;
            if (status === 401 || status === 403 || status === 404) {
                editAllowed.current = false;
                version.current = undefined;
                committed.current = emptyBoard();
                queue.pending.length = 0;
                useInquiryStore.getState().clearAll();
                setIsHydrated(false);
                setCanEdit(false);
                setLoadError('当前小组白板不可访问。');
            } else if (version.current === undefined) {
                setLoadError('白板加载失败，请重试。');
            }
        }
    }, [accept, actorId, projectId, queue]);

    const saveToBackend = useCallback(async () => {
        if (queue.running) return queue.running;
        if (!queue.pending.length || !editAllowed.current) return;
        const signal = session.current?.signal;
        const visible = () => active.current && !signal?.aborted;
        if (visible()) setIsSavingSnapshot(true);
        const task = async () => {
            while (queue.pending.length && useAuthStore.getState().user?.id === actorId) {
                const mutation = queue.pending[0];
                try {
                    const response = await inquiryService.changeBoard(projectId, mutation);
                    if (queue.pending[0] === mutation) queue.pending.shift();
                    accept(response, signal);
                    if (visible()) setSaveError(null);
                } catch (failure) {
                    const status = isAxiosError(failure) ? failure.response?.status : undefined;
                    const rejected = status === 401 || status === 403 || status === 404 || status === 413 || status === 422;
                    if (rejected && queue.pending[0] === mutation) queue.pending.shift();
                    if (status === 401 || status === 403 || status === 404) {
                        queue.pending.length = 0;
                        if (visible()) void refresh(signal);
                    }
                    if (visible()) {
                        if (rejected) paint();
                        setSaveError(rejected ? '这次修改未保存。请检查编辑权限或内容后重试。' : '尚未保存，连接恢复后会重试。');
                    }
                    throw failure;
                }
            }
        };
        queue.running = task().finally(() => {
            queue.running = null;
            if (visible()) {
                setIsSavingSnapshot(false);
                setIsDirty(queue.pending.length > 0);
            }
        });
        return queue.running;
    }, [accept, actorId, paint, projectId, queue, refresh]);

    useEffect(() => {
        if (!projectId || !actorId) return;
        const controller = new AbortController();
        session.current = controller;
        active.current = true;
        version.current = undefined;
        editAllowed.current = false;
        committed.current = emptyBoard();
        setIsHydrated(false);
        setCanEdit(false);
        setLoadError(null);
        setSaveError(null);
        setLastSavedAt(null);
        setIsDirty(queue.pending.length > 0);
        setIsSavingSnapshot(false);
        useInquiryStore.getState().setFullState([], [], [], projectId);

        const roomId = `inquiry:${projectId}`;
        const readAndRetry = () => {
            void refresh(controller.signal).then(() => {
                if (!controller.signal.aborted) void saveToBackend().catch(() => undefined);
            });
        };
        const onRevision = (operation: { roomId: string; data?: { board_version?: number } }) => {
            if (operation.roomId === roomId && (operation.data?.board_version ?? -1) > (version.current ?? -1)) {
                void refresh(controller.signal);
            }
        };
        syncService.on('operation:inquiry', onRevision);
        void syncService.joinRoom(roomId, 'inquiry').catch(() => undefined);
        readAndRetry();
        const timer = window.setInterval(() => {
            if (document.visibilityState !== 'hidden' || queue.pending.length) readAndRetry();
        }, 5000);
        const beforeUnload = (event: BeforeUnloadEvent) => {
            if (!queue.pending.length) return;
            event.preventDefault();
            event.returnValue = '';
        };
        window.addEventListener('beforeunload', beforeUnload);
        window.addEventListener('online', readAndRetry);
        return () => {
            active.current = false;
            controller.abort();
            syncService.off('operation:inquiry', onRevision);
            syncService.leaveRoom(roomId, 'inquiry');
            window.clearInterval(timer);
            window.removeEventListener('beforeunload', beforeUnload);
            window.removeEventListener('online', readAndRetry);
            if (useInquiryStore.getState().projectId === projectId) useInquiryStore.getState().clearAll();
        };
    }, [actorId, projectId, queue, refresh, saveToBackend]);

    const enqueue = useCallback((changes: BoardChange[]): boolean => {
        if (!changes.length || !editAllowed.current || !active.current) return false;
        for (let start = 0; start < changes.length; start += 100) {
            queue.pending.push({ mutation_id: uuid(), changes: changes.slice(start, start + 100) });
        }
        paint();
        void saveToBackend().catch(() => undefined);
        return true;
    }, [paint, queue, saveToBackend]);

    const onNodesChange = useCallback((changes: NodeChange[]) => {
        const store = useInquiryStore.getState();
        if (!active.current || store.projectId !== projectId) return;
        const local = changes.filter(change => change.type === 'dimensions' || change.type === 'select'
            || (change.type === 'position' && editAllowed.current));
        store.setFullState(applyNodeChanges(local, store.nodes) as typeof store.nodes, store.edges, store.scrapbook, projectId);
        if (!editAllowed.current) return;
        const saved = new Map(optimisticBoard().nodes.map(node => [node.id, node]));
        const commands: BoardChange[] = [];
        for (const change of changes) {
            if (change.type === 'remove' && saved.has(change.id)) {
                commands.push({ action: 'node_delete', id: change.id });
            } else if (change.type === 'position' && change.dragging !== true) {
                const before = saved.get(change.id)?.position;
                const current = change.position ?? store.nodes.find(node => node.id === change.id)?.position;
                if (before && current && (before.x !== current.x || before.y !== current.y)) {
                    commands.push({ action: 'node_update', id: change.id, position: current });
                }
            }
        }
        enqueue(commands);
    }, [enqueue, optimisticBoard, projectId]);

    const onEdgesChange = useCallback((changes: EdgeChange[]) => {
        const store = useInquiryStore.getState();
        if (store.projectId !== projectId) return;
        const selections = new Map(changes.filter(change => change.type === 'select').map(change => [change.id, change.selected]));
        if (selections.size) {
            store.setFullState(store.nodes, store.edges.map(edge => selections.has(edge.id) ? { ...edge, selected: selections.get(edge.id) } : edge),
                store.scrapbook, projectId);
        }
        enqueue(changes.flatMap(change => change.type === 'remove' && store.edges.some(edge => edge.id === change.id)
            ? [{ action: 'edge_delete' as const, id: change.id }] : []));
    }, [enqueue, projectId]);

    const createNode = useCallback((type: InquiryNodeType, position: XYPosition, data?: Partial<InquiryNodeData>) => {
        const id = `node-${uuid()}`;
        const { label = '', content, sourceUrl, sourceRef, sourceTitle, imageUrl } = data ?? {};
        return enqueue([{ action: 'node_create', id, type, position, data: { label, content, sourceUrl, sourceRef, sourceTitle, imageUrl } }]) ? id : null;
    }, [enqueue]);

    const updateNode = useCallback((id: string, updates: Partial<Pick<Node, 'type' | 'selected' | 'position'>> & {
        data?: Partial<InquiryNodeData>;
    }) => {
        const store = useInquiryStore.getState();
        if (store.projectId !== projectId) return;
        const current = store.nodes.find(node => node.id === id);
        if (!current) return;
        if (updates.selected !== undefined) {
            store.setFullState(store.nodes.map(node => node.id === id ? { ...node, selected: updates.selected } : node),
                store.edges, store.scrapbook, projectId);
        }
        const data: NonNullable<Extract<BoardChange, { action: 'node_update' }>['data']> = {};
        for (const key of ['label', 'content', 'sourceRef', 'sourceUrl', 'sourceTitle', 'imageUrl'] as const) {
            if (updates.data?.[key] !== undefined && updates.data[key] !== current.data[key]) data[key] = updates.data[key];
        }
        const type = updates.type !== current.type ? updates.type as InquiryNodeType | undefined : undefined;
        if (type || updates.position || Object.keys(data).length) enqueue([{ action: 'node_update', id, type, position: updates.position, data }]);
    }, [enqueue, projectId]);

    const onConnect = useCallback((params: Connection) => {
        if (!params.source || !params.target || params.source === params.target) return null;
        const store = useInquiryStore.getState();
        const { source, target, sourceHandle, targetHandle } = params;
        if (store.edges.some(edge => edge.source === source && edge.target === target &&
            (edge.sourceHandle ?? null) === sourceHandle && (edge.targetHandle ?? null) === targetHandle)) return null;
        const id = `edge-${uuid()}`;
        return enqueue([{ action: 'edge_create', id, source, target, sourceHandle, targetHandle, relation: 'supports' }]) ? id : null;
    }, [enqueue]);

    const addCard = useCallback((content: string, type: InquiryCardType = 'text', sourceUrl?: string, sourceTitle?: string, imageUrl?: string) => (
        enqueue([{ action: 'card_create', id: `card-${uuid()}`, type, data: { content, sourceUrl, sourceTitle, imageUrl } }])
    ), [enqueue]);

    const convertCardToNode = useCallback((id: string, position: XYPosition, type: InquiryNodeType) => {
        const card = useInquiryStore.getState().scrapbook.find(item => item.id === id);
        return card ? createNode(type, position, { label: card.type, sourceRef: id,
            content: card.content, sourceUrl: card.sourceUrl, sourceTitle: card.sourceTitle, imageUrl: card.imageUrl }) : null;
    }, [createNode]);

    const deleteNode = useCallback((id: string) => enqueue([{ action: 'node_delete', id }]), [enqueue]);
    const deleteEdge = useCallback((id: string) => enqueue([{ action: 'edge_delete', id }]), [enqueue]);
    const deleteCard = useCallback((id: string) => enqueue([{ action: 'card_delete', id }]), [enqueue]);
    const updateEdge = useCallback((id: string, updates: Partial<Edge<InquiryEdgeData>>) => (
        updates.data?.label ? enqueue([{ action: 'edge_update', id, relation: updates.data.label }]) : false
    ), [enqueue]);
    const retryLoad = useCallback(() => refresh(session.current?.signal), [refresh]);

    return {
        onNodesChange, onEdgesChange, onConnect, createNode, addCard, deleteCard, convertCardToNode,
        updateNode, deleteNode, updateEdge, deleteEdge, saveToBackend, retryLoad, canEdit, loadError,
        isConnected: connectionStatus === 'connected', isHydrated, lastSavedAt, saveError, isDirty, isSavingSnapshot,
    };
}
