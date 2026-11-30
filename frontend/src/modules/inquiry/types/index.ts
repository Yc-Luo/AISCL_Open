import type { Edge, Node, XYPosition } from 'reactflow';

export type InquiryCardType = 'text' | 'image' | 'link' | 'ai_response';

export interface InquiryCard {
    id: string;
    type: InquiryCardType;
    content: string;
    authorId: string;
    authorName: string;
    createdAt: number;
    sourceUrl?: string;
    sourceTitle?: string;
    imageUrl?: string;
    tags?: string[];
    position?: { x: number; y: number };
}

export type InquiryNodeType = 'claim' | 'evidence' | 'counter-argument' | 'rebuttal' | 'note' | 'image';

export interface InquiryNodeData {
    label: string;
    sourceRef?: string; // Reference to InquiryCard id
    sourceUrl?: string;
    sourceTitle?: string;
    imageUrl?: string;
    content?: string;
    authorId?: string;
}

export type InquiryEdgeType = 'supports' | 'refutes' | 'contains';

export interface InquiryEdgeData {
    label: InquiryEdgeType;
}

export interface InquiryBoard {
    nodes: Node<InquiryNodeData>[];
    edges: Edge<InquiryEdgeData>[];
    scrapbook: InquiryCard[];
}

type MaterialData = Partial<Pick<InquiryNodeData, 'content' | 'sourceUrl' | 'sourceTitle' | 'imageUrl'>>;
type EditableNodeData = Omit<InquiryNodeData, 'authorId'>;

export type BoardChange =
    | { action: 'node_create'; id: string; type: InquiryNodeType; position: XYPosition; data: EditableNodeData }
    | { action: 'node_update'; id: string; type?: InquiryNodeType; position?: XYPosition; data?: Partial<EditableNodeData> }
    | { action: 'edge_create'; id: string; source: string; target: string; sourceHandle?: string | null; targetHandle?: string | null; relation: InquiryEdgeType }
    | { action: 'edge_update'; id: string; relation: InquiryEdgeType }
    | { action: 'card_create'; id: string; type: InquiryCardType; data: MaterialData }
    | { action: 'node_delete' | 'edge_delete' | 'card_delete'; id: string };

export interface BoardMutation {
    mutation_id: string;
    changes: BoardChange[];
}
