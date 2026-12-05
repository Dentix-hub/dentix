// Offline-first layer for the Dentix Capacitor app (Capacitor only).
//
// Barrel export. NOTE on import cycles: apiClient.js must NOT import
// this barrel — it imports queueable.js / offlineDb.js / offlineStatus.js
// directly, because this barrel pulls in React wiring (useOfflineSync)
// and the badge. The sync engine receives the axios instance by
// injection (initOfflineSync({ api })) for the same reason.

export { createOfflineStore, getOfflineStore, resetOfflineStoreForTests, MemoryOfflineBackend, OFFLINE_DB_NAME } from './offlineDb';
export {
    classifyWrite,
    serialiseRequestBody,
    serialiseParams,
    nonQueueableReason,
    describeWrite,
    buildOutboxItem,
    createQueuedResponse,
    isQueuedResponse,
    isAuthExempt,
    dispatchOfflineQueued,
    dispatchOfflineQueueChanged,
    createOrphanedWriteError,
    collapseEnqueue,
    resolveDependentsAfterConfirm,
    discardOutboxItem,
    extractServerId,
    rewriteTempReferences,
    collectTempQueueIds,
    tempIdFor,
    isTempId,
    tempQueueIdFromUrl,
    tempQueueIdForExactEntity,
    patientIdFromUrl,
    patientIdForItem,
    TEMP_ID_PREFIX,
    NON_QUEUEABLE_PATTERNS,
    OFFLINE_EXEMPT_PATHS,
    OFFLINE_QUEUED_EVENT,
    OFFLINE_QUEUE_CHANGED_EVENT,
    OFFLINE_SYNC_STATE_EVENT,
    OPEN_SYNC_PANEL_EVENT,
    AUTH_REFRESHED_EVENT,
} from './queueable';
export { flushOutbox, computeBackoffMs, replayBody } from './syncEngine';
export {
    runFullSync,
    resumeSyncAfterRefresh,
    cancelScheduledSyncRetry,
    isSyncRunning,
    isSyncBlockedByAuth,
    resetSyncCoordinatorForTests,
} from './syncCoordinator';
export {
    classifyConflict,
    fetchServerVersion,
    retryConflictedItem,
    keepServerVersion,
    summariseRecord,
    CLINICAL_ENTITY_KINDS,
    FINANCIAL_ENTITY_KINDS,
} from './conflictReview';
export {
    getSyncStatus,
    subscribeSyncStatus,
    setSyncState,
    setSyncProgress,
    setPullStatus,
    resetPullStatus,
    setAuthBlocked,
    restoreSyncStatus,
    resetSyncStatusForTests,
    SYNC_STATES,
    SYNC_META_KEY,
} from './offlineStatus';
export { cacheKeyForGet, storeGetResponse, getCachedRead, isReadCacheStale, toCachedResponse, READ_CACHE_TTL_MS } from './readCache';
export {
    routeMirrorWrite,
    mirrorGetResponse,
    getMirrorList,
    getMirrorRecord,
    getMirrorPatientRecords,
    getMirrorPatientRecord,
    getMirrorPatientValue,
    getMirrorDirectoryPage,
    searchMirrorPatients,
    normaliseSearchText,
    queryMirrorPayments,
    queryMirrorExpenses,
    queryMirrorLabOrders,
    queryMirrorNextVisitRequests,
    isMirrorStale,
    resolveWriteTarget,
    applyQueuedWriteToMirror,
    confirmPendingMirrorWrite,
    revertPendingMirrorWrite,
    removePendingMirrorForQueue,
    isTransientReadError,
    sameMirrorId,
    MIRROR_TTL_MS,
} from './mirror';
export {
    getOfflineIdentity,
    setOfflineIdentity,
    clearOfflineIdentity,
    resetOfflineIdentityForTests,
    checkOutboxItemIdentity,
    wipeOfflineData,
    rotateOfflineIdentityIfChanged,
    OFFLINE_IDENTITY_KEY,
} from './sessionScope';
export { default as CachedDataNote } from './CachedDataNote';
export { default as PendingChip } from './PendingChip';
export { default as OfflineStatusBar } from './OfflineStatusBar';
export { default as OfflineBlockedNotice } from './OfflineBlockedNotice';
export {
    isQueuedWriteResponse,
    queuedTempId,
    describeSaveResult,
    isOrphanedWriteError,
    isOfflineWriteBlockedError,
    isOfflineUnavailable,
    orphanedWriteMessage,
    toastSaveResult,
    dismissLoadingToast,
    toastSaveError,
} from './saveFeedback';
export { getCachedMeta } from './cachedMeta';
export { coldStartRetry, coldStartRetryDelay } from './retryPolicy';
export { warmReadCache, resetWarmReadCacheForTests, collectionsToWarm } from './warmReadCache';
export { initOfflineSync, retrySyncNow, useOfflineSyncStatus } from './useOfflineSync';
export { default as PendingSyncBadge } from './PendingSyncBadge';
