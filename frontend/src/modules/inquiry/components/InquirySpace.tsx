import React, { useState, useCallback, useLayoutEffect, useMemo, useRef } from 'react';
import ReactFlow, {
    Background,
    Controls,
    MarkerType,
    MiniMap,
    ReactFlowProvider,
    SelectionMode,
    type NodeChange,
    type EdgeChange,
    type Connection,
    type ReactFlowInstance,
    type XYPosition
} from 'reactflow';
import 'reactflow/dist/style.css';

import { useInquiryStore } from '../store/useInquiryStore';
import { ScrapbookSidebar } from './ScrapbookSidebar';
import { InquiryToolbar } from './InquiryToolbar';
import { NodeInspector } from './NodeInspector';
import { ArgumentNode } from './ArgumentNodes';
import { ArgumentEdge } from './ArgumentEdge';
import { argumentCardStyles, inquiryEdgeFields, parseInquirySource } from './whiteboardContent';
import { aiService } from '../../../services/api/ai';
import { InquiryProvider, useInquiryActions } from './InquiryContext';
import { storageService } from '../../../services/api/storage';
import { Toast } from '../../../components/ui/Toast';
import { useBehaviorTracking } from '../../../hooks/common/useBehaviorTracking';
import { trackingService } from '../../../services/tracking/TrackingService';
import { ExperimentVersion } from '../../../types';
import { isAssistantActionEnabled } from '../../../lib/experimentScaffold';
import { Button } from '../../../components/ui/button';
import ConfirmDialog from '../../../components/ui/confirm-dialog';
import type { InquiryEdgeData, InquiryNodeData, InquiryNodeType } from '../types';
import { LoaderCircle, Lock, RefreshCw } from 'lucide-react';

interface InquirySpaceProps {
    projectId: string;
    experimentVersion?: ExperimentVersion | null;
}

const nodeTypes = {
    claim: ArgumentNode,
    evidence: ArgumentNode,
    'counter-argument': ArgumentNode,
    rebuttal: ArgumentNode,
    note: ArgumentNode,
    image: ArgumentNode,
};

const edgeTypes = {
    argument: ArgumentEdge,
};

const MAX_INQUIRY_IMAGE_BYTES = 10 * 1024 * 1024;
const IMAGE_MIME_TYPES = ['image/png', 'image/jpeg', 'image/jpg', 'image/gif', 'image/webp'];
const CARD_TRANSFER_TYPE = 'application/reactflow';
const defaultEdgeOptions = { type: 'argument', markerEnd: { type: MarkerType.ArrowClosed } };
const isValidConnection = (connection: Connection) =>
    Boolean(connection.source && connection.target && connection.source !== connection.target);
const emptySelection = new Set<string>();

function isTextInput(target: EventTarget) {
    return target instanceof HTMLElement && Boolean(target.closest('input, textarea, select, [contenteditable]'));
}

function applySelection(changes: (NodeChange | EdgeChange)[], previous: Set<string>) {
    const next = new Set(previous);
    for (const change of changes) {
        if (change.type === 'select') {
            if (change.selected) next.add(change.id);
            else next.delete(change.id);
        }
    }
    return next;
}

