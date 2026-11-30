import { memo, useCallback } from 'react';
import { type EdgeProps, getBezierPath, EdgeLabelRenderer, BaseEdge } from 'reactflow';
import { cn } from '../../../lib/utils';
import { useInquiryActions } from './InquiryContext';
import { useInquiryStore } from '../store/useInquiryStore';
import type { InquiryEdgeData } from '../types';
import { X } from 'lucide-react';
import { inquiryEdgeFields } from './whiteboardContent';

const relationLabels = { supports: '支持', refutes: '反驳', contains: '包含' };

export const ArgumentEdge = memo(({
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    style = {},
    markerEnd,
    data,
    selected
}: EdgeProps<InquiryEdgeData>) => {
    const [edgePath, labelX, labelY] = getBezierPath({
        sourceX,
        sourceY,
        sourcePosition,
        targetPosition,
        targetX,
        targetY,
    });

    const { canEdit, updateEdge, deleteEdge, trackInquiryResearchEvent } = useInquiryActions();
    const relation = data?.label || 'supports';
    const label = relationLabels[relation] ?? relationLabels.supports;

    const toggleType = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        const edge = useInquiryStore.getState().edges.find(item => item.id === id);
        if (!canEdit || !edge) return;
        const fromRelation = edge.data?.label || 'supports';
        const next = fromRelation === 'refutes' ? 'supports' : 'refutes';
        updateEdge(id, { data: { ...edge.data, label: next } });
        if (useInquiryStore.getState().edges.find(item => item.id === id)?.data?.label === next) {
            trackInquiryResearchEvent('edge_relation_toggle', {
                ...inquiryEdgeFields(edge), from_relation: fromRelation, to_relation: next,
            });
        }
    }, [canEdit, id, updateEdge, trackInquiryResearchEvent]);

    const handleDelete = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        const edge = useInquiryStore.getState().edges.find(item => item.id === id);
        if (!canEdit || !edge) return;
        deleteEdge(id);
        if (!useInquiryStore.getState().edges.some(item => item.id === id)) {
            trackInquiryResearchEvent('edge_delete', { ...inquiryEdgeFields(edge), action_source: 'edge_label' });
        }
    }, [canEdit, id, deleteEdge, trackInquiryResearchEvent]);

    const isRefutation = relation === 'refutes';
    const edgeStyle = {
        ...style,
        strokeWidth: selected ? 3.5 : 2.5,
        stroke: isRefutation ? '#be123c' : relation === 'contains' ? '#475569' : '#047857',
        strokeDasharray: isRefutation ? '5,5' : 'none',
        transition: 'all 0.3s ease',
        opacity: selected ? 1 : 0.8,
    };

    return (
        <>
            <BaseEdge id={id} path={edgePath} interactionWidth={24} markerEnd={markerEnd} style={edgeStyle} />
            <EdgeLabelRenderer>
                <div
                    style={{
                        position: 'absolute',
                        transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
                        pointerEvents: canEdit ? 'all' : 'none',
                    }}
                    className="nodrag nopan group"
                >
                    {canEdit ? (
                        <button type="button" className={cn('rounded border bg-white px-2 py-0.5 text-xs font-medium shadow-sm hover:bg-slate-50',
                            isRefutation ? 'border-rose-200 text-rose-700' : 'border-slate-200 text-slate-700')}
                            onClick={toggleType} title="切换支持／反驳" aria-label={`当前关系：${label}，切换关系`}>
                            {label}
                        </button>
                    ) : <span className="rounded border border-slate-200 bg-white px-2 py-0.5 text-xs">{label}</span>}
                    {canEdit && (
                        <button type="button" onClick={handleDelete}
                            className={cn('absolute left-full top-0 ml-1 flex h-6 w-6 items-center justify-center rounded border border-slate-200 bg-white text-slate-600 shadow-sm hover:bg-rose-50 hover:text-rose-700',
                                !selected && 'pointer-events-none opacity-0 group-hover:pointer-events-auto group-hover:opacity-100 focus:pointer-events-auto focus:opacity-100')}
                            title="删除连线" aria-label="删除连线">
                            <X className="h-3.5 w-3.5" />
                        </button>
                    )}
                </div>
            </EdgeLabelRenderer>
        </>
    );
});
