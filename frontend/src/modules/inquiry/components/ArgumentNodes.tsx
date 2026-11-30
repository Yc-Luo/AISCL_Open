import { memo } from 'react';
import { Handle, Position, type NodeProps } from 'reactflow';
import { Link as LinkIcon } from 'lucide-react';
import { cn } from '../../../lib/utils';
import { useInquiryActions } from './InquiryContext';
import ResourceImage from '../../../components/ui/ResourceImage';
import type { InquiryNodeData, InquiryNodeType } from '../types';
import { argumentCardStyles, parseInquirySource } from './whiteboardContent';

const handles = [
    { prefix: 't', position: Position.Top, axis: 'left', target: '30%', source: '70%' },
    { prefix: 'b', position: Position.Bottom, axis: 'left', target: '70%', source: '30%' },
    { prefix: 'l', position: Position.Left, axis: 'top', target: '30%', source: '70%' },
    { prefix: 'r', position: Position.Right, axis: 'top', target: '70%', source: '30%' },
] as const;

export const ArgumentNode = memo(({ id, type, data, selected, isConnectable }: NodeProps<InquiryNodeData>) => {
    const { canEdit, trackInquiryResearchEvent } = useInquiryActions();
    const { title, icon: Icon, color, surface } = argumentCardStyles[type as InquiryNodeType] ?? argumentCardStyles.note;
    const source = parseInquirySource(data.sourceUrl);
    const text = data.content ?? (data.label === title || data.imageUrl ? '' : data.label);

    return (
        <article className={cn(
            'relative w-60 rounded-lg border bg-white shadow-sm',
            surface.split(' ')[0],
            selected && 'ring-2 ring-offset-2 ring-indigo-500',
        )}>
            {handles.flatMap(({ prefix, position, axis, target, source }) => ([
                <Handle key={`${prefix}-t`} type="target" position={position} id={`${prefix}-t`}
                    style={{ [axis]: target }} isConnectable={canEdit && isConnectable}
                    className={cn('!h-2.5 !w-2.5 !border-2 !border-white !bg-slate-500', !canEdit && 'opacity-0')} />,
                <Handle key={`${prefix}-s`} type="source" position={position} id={`${prefix}-s`}
                    style={{ [axis]: source }} isConnectable={canEdit && isConnectable}
                    className={cn('!h-2.5 !w-2.5 !border-2 !border-white !bg-indigo-500', !canEdit && 'opacity-0')} />,
            ]))}
            <div className={cn('flex items-center gap-2 rounded-t-[7px] border-b px-3 py-2 text-xs font-semibold', color, surface)}>
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />{title}
            </div>
            <div className="space-y-2 px-3 py-2">
                {data.imageUrl && (
                    <ResourceImage src={data.imageUrl} alt={data.sourceTitle || '素材图片'} loading="lazy" draggable={false}
                        className="aspect-[4/3] w-full rounded border border-slate-100 bg-slate-50 object-contain text-xs text-slate-500" />
                )}
                {text ? (
                    <p className="line-clamp-8 whitespace-pre-wrap break-words text-sm leading-5 text-slate-800">{text}</p>
                ) : !data.imageUrl && <p className="text-xs text-slate-500">暂无内容</p>}
                {source && (
                    <a href={source.href} target="_blank" rel="noopener noreferrer"
                        className="nodrag nopan flex items-center gap-1.5 border-t border-slate-100 pt-1.5 text-xs text-blue-700 hover:underline"
                        onClick={event => {
                            event.stopPropagation();
                            trackInquiryResearchEvent('evidence_source_open', {
                                node_id: id, node_type: type, source_title: data.sourceTitle || null,
                                source_url_host: source.host, has_image: Boolean(data.imageUrl),
                            });
                        }}>
                        <LinkIcon className="h-3 w-3 shrink-0" />
                        <span className="truncate">{data.sourceTitle || '查看素材来源'}</span>
                    </a>
                )}
            </div>
        </article>
    );
});
