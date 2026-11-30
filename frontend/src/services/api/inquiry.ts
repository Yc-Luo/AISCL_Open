import type { BoardMutation, InquiryBoard } from '../../modules/inquiry/types';
import api from './client';

export interface BoardResponse {
    board: InquiryBoard | null;
    version: number;
    can_edit: boolean;
    updated_at: string | null;
}

export interface SnapshotResponse {
    project_id: string;
    snapshot_id?: string;
    data: string;
    version?: number;
    updated_at?: string;
}

export const inquiryService = {
    async getSnapshot(projectId: string): Promise<SnapshotResponse> {
        const { data } = await api.get<SnapshotResponse>(`/inquiry/projects/${projectId}/snapshot`);
        return data;
    },

    async getBoard(projectId: string, knownVersion?: number, signal?: AbortSignal): Promise<BoardResponse> {
        const { data } = await api.get<BoardResponse>(`/inquiry/projects/${projectId}/board`, {
            params: { known_version: knownVersion }, signal, timeout: 10000,
        });
        return data;
    },

    async changeBoard(projectId: string, mutation: BoardMutation): Promise<BoardResponse> {
        const { data } = await api.post<BoardResponse>(`/inquiry/projects/${projectId}/board`, mutation, {
            timeout: 10000,
        });
        return data;
    },
};
