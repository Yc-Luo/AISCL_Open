import React, { useState } from 'react';
import { useInquiryStore } from '../store/useInquiryStore';
import { Card, CardContent } from '../../../components/ui/card';
import { ScrollArea } from '../../../components/ui/scroll-area';
import { Button } from '../../../components/ui/button';
import { ArrowRightToLine, Plus, Trash2, X, Check } from 'lucide-react';
import { useInquiryActions } from './InquiryContext';
import ResourceImage from '../../../components/ui/ResourceImage';

interface ScrapbookSidebarProps {
    isVisible: boolean;
    onAddToCanvas: (cardId: string) => void;
}

export const ScrapbookSidebar: React.FC<ScrapbookSidebarProps> = ({ isVisible, onAddToCanvas }) => {
    const scrapbook = useInquiryStore(state => state.scrapbook);
    const { addCard, deleteCard, canEdit } = useInquiryActions();
    const [isAdding, setIsAdding] = useState(false);
    const [newContent, setNewContent] = useState('');

    if (!isVisible) return null;

    const handleAdd = () => {
        if (canEdit && newContent.trim()) {
            addCard(newContent.trim(), 'text');
            setNewContent('');
            setIsAdding(false);
        }
    };

    return (
        <aside aria-label="素材池" className="absolute inset-y-0 left-0 z-30 flex h-full w-[min(16rem,85vw)] shrink-0 flex-col border-r bg-slate-50 shadow-lg md:relative md:z-auto md:w-56 md:shadow-none xl:w-64">
            <div className="flex min-h-11 items-center justify-between gap-3 border-b bg-white px-3">
                <h3 className="text-sm font-semibold text-slate-800">素材池</h3>
                {canEdit && <Button
                    size="icon"
                    variant="ghost"
                    onClick={() => setIsAdding(!isAdding)}
                    className="h-7 w-7"
                    aria-label={isAdding ? '取消新增素材' : '新增素材'}
                    title={isAdding ? '取消新增素材' : '新增素材'}
                >
                    {isAdding ? <X className="w-4 h-4" /> : <Plus className="w-4 h-4" />}
                </Button>}
            </div>

            <ScrollArea className="min-h-0 flex-1 p-3">
                <div className="space-y-3">
                    {/* 添加素材输入框 */}
                    {canEdit && isAdding && (
                        <Card className="rounded-lg border-indigo-200">
                            <CardContent className="p-3 space-y-3">
                                <textarea
                                    autoFocus
                                    aria-label="素材内容"
                                    placeholder="输入资料摘录、问题线索或待验证素材..."
                                    className="w-full h-24 p-2 text-sm bg-slate-50 border-none focus:ring-0 resize-none outline-none"
                                    value={newContent}
                                    onChange={(e) => setNewContent(e.target.value)}
                                />
                                <div className="flex justify-end gap-2">
                                    <Button size="sm" variant="ghost" onClick={() => setIsAdding(false)}>取消</Button>
                                    <Button size="sm" className="bg-indigo-600 hover:bg-indigo-700 text-white" onClick={handleAdd}
                                        disabled={!newContent.trim()}>
                                        <Check className="w-4 h-4 mr-1" />
                                        添加
                                    </Button>
                                </div>
                            </CardContent>
                        </Card>
                    )}

                    {scrapbook.length === 0 && !(canEdit && isAdding) ? (
                        <div className="py-6 text-center text-xs text-slate-500">
                            暂无素材
                        </div>
                    ) : (
                        scrapbook.map((card) => (
                            <Card
                                key={card.id}
                                className={`rounded-lg border-slate-200 bg-white ${canEdit ? 'cursor-grab' : ''}`}
                                draggable={canEdit}
                                onDragStart={(e: React.DragEvent) => {
                                    if (!canEdit) return;
                                    e.dataTransfer.setData('application/reactflow', card.id);
                                    e.dataTransfer.effectAllowed = 'copy';
                                }}
                            >
                                <CardContent className="p-3 text-sm">
                                    <div className="flex justify-between items-start mb-2">
                                        <span className={`text-[10px] px-1.5 py-0.5 rounded font-bold uppercase tracking-wider ${card.type === 'ai_response' ? 'bg-purple-100 text-purple-700' : 'bg-blue-100 text-blue-700'
                                            }`}>
                                            {card.type === 'ai_response' ? 'AI 建议' : (card.type === 'image' ? '图片素材' : '文本素材')}
                                        </span>
                                        {canEdit && <div className="flex shrink-0 gap-1">
                                            <Button size="icon" variant="ghost" className="h-6 w-6" title="添为证据" aria-label="添为证据"
                                                onClick={() => onAddToCanvas(card.id)}>
                                                <ArrowRightToLine className="h-3.5 w-3.5" />
                                            </Button>
                                            <Button size="icon" variant="ghost" className="h-6 w-6 hover:bg-red-50" title="删除素材" aria-label="删除素材"
                                                onClick={() => deleteCard(card.id)}>
                                                <Trash2 className="w-3 h-3 text-red-500" />
                                            </Button>
                                        </div>}
                                    </div>
                                    {card.imageUrl && (
                                        <div className="mb-2 rounded-lg overflow-hidden border border-slate-100 bg-slate-50">
                                            <ResourceImage src={card.imageUrl} alt="预览" className="w-full h-auto object-contain max-h-32" loading="lazy" draggable={false} />
                                        </div>
                                    )}
                                    <p className="line-clamp-6 break-words text-slate-700 leading-relaxed">{card.content}</p>

                                    {card.sourceTitle && (
                                        <div className="mt-2 text-[10px] text-indigo-500 font-medium truncate italic" title={card.sourceTitle}>
                                            {card.sourceTitle}
                                        </div>
                                    )}

                                    <div className="mt-2 pt-2 border-t border-slate-50 text-[10px] text-slate-400 flex justify-between items-center">
                                        <span className="font-medium text-slate-500">{card.authorName}</span>
                                        <span>{new Date(card.createdAt).toLocaleDateString()}</span>
                                    </div>
                                </CardContent>
                            </Card>
                        ))
                    )}
                </div>
            </ScrollArea>
        </aside>
    );
};
