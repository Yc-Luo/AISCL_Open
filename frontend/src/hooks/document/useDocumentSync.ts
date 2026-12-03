import { useEffect, useMemo, useState } from 'react'
import * as Y from 'yjs'
import { DocumentPersistence } from '../../modules/document/DocumentPersistence'
import { SyncServiceYjsProvider } from '../../services/sync/SyncServiceYjsProvider'
import { syncService } from '../../services/sync/SyncService'
import { useAuthStore } from '../../stores/authStore'
import { toUint8Array } from '../../utils/encoding'

export function useDocumentSync(documentId: string, initialState: string | null) {
    const { user } = useAuthStore()
    // The initial state comes from document detail, not subsequent save responses.
    const ydoc = useMemo(() => new Y.Doc(), [documentId, initialState]) // eslint-disable-line react-hooks/exhaustive-deps
    const [provider, setProvider] = useState<SyncServiceYjsProvider | null>(null)
    const [syncError, setSyncError] = useState<string | null>(null)

    useEffect(() => {
        if (!documentId || initialState === null) return
        try {
            if (initialState) Y.applyUpdate(ydoc, toUint8Array(initialState))
        } catch {
            setSyncError('无法加载已保存的文档状态。请重新打开文档后再编辑。')
            return
        }

        let active = true
        setSyncError(null)
        const roomId = `doc:${documentId}`
        const next = new SyncServiceYjsProvider(roomId, ydoc, 'document')
        const saveLocalSnapshot = () => {
            void DocumentPersistence.saveSnapshot(roomId, ydoc).catch(console.error)
        }
        ydoc.on('update', saveLocalSnapshot)
        const onStatus = ({ status }: { status: string }) => {
            if (!active) return
            if (status === 'error') setSyncError('无法连接实时协作。请检查网络后重试。')
            if (status === 'connected') setSyncError(null)
        }
        next.on('status', onStatus)
        setProvider(next)
        void syncService.init().then(() => {
            if (active) return next.connect()
        }).catch(() => onStatus({ status: 'error' }))

        return () => {
            active = false
            ydoc.off('update', saveLocalSnapshot)
            next.off('status', onStatus)
            next.destroy()
        }
    }, [documentId, initialState, ydoc])

    const activeProvider = provider?.doc === ydoc ? provider : null
    useEffect(() => {
        if (activeProvider && user) {
            activeProvider.awareness.setLocalStateField('user', {
                name: user.username || user.email || 'Anonymous',
                color: getColorForUser(user.id),
            })
        }
    }, [activeProvider, user])

    return { provider: activeProvider, ydoc, isSynced: !!activeProvider, syncError }
}

function getColorForUser(userId: string): string {
    const colors = [
        '#958DF1', '#F98181', '#6FDD96', '#FBBC88', '#70CFF8',
        '#94FADB', '#B9F18D', '#C3AED6',
    ]
    let hash = 0
    for (let i = 0; i < userId.length; i++) {
        hash = ((hash << 5) - hash) + userId.charCodeAt(i)
    }
    return colors[Math.abs(hash) % colors.length]
}