const InquirySpaceInner: React.FC<InquirySpaceProps> = ({ projectId, experimentVersion }) => {
    const reactFlowWrapper = useRef<HTMLDivElement>(null);
    const fileInput = useRef<HTMLInputElement>(null);
    const [reactFlowInstance, setReactFlowInstance] = useState<ReactFlowInstance<InquiryNodeData, InquiryEdgeData> | null>(null);
    const [analyzingType, setAnalyzingType] = useState<'devil_advocate' | 'clustering' | null>(null);
    const [isSaving, setIsSaving] = useState(false);
    const [isUploadingImage, setIsUploadingImage] = useState(false);
    const uploadInProgress = useRef(false);
    const editableProject = useRef<string | null>(null);
    const [selectMode, setSelectMode] = useState(false);
    const [isMarqueeActive, setIsMarqueeActive] = useState(false);
    const [selectedNodes, setSelectedNodes] = useState(emptySelection);
    const [selectedEdges, setSelectedEdges] = useState(emptySelection);
    const [pendingDelete, setPendingDelete] = useState<{
        nodes: string[]; edges: string[]; source: 'node_inspector' | 'canvas_selection';
    } | null>(null);
    const [toast, setToast] = useState<{ message: string; visible: boolean }>({ message: '', visible: false });

    // Track behavior
    const { trackBehavior } = useBehaviorTracking(projectId, 'inquiry');
    const [viewMode, setViewMode] = useState<'scrapbook' | 'argumentation'>('argumentation');

    const nodes = useInquiryStore((state) => state.nodes);
    const edges = useInquiryStore((state) => state.edges);

    const {
        onNodesChange,
        onConnect,
        createNode,
        deleteNode,
        deleteEdge,
        addCard,
        convertCardToNode,
        saveToBackend,
        isConnected,
        isHydrated,
        canEdit,
        loadError,
        retryLoad,
        lastSavedAt,
        saveError,
        isDirty,
        isSavingSnapshot,
        trackInquiryResearchEvent
    } = useInquiryActions();
    const experimentVersionId = experimentVersion?.version_name || undefined;
    const devilAdvocateEnabled = isAssistantActionEnabled(experimentVersion, 'viewpoint_challenge');
    const clusteringEnabled = isAssistantActionEnabled(experimentVersion, 'cognitive_support');

    useLayoutEffect(() => {
        editableProject.current = canEdit && isHydrated && !loadError ? projectId : null;
        return () => { editableProject.current = null; };
    }, [canEdit, isHydrated, loadError, projectId]);

    const flowNodes = useMemo(() => nodes.map(node =>
        Boolean(node.selected) === selectedNodes.has(node.id) ? node : { ...node, selected: selectedNodes.has(node.id) }
    ), [nodes, selectedNodes]);
    const flowEdges = useMemo(() => edges.map(edge =>
        Boolean(edge.selected) === selectedEdges.has(edge.id) ? edge : { ...edge, selected: selectedEdges.has(edge.id) }
    ), [edges, selectedEdges]);
    const activeNodeIds = flowNodes.filter(node => node.selected).map(node => node.id);
    const activeEdgeIds = flowEdges.filter(edge => edge.selected).map(edge => edge.id);
    const selectedCount = activeNodeIds.length + activeEdgeIds.length;
    const inspectedNodeId = !isMarqueeActive && selectedCount === 1 ? activeNodeIds[0] : undefined;

    const selectNode = useCallback((nodeId?: string) => {
        setSelectedNodes(nodeId ? new Set([nodeId]) : emptySelection);
        setSelectedEdges(emptySelection);
    }, []);

    const handleAIAnalysis = useCallback(async () => {
        if (!canEdit) return;
        if (!devilAdvocateEnabled) {
            setToast({ message: "当前暂不开放观点挑战分析。", visible: true });
            return;
        }
        if (nodes.length === 0) {
            setToast({ message: "画布上还没有任何论证内容", visible: true });
            return;
        }

        setAnalyzingType('devil_advocate');
        trackBehavior('ai', 'devil_advocate_start');
        trackingService.trackResearchEvent({
            project_id: projectId,
            experiment_version_id: experimentVersionId,
            actor_type: 'student',
            event_domain: 'scaffold',
            event_type: 'scaffold_request',
            payload: {
                scaffold_layer: 'multi_agent_scaffold',
                scaffold_role: 'viewpoint_challenge',
                trigger_source: 'manual_call',
                trigger_reason: 'devil_advocate',
                node_count: nodes.length,
                edge_count: edges.length,
            }
        });
        try {
            const argumentSummary = nodes.map(n =>
                `[${n.type}] ${n.data.content || n.data.label}`
            ).join('\n');

            const relations = edges.map(e => {
                const source = nodes.find(n => n.id === e.source);
                const target = nodes.find(n => n.id === e.target);
                return `${source?.data.label} -> ${e.data?.label === 'refutes' ? '反驳' : '支持'} -> ${target?.data.label}`;
            }).join('\n');

            const prompt = `目前的论证结构如下：\n内容：\n${argumentSummary}\n关系：\n${relations}\n\n请作为"恶魔代言人"，分析逻辑漏洞并给出 2-3 个对立观点。`;

            const response = await aiService.performAction({
                project_id: projectId,
                action_type: 'devil_advocate',
                context_type: 'whiteboard',
                content: prompt
            });

            if (response?.message && editableProject.current === projectId) {
                addCard(response.message, 'ai_response');
                setToast({ message: "AI 分析完成，建议已加入素材池", visible: true });
                trackBehavior('ai', 'devil_advocate_success');
                trackingService.trackResearchEvent({
                    project_id: projectId,
                    experiment_version_id: experimentVersionId,
                    actor_type: 'ai_assistant',
                    event_domain: 'scaffold',
                    event_type: 'assistant_scaffold_response',
                    payload: {
                        scaffold_layer: 'multi_agent_scaffold',
                        scaffold_role: 'viewpoint_challenge',
                        trigger_source: 'manual_call',
                        trigger_reason: 'devil_advocate',
                        response_mode: 'challenge',
                    }
                });
                setViewMode('scrapbook');
            }
        } catch (e) {
            setToast({ message: "AI 分析失败", visible: true });
        } finally {
            setAnalyzingType(null);
        }
    }, [canEdit, nodes, edges, projectId, addCard, experimentVersionId, trackBehavior, devilAdvocateEnabled]);

    const handleClustering = useCallback(async () => {
        if (!canEdit) return;
        if (!clusteringEnabled) {
            setToast({ message: "当前暂不开放聚类分析。", visible: true });
            return;
        }
        if (nodes.length < 2) {
            setToast({ message: "节点数量较少，请添加更多内容后再进行聚类分析", visible: true });
            return;
        }

        setAnalyzingType('clustering');
        trackBehavior('ai', 'clustering_start');
        trackingService.trackResearchEvent({
            project_id: projectId,
            experiment_version_id: experimentVersionId,
            actor_type: 'student',
            event_domain: 'scaffold',
            event_type: 'scaffold_request',
            payload: {
                scaffold_layer: 'multi_agent_scaffold',
                scaffold_role: 'cognitive_support',
                trigger_source: 'manual_call',
                trigger_reason: 'inquiry_clustering',
                node_count: nodes.length,
            }
        });
        try {
            const content = nodes.map(n => n.data.content || '').filter(Boolean).join('\n--- \n');
            const response = await aiService.performAction({
                project_id: projectId,
                action_type: 'inquiry_clustering',
                context_type: 'whiteboard',
                content: content
            });

            if (response?.message && editableProject.current === projectId) {
                addCard(response.message, 'ai_response');
                setToast({ message: "素材归类建议已加入素材池，可按需拖入中间区域使用", visible: true });
                trackBehavior('ai', 'clustering_success');
                trackingService.trackResearchEvent({
                    project_id: projectId,
                    experiment_version_id: experimentVersionId,
                    actor_type: 'ai_assistant',
                    event_domain: 'scaffold',
                    event_type: 'assistant_scaffold_response',
                    payload: {
                        scaffold_layer: 'multi_agent_scaffold',
                        scaffold_role: 'cognitive_support',
                        trigger_source: 'manual_call',
                        trigger_reason: 'inquiry_clustering',
                        response_mode: 'summary',
                    }
                });
                setViewMode('scrapbook');
            }
        } catch (e) {
            setToast({ message: "聚类分析失败", visible: true });
        } finally {
            setAnalyzingType(null);
        }
    }, [canEdit, nodes, projectId, addCard, experimentVersionId, trackBehavior, clusteringEnabled]);

    const handleNodesChange = useCallback((changes: NodeChange[]) => {
        if (changes.some(change => change.type === 'select')) {
            setSelectedNodes(previous => applySelection(changes, previous));
        }
        const layoutChanges = changes.filter(change => change.type === 'dimensions' || (canEdit && change.type === 'position'));
        if (layoutChanges.length) onNodesChange(layoutChanges);
    }, [canEdit, onNodesChange]);

    const handleEdgesChange = useCallback((changes: EdgeChange[]) => {
        if (changes.some(change => change.type === 'select')) {
            setSelectedEdges(previous => applySelection(changes, previous));
        }
    }, []);

    const handleConnect = useCallback((params: Connection) => {
        if (!canEdit || !isValidConnection(params)) return;
        const id = onConnect(params);
        if (!id) return;
        trackInquiryResearchEvent('edge_add', {
            edge_id: id,
            source_id: params.source,
            target_id: params.target,
            source_handle: params.sourceHandle,
            target_handle: params.targetHandle,
            relation: 'supports',
            view_mode: viewMode,
        });
    }, [canEdit, onConnect, trackInquiryResearchEvent, viewMode]);

    const viewportPosition = useCallback((type: InquiryNodeType = 'note') => {
        const bounds = reactFlowWrapper.current?.getBoundingClientRect();
        if (!bounds || !reactFlowInstance) return null;
        const center = reactFlowInstance.screenToFlowPosition({
            x: bounds.left + bounds.width / 2,
            y: bounds.top + bounds.height * 0.35,
        });
        const topLeft = reactFlowInstance.screenToFlowPosition({ x: bounds.left + 12, y: bounds.top + 12 });
        const bottomRight = reactFlowInstance.screenToFlowPosition({ x: bounds.right - 12, y: bounds.bottom - 12 });
        const origin = { x: Math.round(center.x - 120), y: Math.round(center.y - 36) };
        const existing = useInquiryStore.getState().nodes;
        const height = type === 'image' ? 265 : 100;
        const nodeHeight = (node: (typeof existing)[number]) => node.height ?? (node.data.imageUrl ? 265 : 100);
        const fits = ({ x, y }: XYPosition) => existing.every(node =>
            x + 256 <= node.position.x || x >= node.position.x + (node.width ?? 240) + 16 ||
            y + height + 16 <= node.position.y || y >= node.position.y + nodeHeight(node) + 16
        );
        const shifts = [0, 1, -1, 2, -2, 3, -3];
        const candidates = shifts.flatMap(row => shifts.map(column => ({
            x: origin.x + 256 * column, y: origin.y + (height + 16) * row,
        })));
        const free = candidates.find(point => point.x >= topLeft.x && point.y >= topLeft.y &&
            point.x + 240 <= bottomRight.x && point.y + height <= bottomRight.y && fits(point));
        if (free) return free;

        // When the viewport is full, extend the nearest side and bring the new card into view.
        const position = candidates.find(fits) ?? {
            x: origin.x,
            y: Math.ceil(Math.max(origin.y, ...existing.map(node => node.position.y + nodeHeight(node) + 16))),
        };
        void reactFlowInstance.setCenter?.(position.x + 120, position.y + height / 2, {
            zoom: reactFlowInstance.getZoom?.() ?? 1, duration: 180,
        });
        return position;
    }, [reactFlowInstance]);

    const addNode = useCallback((type: InquiryNodeType, data?: Partial<InquiryNodeData>, resourceId?: string, source = 'toolbar') => {
        if (!canEdit || editableProject.current !== projectId) return null;
        const position = viewportPosition(type);
        if (!position) return null;
        const id = createNode(type, position, { label: argumentCardStyles[type].title, content: '', ...data });
        if (!id) return null;
        selectNode(id);
        trackInquiryResearchEvent('node_add', {
            node_id: id, node_type: type, ...position, action_source: source, view_mode: viewMode,
            ...(resourceId ? { resource_id: resourceId } : {}),
        });
        return id;
    }, [canEdit, createNode, projectId, selectNode, trackInquiryResearchEvent, viewportPosition, viewMode]);

    const addScrapbookCard = useCallback((cardId: string, position = viewportPosition(), source = 'scrapbook_button') => {
        if (!canEdit || !position) return;
        const card = useInquiryStore.getState().scrapbook.find(item => item.id === cardId);
        if (!card) return;
        const id = convertCardToNode(cardId, position, 'evidence');
        if (!id) return;
        const fields = { card_id: cardId, node_id: id, node_type: 'evidence', view_mode: viewMode, action_source: source };
        const location = { x: Math.round(position.x), y: Math.round(position.y) };
        trackInquiryResearchEvent('node_add', { ...fields, ...location });
        trackInquiryResearchEvent('card_to_node', { ...fields, ...location });
        if (card.sourceUrl || card.sourceTitle || card.imageUrl) {
            trackInquiryResearchEvent('evidence_source_bind', {
                ...fields,
                source_ref: cardId,
                source_title: card.sourceTitle || null,
                source_url_host: parseInquirySource(card.sourceUrl)?.host || null,
                has_image: Boolean(card.imageUrl),
            });
        }
        trackBehavior('node', source === 'scrapbook_drop' ? 'canvas_drop' : 'canvas_insert', cardId);
        selectNode(id);
        setViewMode('argumentation');
    }, [canEdit, convertCardToNode, selectNode, trackBehavior, trackInquiryResearchEvent, viewportPosition, viewMode]);

    const onDragOver = useCallback((event: React.DragEvent) => {
        if (!canEdit || !event.dataTransfer.types.includes(CARD_TRANSFER_TYPE)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'copy';
    }, [canEdit]);

    const onDrop = useCallback((event: React.DragEvent) => {
        if (!canEdit || !reactFlowInstance) return;
        const cardId = event.dataTransfer.getData(CARD_TRANSFER_TYPE);
        if (!cardId) return;
        event.preventDefault();
        addScrapbookCard(cardId, reactFlowInstance.screenToFlowPosition({ x: event.clientX, y: event.clientY }), 'scrapbook_drop');
    }, [addScrapbookCard, canEdit, reactFlowInstance]);

    const uploadImage = useCallback(async (file: File, source: 'file_picker' | 'clipboard') => {
        if (!canEdit || uploadInProgress.current || editableProject.current !== projectId) return;
        if (!IMAGE_MIME_TYPES.includes(file.type)) {
            setToast({ message: '请选择 PNG、JPEG、GIF 或 WebP 图片', visible: true });
            return;
        }
        if (!file.size || file.size > MAX_INQUIRY_IMAGE_BYTES) {
            setToast({ message: '请选择非空且不超过 10 MB 的图片', visible: true });
            return;
        }
        if (!reactFlowWrapper.current || !reactFlowInstance) return;
        uploadInProgress.current = true;
        setIsUploadingImage(true);
        try {
            const resource = await storageService.uploadResourceFile({ file, project_id: projectId, source_type: 'inquiry_material' });
            if (editableProject.current !== projectId) return;
            const id = addNode('image', {
                imageUrl: storageService.getResourceViewUrl(resource.id),
                sourceTitle: resource.filename || file.name,
            }, resource.id, source);
            if (id) {
                trackBehavior('resource', source === 'clipboard' ? 'paste_image' : 'upload_image', resource.id);
            } else {
                setToast({ message: '图片已上传，但未能加入画布', visible: true });
            }
        } catch {
            if (editableProject.current === projectId) setToast({ message: '图片上传失败，请重试', visible: true });
        } finally {
            uploadInProgress.current = false;
            setIsUploadingImage(false);
        }
    }, [addNode, canEdit, projectId, reactFlowInstance, trackBehavior]);

    const onPaste = useCallback((event: React.ClipboardEvent) => {
        if (!canEdit || isTextInput(event.target)) return;
        const file = Array.from(event.clipboardData.files).find(item => item.type.startsWith('image/'));
        if (!file) return;
        event.preventDefault();
        void uploadImage(file, 'clipboard');
    }, [canEdit, uploadImage]);

    const confirmDelete = () => {
        if (!canEdit || !pendingDelete) return;
        const before = useInquiryStore.getState();
        const nodeIds = new Set(pendingDelete.nodes);
        const edgeIds = new Set(pendingDelete.edges);
        const removedNodes = before.nodes.filter(node => nodeIds.has(node.id));
        const affectedEdges = before.edges.filter(edge => edgeIds.has(edge.id) || nodeIds.has(edge.source) || nodeIds.has(edge.target));
        for (const node of removedNodes) deleteNode(node.id);
        for (const edge of useInquiryStore.getState().edges) {
            if (edgeIds.has(edge.id)) deleteEdge(edge.id);
        }
        const after = useInquiryStore.getState();
        for (const node of removedNodes) {
            if (!after.nodes.some(item => item.id === node.id)) {
                trackInquiryResearchEvent('node_delete', {
                    node_id: node.id, node_type: node.type, action_source: pendingDelete.source, view_mode: viewMode,
                });
            }
        }
        for (const edge of affectedEdges) {
            if (!after.edges.some(item => item.id === edge.id)) {
                trackInquiryResearchEvent('edge_delete', {
                    ...inquiryEdgeFields(edge),
                    action_source: edgeIds.has(edge.id) ? pendingDelete.source : 'node_delete_cascade',
                    view_mode: viewMode,
                });
            }
        }
        setPendingDelete(null);
        selectNode();
    };

    const handleSave = useCallback(async () => {
        if (!canEdit) return;
        setIsSaving(true);
        try {
            await saveToBackend();
            setToast({ message: '论证白板已保存', visible: true });
            trackBehavior('persistence', 'save_success');
            trackInquiryResearchEvent('snapshot_save', {
                node_count: nodes.length,
                edge_count: edges.length,
                view_mode: viewMode,
            });
        } catch (error) {
            setToast({ message: '保存失败，请检查网络连接', visible: true });
            trackBehavior('persistence', 'save_error');
        } finally {
            setIsSaving(false);
        }
    }, [canEdit, saveToBackend, trackBehavior, trackInquiryResearchEvent, nodes.length, edges.length, viewMode]);

    if (loadError) {
        return (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 bg-slate-50 p-4 text-center">
                <p role="alert" className="text-sm text-rose-700">{loadError}</p>
                <Button type="button" variant="outline" size="sm" className="gap-2" onClick={() => void retryLoad()}>
                    <RefreshCw className="h-4 w-4" /> 重新加载
                </Button>
            </div>
        );
    }

    if (!isHydrated) {
        return (
            <div role="status" className="flex flex-1 items-center justify-center gap-2 bg-slate-50 text-sm text-slate-600">
                <LoaderCircle className="h-4 w-4 animate-spin" /> 正在同步协作空间…
            </div>
        );
    }

    const saveStatusText = saveError
        || (isSavingSnapshot
            ? '正在保存探究空间...'
            : isDirty
                ? '存在未保存的探究修改，系统会自动同步。'
                : lastSavedAt
                    ? `上次保存：${new Date(lastSavedAt).toLocaleTimeString('zh-CN', { hour12: false })}`
                    : '尚未形成云端保存记录');

    return (
        <div className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-white">
            <InquiryToolbar
                scrapbookOpen={viewMode === 'scrapbook'}
                onToggleScrapbook={() => {
                    const mode = viewMode === 'scrapbook' ? 'argumentation' : 'scrapbook';
                    setViewMode(mode);
                    trackBehavior('view', `switch_${mode}`);
                    trackInquiryResearchEvent('view_mode_switch', { from: viewMode, to: mode, view_mode: mode });
                }}
                canEdit={canEdit}
                selectMode={selectMode}
                setSelectMode={setSelectMode}
                selectedCount={selectedCount}
                onDeleteSelection={() => setPendingDelete({ nodes: activeNodeIds, edges: activeEdgeIds, source: 'canvas_selection' })}
                onCreateNode={(type) => addNode(type)}
                onChooseImage={() => fileInput.current?.click()}
                isUploadingImage={isUploadingImage}
                onAIAnalysis={handleAIAnalysis}
                onClustering={handleClustering}
                aiAnalysisEnabled={devilAdvocateEnabled}
                clusteringEnabled={clusteringEnabled}
                analyzingType={analyzingType}
                onSave={handleSave}
                isSaving={isSaving || isSavingSnapshot}
            />
            {canEdit && <input ref={fileInput} type="file" accept={IMAGE_MIME_TYPES.join(',')} hidden aria-label="选择画布图片"
                onChange={event => {
                    const file = event.currentTarget.files?.[0];
                    event.currentTarget.value = '';
                    if (file) void uploadImage(file, 'file_picker');
                }} />}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-0.5 border-b border-slate-100 px-3 py-1 text-[11px] text-slate-600">
                {!canEdit ? <span className="flex items-center gap-1 text-amber-800"><Lock className="h-3 w-3" /> 只读</span> :
                    <span role={saveError ? 'alert' : 'status'} className={saveError ? 'break-all text-rose-700' : undefined}>
                        {isUploadingImage ? '正在上传图片…' : saveStatusText}
                    </span>}
                <span className="whitespace-nowrap">{isConnected ? '协作已连接' : '协作未连接'}</span>
            </div>
            <div className="relative flex min-h-0 flex-1">
                {viewMode === 'scrapbook' && (
                    <button type="button" aria-label="关闭素材池" onClick={() => setViewMode('argumentation')}
                        className="absolute inset-0 z-20 bg-slate-900/20 md:hidden" />
                )}
                <ScrapbookSidebar isVisible={viewMode === 'scrapbook'} onAddToCanvas={addScrapbookCard} />
                <div className="relative min-h-0 min-w-0 flex-1 bg-slate-50" ref={reactFlowWrapper}
                    tabIndex={0} role="region" aria-label="论证白板" onPaste={onPaste}
                    onPointerLeave={() => setIsMarqueeActive(false)}
                    onKeyDown={event => {
                        if (!canEdit || !selectedCount || !['Backspace', 'Delete'].includes(event.key)) return;
                        if (isTextInput(event.target)) return;
                        event.preventDefault();
                        setPendingDelete({ nodes: activeNodeIds, edges: activeEdgeIds, source: 'canvas_selection' });
                    }}>
                    <ReactFlow
                        nodes={flowNodes}
                        edges={flowEdges}
                        onNodesChange={handleNodesChange}
                        onEdgesChange={handleEdgesChange}
                        onConnect={handleConnect}
                        isValidConnection={isValidConnection}
                        onInit={setReactFlowInstance}
                        onDrop={onDrop}
                        onDragOver={onDragOver}
                        onPaneClick={() => reactFlowWrapper.current?.focus({ preventScroll: true })}
                        onSelectionStart={() => setIsMarqueeActive(true)}
                        onSelectionEnd={() => setIsMarqueeActive(false)}
                        panOnDrag={selectMode ? [1, 2] : true}
                        selectionOnDrag={selectMode}
                        selectionMode={SelectionMode.Partial}
                        nodesDraggable={canEdit}
                        nodesConnectable={canEdit}
                        edgesUpdatable={false}
                        deleteKeyCode={null}
                        nodeTypes={nodeTypes}
                        edgeTypes={edgeTypes}
                        defaultEdgeOptions={defaultEdgeOptions}
                        proOptions={{ hideAttribution: true }}
                        fitView
                        fitViewOptions={{ padding: 0.18, maxZoom: 1 }}
                    >
                        <Background color="#cbd5e1" gap={20} />
                        <Controls showInteractive={false} />
                        <MiniMap className="hidden lg:block" />
                    </ReactFlow>
                    {!nodes.length && <span className="pointer-events-none absolute inset-x-0 top-1/3 text-center text-sm text-slate-500">论证白板暂无卡片</span>}
                    {inspectedNodeId && <NodeInspector key={inspectedNodeId} nodeId={inspectedNodeId} onClose={() => selectNode()}
                        onDelete={() => setPendingDelete({ nodes: [inspectedNodeId], edges: [], source: 'node_inspector' })} />}
                </div>
            </div>
            <ConfirmDialog open={canEdit && pendingDelete !== null} title="删除白板内容"
                description="删除卡片时，与其相连的关系也会删除。"
                tone="danger" confirmLabel="删除" onOpenChange={open => { if (!open) setPendingDelete(null); }} onConfirm={confirmDelete} />
            {toast.visible && (
                <Toast message={toast.message} onClose={() => setToast(prev => ({ ...prev, visible: false }))} />
            )}
        </div>
    );
};

export const InquirySpace: React.FC<InquirySpaceProps> = (props) => (
    <InquiryProvider key={props.projectId} projectId={props.projectId} experimentVersion={props.experimentVersion}>
        <ReactFlowProvider>
            <InquirySpaceInner {...props} />
        </ReactFlowProvider>
    </InquiryProvider>
);
