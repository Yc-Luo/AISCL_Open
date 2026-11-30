import type { BoardChange, InquiryBoard } from '../types';

export const emptyBoard = (): InquiryBoard => ({ nodes: [], edges: [], scrapbook: [] });

// Rebase only pending commands on a committed server revision; never replay the previous whole board.
export function applyBoardChanges(board: InquiryBoard, changes: BoardChange[], actor: { id: string; username: string }): InquiryBoard {
    let { nodes, edges, scrapbook } = board;
    for (const change of changes) {
        const { action, id } = change;
        switch (action) {
            case 'node_create':
                if (!nodes.some(node => node.id === id)) {
                    nodes = [...nodes, { id, type: change.type, position: change.position, data: { ...change.data, authorId: actor.id } }];
                }
                break;
            case 'node_update':
                nodes = nodes.map(node => node.id !== id ? node : {
                    ...node, type: change.type ?? node.type, position: change.position ?? node.position,
                    data: change.data ? { ...node.data, ...change.data } : node.data,
                });
                break;
            case 'node_delete':
                nodes = nodes.filter(node => node.id !== id);
                edges = edges.filter(edge => edge.source !== id && edge.target !== id);
                break;
            case 'edge_create':
                if (nodes.some(node => node.id === change.source) && nodes.some(node => node.id === change.target)
                    && !edges.some(edge => edge.id === id || (
                        edge.source === change.source && edge.target === change.target
                        && (edge.sourceHandle ?? null) === (change.sourceHandle ?? null)
                        && (edge.targetHandle ?? null) === (change.targetHandle ?? null)
                    ))) {
                    edges = [...edges, { id, type: 'argument', source: change.source, target: change.target,
                        sourceHandle: change.sourceHandle, targetHandle: change.targetHandle, data: { label: change.relation } }];
                }
                break;
            case 'edge_update':
                edges = edges.map(edge => edge.id !== id ? edge : { ...edge, data: { label: change.relation } });
                break;
            case 'edge_delete':
                edges = edges.filter(edge => edge.id !== id);
                break;
            case 'card_create':
                if (!scrapbook.some(card => card.id === id)) {
                    scrapbook = [...scrapbook, { id, type: change.type, content: '', ...change.data,
                        authorId: actor.id, authorName: actor.username, createdAt: Date.now() }];
                }
                break;
            case 'card_delete':
                scrapbook = scrapbook.filter(card => card.id !== id);
                break;
        }
    }
    return { nodes, edges, scrapbook };
}
