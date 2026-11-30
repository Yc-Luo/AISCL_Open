import { useEffect, useId, useState } from 'react';
import { BookOpen, Check, Trash2, X } from 'lucide-react';
import { Button } from '../../../components/ui/button';
import { wikiService, type WikiItemType } from '../../../services/api/wiki';
import { useInquiryStore } from '../store/useInquiryStore';
import { useInquiryActions } from './InquiryContext';
import { argumentCardStyles } from './whiteboardContent';

interface NodeInspectorProps {
    nodeId: string;
    onClose: () => void;
    onDelete: () => void;
}

const argumentTypes = ['claim', 'evidence', 'counter-argument', 'rebuttal'] as const;

function mapNodeTypeToWikiType(nodeType?: string): WikiItemType {
    if (nodeType === 'evidence') return 'evidence';
    if (nodeType === 'counter-argument' || nodeType === 'rebuttal') return 'controversy';
    if (nodeType === 'claim') return 'claim';
    return 'note';
}

export function NodeInspector({ nodeId, onClose, onDelete }: NodeInspectorProps) {
    const textareaId = useId();
    const node = useInquiryStore(state => state.nodes.find(item => item.id === nodeId));
    const { canEdit, updateNode, trackInquiryResearchEvent, projectId } = useInquiryActions();
    const [draft, setDraft] = useState<{ base: string; content: string } | null>(null);
    const [isAddingToWiki, setIsAddingToWiki] = useState(false);
    const [wikiMessage, setWikiMessage] = useState('');

    const current = node?.data.content || '';
    useEffect(() => {
        setDraft(previous => previous?.content === current ? null : previous);
    }, [current]);
    if (!node) return null;
    const dirty = draft != null && draft.content !== current;
    const conflict = dirty && draft.base !== current;
    const isArgument = argumentTypes.some(type => type === node.type);
    const title = Object.entries(argumentCardStyles).find(([type]) => type === node.type)?.[1].title ?? '节点';
    const fieldLabel = node.type === 'image' ? '图片说明' : '文本';

    const saveContent = () => {
        if (!canEdit || !draft || !dirty || conflict) return;
        const latest = useInquiryStore.getState().nodes.find(item => item.id === nodeId);
        if (!latest || (latest.data.content || '') !== draft.base) return;
        updateNode(nodeId, { data: { content: draft.content } });
        if (useInquiryStore.getState().nodes.find(item => item.id === nodeId)?.data.content !== draft.content) return;
        trackInquiryResearchEvent('node_content_commit', {
            node_id: nodeId,
            node_type: latest.type,
            content_length: draft.content.length,
            previous_content_length: draft.base.length,
        });
        setDraft(null);
    };

    const handleAddNodeToWiki = async () => {
        if (!canEdit || dirty || !current.trim()) return;
        setIsAddingToWiki(true);
        setWikiMessage('');
        try {
            await wikiService.createItem({
                project_id: projectId,
                item_type: mapNodeTypeToWikiType(node.type),
                title: `探究节点：${current.slice(0, 24)}`,
                content: current,
                summary: current.slice(0, 300),
                source_type: 'inquiry',
                source_id: nodeId,
                confidence_level: 'working',
            });
            trackInquiryResearchEvent('wiki_item_quoted', {
                node_id: nodeId,
                node_type: node.type,
                content_length: current.length,
                source_type: 'inquiry_node',
            }, { eventDomain: 'wiki' });
            setWikiMessage('已加入 Wiki');
        } catch {
            setWikiMessage('未能加入 Wiki');
        } finally {
            setIsAddingToWiki(false);
        }
    };

    return (
        <aside aria-label={`${title}详情`} className="absolute inset-x-2 bottom-2 z-10 max-h-[70%] overflow-y-auto rounded-lg border border-slate-200 bg-white shadow-lg md:inset-x-auto md:bottom-auto md:right-3 md:top-3 md:w-64 md:max-h-[calc(100%-1.5rem)]">
            <div className="flex items-center justify-between gap-2 border-b bg-slate-50 px-3 py-1.5">
                <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
                <Button type="button" variant="ghost" size="icon" className="h-7 w-7"
                    aria-label="关闭节点详情" title="关闭节点详情" onClick={onClose}>
                    <X className="h-4 w-4" />
                </Button>
            </div>
            <div className="space-y-2.5 p-3">
                {canEdit && isArgument && (
                    <label className="flex items-center justify-between gap-2 text-xs text-slate-600">
                        节点类型
                        <select className="h-8 rounded-md border border-slate-200 bg-white px-2 text-xs text-slate-800"
                            value={node.type} onChange={event => {
                                const next = argumentTypes.find(type => type === event.target.value);
                                const latest = useInquiryStore.getState().nodes.find(item => item.id === nodeId);
                                if (!next || !latest || next === latest.type) return;
                                updateNode(nodeId, { type: next });
                                if (useInquiryStore.getState().nodes.find(item => item.id === nodeId)?.type === next) {
                                    trackInquiryResearchEvent('node_type_update', {
                                        node_id: nodeId, from_type: latest.type, to_type: next,
                                    });
                                }
                            }}>
                            {argumentTypes.map(type => <option key={type} value={type}>{argumentCardStyles[type].title}</option>)}
                        </select>
                    </label>
                )}
                {canEdit ? (
                    <>
                        <label htmlFor={textareaId} className="text-xs font-medium text-slate-600">{fieldLabel}</label>
                        <textarea id={textareaId}
                            className="block h-24 w-full resize-y rounded-md border border-slate-200 bg-white p-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
                            value={dirty ? draft.content : current}
                            onChange={event => {
                                const content = event.target.value;
                                setDraft(content === current ? null : { base: dirty ? draft.base : current, content });
                            }}
                        />
                        {conflict && <p role="alert" className="text-xs leading-5 text-amber-800">组员已更新此节点。放弃草稿后可查看最新内容。</p>}
                        <div className="flex justify-end gap-2">
                            {dirty && <Button type="button" size="sm" variant="ghost" className="h-8 px-2 text-xs"
                                onClick={() => setDraft(null)}>放弃草稿</Button>}
                            <Button type="button" size="sm" className="h-8 gap-1 px-2 text-xs"
                                onClick={saveContent} disabled={!dirty || conflict}>
                                <Check className="h-4 w-4" /> 保存内容
                            </Button>
                        </div>
                        <div className="flex items-center justify-between gap-2 border-t pt-2">
                            <Button type="button" variant="ghost" size="sm" className="h-8 gap-1 px-2 text-xs text-emerald-700"
                                onClick={handleAddNodeToWiki} disabled={isAddingToWiki || dirty || !current.trim()}>
                                <BookOpen className="h-4 w-4" /> 加入 Wiki
                            </Button>
                            <Button type="button" variant="ghost" size="icon" className="h-8 w-8 text-rose-700"
                                onClick={onDelete} title="删除节点" aria-label="删除节点">
                                <Trash2 className="h-4 w-4" />
                            </Button>
                        </div>
                        {wikiMessage && <p role="status" className="text-xs text-slate-600">{wikiMessage}</p>}
                    </>
                ) : (
                    <p className="whitespace-pre-wrap break-words text-sm text-slate-700">{current || '暂无内容'}</p>
                )}
            </div>
        </aside>
    );
}
