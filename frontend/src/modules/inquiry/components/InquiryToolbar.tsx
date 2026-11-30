import { useState } from 'react';
import { ChevronDown, Hand, ImagePlus, LoaderCircle, PanelLeft, Plus, Save, Scan, Sparkles, Trash2 } from 'lucide-react';
import { Button } from '../../../components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu';
import type { InquiryNodeType } from '../types';
import { argumentCardStyles } from './whiteboardContent';

interface InquiryToolbarProps {
    scrapbookOpen: boolean;
    onToggleScrapbook: () => void;
    canEdit: boolean;
    selectMode: boolean;
    setSelectMode: (select: boolean) => void;
    selectedCount: number;
    onDeleteSelection: () => void;
    onCreateNode: (type: InquiryNodeType) => void;
    onChooseImage: () => void;
    isUploadingImage: boolean;
    onAIAnalysis: () => void;
    onClustering: () => void;
    aiAnalysisEnabled: boolean;
    clusteringEnabled: boolean;
    analyzingType: 'devil_advocate' | 'clustering' | null;
    onSave: () => void;
    isSaving: boolean;
}

const addableTextCards = ['claim', 'evidence', 'counter-argument', 'rebuttal', 'note'] as const;
const toolClass = 'h-8 w-8 shrink-0';
const itemClass = 'h-8 w-full justify-start gap-2 px-2 text-xs';

export function InquiryToolbar({
    scrapbookOpen, onToggleScrapbook, canEdit, selectMode, setSelectMode,
    selectedCount, onDeleteSelection, onCreateNode, onChooseImage, isUploadingImage,
    onAIAnalysis, onClustering, aiAnalysisEnabled, clusteringEnabled, analyzingType, onSave, isSaving,
}: InquiryToolbarProps) {
    const [openMenu, setOpenMenu] = useState<'add' | 'analysis' | null>(null);
    const closeMenu = (event: React.KeyboardEvent<HTMLDivElement>) => {
        if (event.key === 'Escape') {
            event.currentTarget.querySelector('button')?.focus();
            setOpenMenu(null);
        }
    };

    return (
        <div role="toolbar" aria-label="论证白板工具" className="relative z-40 flex shrink-0 flex-wrap items-center gap-1.5 border-b border-slate-200 bg-white px-2 py-1.5">
            <Button type="button" variant={scrapbookOpen ? 'secondary' : 'ghost'} size="icon" className={toolClass}
                aria-label="素材池" title="素材池" aria-pressed={scrapbookOpen} onClick={onToggleScrapbook}>
                <PanelLeft className="h-4 w-4" />
            </Button>
            {canEdit && (
                <div onKeyDown={closeMenu}>
                    <DropdownMenu open={openMenu === 'add'} onOpenChange={open => setOpenMenu(open ? 'add' : null)}>
                        <DropdownMenuTrigger asChild>
                            <Button type="button" size="sm" className="h-8 gap-1 px-2 text-xs" aria-expanded={openMenu === 'add'}>
                                <Plus className="h-4 w-4" /> 新建 <ChevronDown className="h-3 w-3" />
                            </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="start" className="w-36">
                            {addableTextCards.map(type => {
                                const { title, icon: Icon, color } = argumentCardStyles[type];
                                return (
                                    <Button key={type} type="button" variant="ghost" className={itemClass}
                                        onClick={() => { setOpenMenu(null); onCreateNode(type); }}>
                                        <Icon className={`h-4 w-4 ${color}`} />{title}
                                    </Button>
                                );
                            })}
                            <Button type="button" variant="ghost" className={itemClass} disabled={isUploadingImage}
                                onClick={() => { setOpenMenu(null); onChooseImage(); }}>
                                <ImagePlus className="h-4 w-4 text-sky-600" /> 图片
                            </Button>
                        </DropdownMenuContent>
                    </DropdownMenu>
                </div>
            )}
            <div role="group" aria-label="画布模式" className="flex rounded-md border border-slate-200 p-0.5">
                <Button type="button" variant={selectMode ? 'ghost' : 'secondary'} size="icon" className="h-7 w-7"
                    aria-label="平移画布" title="平移画布" aria-pressed={!selectMode} onClick={() => setSelectMode(false)}>
                    <Hand className="h-4 w-4" />
                </Button>
                <Button type="button" variant={selectMode ? 'secondary' : 'ghost'} size="icon" className="h-7 w-7"
                    aria-label="框选" title="框选" aria-pressed={selectMode} onClick={() => setSelectMode(true)}>
                    <Scan className="h-4 w-4" />
                </Button>
            </div>
            {canEdit && (
                <Button type="button" variant="ghost" size="icon" className={`${toolClass} text-rose-700`}
                    aria-label="删除所选" title="删除所选" disabled={selectedCount === 0} onClick={onDeleteSelection}>
                    <Trash2 className="h-4 w-4" />
                </Button>
            )}
            {selectedCount > 0 && (
                <span className="text-xs tabular-nums text-slate-600">已选 {selectedCount}</span>
            )}
            <div className="ml-auto flex items-center gap-1">
                {canEdit && (aiAnalysisEnabled || clusteringEnabled) && (
                    <div onKeyDown={closeMenu}>
                        <DropdownMenu open={openMenu === 'analysis'} onOpenChange={open => setOpenMenu(open ? 'analysis' : null)}>
                            <DropdownMenuTrigger asChild>
                                <Button type="button" variant="ghost" size="icon" className={toolClass}
                                    aria-label="AI 分析" title="AI 分析" aria-expanded={openMenu === 'analysis'} disabled={Boolean(analyzingType)}>
                                    {analyzingType ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                                </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end" className="w-36">
                                {aiAnalysisEnabled && <Button type="button" variant="ghost" className={itemClass}
                                    onClick={() => { setOpenMenu(null); onAIAnalysis(); }}>观点挑战</Button>}
                                {clusteringEnabled && <Button type="button" variant="ghost" className={itemClass}
                                    onClick={() => { setOpenMenu(null); onClustering(); }}>聚类分析</Button>}
                            </DropdownMenuContent>
                        </DropdownMenu>
                    </div>
                )}
                {canEdit && <Button type="button" variant="ghost" size="icon" className={toolClass}
                    aria-label="保存白板" title="保存白板" disabled={isSaving} onClick={onSave}>
                    {isSaving ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                </Button>}
            </div>
        </div>
    );
}
