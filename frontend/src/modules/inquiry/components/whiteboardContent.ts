import { Image, MessageSquare, Reply, ShieldAlert, ShieldCheck, StickyNote } from 'lucide-react';
import type { Edge } from 'reactflow';
import type { InquiryEdgeData } from '../types';

export const argumentCardStyles = {
    claim: { title: '核心主张', icon: MessageSquare, color: 'text-blue-700', surface: 'border-blue-300 bg-blue-50' },
    evidence: { title: '证据', icon: ShieldCheck, color: 'text-emerald-700', surface: 'border-emerald-300 bg-emerald-50' },
    'counter-argument': { title: '相反观点', icon: ShieldAlert, color: 'text-rose-700', surface: 'border-rose-300 bg-rose-50' },
    rebuttal: { title: '反驳', icon: Reply, color: 'text-orange-700', surface: 'border-orange-300 bg-orange-50' },
    note: { title: '便签', icon: StickyNote, color: 'text-amber-800', surface: 'border-amber-300 bg-amber-50' },
    image: { title: '图片', icon: Image, color: 'text-sky-700', surface: 'border-sky-300 bg-sky-50' },
};

export function parseInquirySource(source?: string) {
    if (!source) return null;
    try {
        const url = new URL(source, window.location.origin);
        return url.protocol === 'https:' || url.protocol === 'http:' ? url : null;
    } catch {
        return null;
    }
}

export function inquiryEdgeFields(edge: Edge<InquiryEdgeData>) {
    return {
        edge_id: edge.id,
        relation: edge.data?.label || 'supports',
        source_id: edge.source,
        target_id: edge.target,
        source_handle: edge.sourceHandle,
        target_handle: edge.targetHandle,
    };
}
