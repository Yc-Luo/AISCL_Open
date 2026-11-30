import { useCallback } from 'react';
import { v4 as uuid } from 'uuid';
import { useAuthStore } from '../../../stores/authStore';
import { inquiryService } from '../../../services/api/inquiry';

export function useScrapbookActions(projectId: string) {
    const userId = useAuthStore(state => state.user?.id);
    const addMaterial = useCallback(async (content: string, sourceTitle?: string, sourceUrl?: string, imageUrl?: string) => {
        if (!projectId || !userId || useAuthStore.getState().user?.id !== userId) throw new Error('No active group');
        await inquiryService.changeBoard(projectId, {
            mutation_id: uuid(),
            changes: [{ action: 'card_create', id: `card-${uuid()}`, type: imageUrl ? 'image' : 'text',
                data: { content, sourceTitle, sourceUrl, imageUrl } }],
        });
    }, [projectId, userId]);
    return { addMaterial };
}
