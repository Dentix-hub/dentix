/**
 * T030 — single owner for the shared assistant conversation panel.
 *
 * There is exactly one panel instance in the application (rendered by Layout).
 * Launchers never render a panel of their own: they only call `open()` with a
 * context and the element that should receive focus when the panel closes.
 *
 * Chat content, drafts, receipts and confirmations are NEVER persisted. The
 * only thing allowed in web storage is an opaque server conversation id keyed
 * by the authenticated owner (user + tenant) and the conversation context, so
 * a real page refresh can restore the exact conversation the owner selected.
 * A scope whose access was revoked keeps no selection and is blocked until a
 * fresh, authorized server read proves access again.
 */
import { create } from 'zustand';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

export const GENERAL_CONTEXT = Object.freeze({
    kind: 'general',
    patientId: null,
    source: 'launcher',
    sourceRefs: [],
});

const SELECTION_STORAGE_KEY = 'dentix.assistant.selection.v1';

function contextKeyOf(context) {
    if (context?.kind === 'patient' && Number.isFinite(Number(context.patientId)) && Number(context.patientId) > 0) {
        return `patient:${Number(context.patientId)}`;
    }
    return 'general';
}

export { contextKeyOf };

export function ownerKeyOf({ userId, tenantId } = {}) {
    return `${userId ?? 'anonymous'}:${tenantId ?? 'unknown'}`;
}

export function scopeKeyOf(ownerKey, context) {
    return `${ownerKey}|${contextKeyOf(context)}`;
}

/** Numeric authenticated user + tenant identity; never derived from model output. */
export function useAssistantOwnerKey() {
    const user = useAuthStore((state) => state.user);
    const tenant = useTenantStore((state) => state.tenant);
    const entitlements = useTenantStore((state) => state.entitlements);
    return ownerKeyOf({
        userId: user?.id,
        tenantId: tenant?.id ?? user?.tenant_id ?? entitlements?.tenant_id,
    });
}

// Web storage holds only opaque conversation ids. No message, patient name,
// confirmation challenge or draft detail is ever written here.
function readStoredSelection() {
    try {
        if (typeof window === 'undefined' || !window.sessionStorage) return {};
        const parsed = JSON.parse(window.sessionStorage.getItem(SELECTION_STORAGE_KEY) || '{}');
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
    } catch {
        return {};
    }
}

function writeStoredSelection(map) {
    try {
        if (typeof window === 'undefined' || !window.sessionStorage) return;
        const keys = Object.keys(map);
        if (keys.length === 0) window.sessionStorage.removeItem(SELECTION_STORAGE_KEY);
        else window.sessionStorage.setItem(SELECTION_STORAGE_KEY, JSON.stringify(map));
    } catch {
        /* storage may be unavailable; in-memory selection still works */
    }
}

function storedSelectionKey(scopeKey) {
    return String(scopeKey);
}

function memorySelection(state, scopeKey) {
    return Object.prototype.hasOwnProperty.call(state.selectionByScope, scopeKey)
        ? state.selectionByScope[scopeKey]
        : undefined;
}

function withoutScope(map, scopeKey) {
    if (!Object.prototype.hasOwnProperty.call(map, scopeKey)) return map;
    const next = { ...map };
    delete next[scopeKey];
    return next;
}

function sourceRefsEqual(a = [], b = []) {
    return JSON.stringify(a || []) === JSON.stringify(b || []);
}

export const useAssistantPanelStore = create((set, get) => ({
    isOpen: false,
    context: GENERAL_CONTEXT,
    ownerKey: null,
    // Bumped whenever the owner, context or panel session changes. Async work
    // captures it and is discarded if it no longer matches before any state
    // (messages, drafts, receipts, submissions) is committed.
    epoch: 0,
    // A live ref object ({ current: HTMLElement }) for the launcher to restore focus.
    returnFocus: null,
    // In-memory mirror of the persisted opaque selection, keyed by scope.
    selectionByScope: {},
    // Scopes whose access loss was confirmed by the server. Submissions stay
    // blocked until a successful authorized read clears the flag.
    revokedScopes: {},

    open: ({ context = GENERAL_CONTEXT, returnFocus = null, ownerKey = null } = {}) => {
        const prev = get();
        const nextOwnerKey = ownerKey ?? prev.ownerKey;
        const ownerChanged = nextOwnerKey !== prev.ownerKey;
        const contextChanged = contextKeyOf(context) !== contextKeyOf(prev.context);
        const sourceChanged = !sourceRefsEqual(prev.context?.sourceRefs, context?.sourceRefs);
        set({
            isOpen: true,
            context,
            ownerKey: nextOwnerKey,
            returnFocus,
            epoch: prev.epoch + (ownerChanged || contextChanged || sourceChanged || !prev.isOpen ? 1 : 0),
            selectionByScope: ownerChanged ? {} : prev.selectionByScope,
        });
        if (ownerChanged) {
            const stored = prev.ownerKey === null
                ? Object.fromEntries(Object.entries(readStoredSelection()).filter(([key]) => key.startsWith(`${nextOwnerKey}|`)))
                : {};
            writeStoredSelection(stored);
        }
    },

    // Route-driven context change (patient chart A → B) while the panel is
    // open. The panel stays open, but the epoch is bumped so every in-flight
    // send/detail/action from the previous scope is discarded. A scope change
    // rebinds; a same-patient source_refs change only invalidates in-flight
    // work and keeps the selected conversation.
    rebindToContext: (context) => set((prev) => {
        const keyChanged = contextKeyOf(context) !== contextKeyOf(prev.context);
        const sourceChanged = !sourceRefsEqual(prev.context?.sourceRefs, context?.sourceRefs);
        if (!keyChanged && !sourceChanged) return prev;
        return { context, epoch: prev.epoch + 1 };
    }),

    // Keep the launcher ref so the panel can restore focus on close.
    close: () => set({ isOpen: false }),

    // Called when the authenticated user/tenant changes (logout, account or
    // clinic switch, impersonation). Drops every owner-scoped marker.
    resetForOwner: (ownerKey) => {
        writeStoredSelection({});
        set((prev) => ({
            isOpen: false,
            context: GENERAL_CONTEXT,
            ownerKey,
            returnFocus: null,
            epoch: prev.epoch + 1,
            selectionByScope: {},
            revokedScopes: {},
        }));
    },

    selectConversation: (scopeKey, conversationId) => set((prev) => {
        const next = { ...prev.selectionByScope, [scopeKey]: conversationId };
        const stored = readStoredSelection();
        stored[storedSelectionKey(scopeKey)] = conversationId;
        writeStoredSelection(stored);
        return { selectionByScope: next };
    }),

    selectedConversationFor: (scopeKey) => {
        const memory = memorySelection(get(), scopeKey);
        if (memory) return memory;
        const stored = readStoredSelection()[storedSelectionKey(scopeKey)];
        return typeof stored === 'string' && stored.length > 0 ? stored : undefined;
    },

    forgetConversations: () => {
        writeStoredSelection({});
        set((prev) => ({
            epoch: prev.epoch + 1,
            selectionByScope: {},
            revokedScopes: {},
        }));
    },

    // An explicit "new conversation" forgets only this scope's opaque marker.
    forgetConversation: (scopeKey) => {
        const stored = readStoredSelection();
        writeStoredSelection(withoutScope(stored, storedSelectionKey(scopeKey)));
        set((prev) => ({ selectionByScope: withoutScope(prev.selectionByScope, scopeKey) }));
    },

    // Drop only the revoked scope without invalidating an in-flight guard.
    // Also removes the opaque id from web storage and blocks the scope.
    markScopeRevoked: (scopeKey) => {
        const stored = readStoredSelection();
        writeStoredSelection(withoutScope(stored, storedSelectionKey(scopeKey)));
        set((prev) => ({
            selectionByScope: withoutScope(prev.selectionByScope, scopeKey),
            revokedScopes: { ...prev.revokedScopes, [scopeKey]: true },
        }));
    },

    // A fresh, authorized server read of this scope re-enables submissions.
    clearScopeRevoked: (scopeKey) => set((prev) => {
        if (!prev.revokedScopes[scopeKey]) return prev;
        return { revokedScopes: withoutScope(prev.revokedScopes, scopeKey) };
    }),

    isScopeRevoked: (scopeKey) => Boolean(get().revokedScopes[scopeKey]),

    snapshot: () => {
        const state = get();
        return {
            epoch: state.epoch,
            ownerKey: state.ownerKey,
            contextKey: contextKeyOf(state.context),
        };
    },

    isCurrent: (captured) => {
        if (!captured) return false;
        const state = get();
        return state.isOpen
            && captured.epoch === state.epoch
            && captured.ownerKey === state.ownerKey
            && captured.contextKey === contextKeyOf(state.context);
    },
}));


// Logout and clinic-access changes must clear selections even when Layout has
// already unmounted or the assistant is hidden by the entitlement gate.
useAuthStore.subscribe((state, previous) => {
    if (!previous.user || (state.user?.id === previous.user.id
        && state.user?.tenant_id === previous.user.tenant_id
        && state.user?.role === previous.user.role)) return;
    useAssistantPanelStore.getState().resetForOwner(null);
});

useTenantStore.subscribe((state, previous) => {
    const currentTenant = state.entitlements?.tenant_id ?? state.tenant?.id;
    const priorTenant = previous.entitlements?.tenant_id ?? previous.tenant?.id;
    const accessLost = previous.features?.AI_ASSISTANT && !state.features?.AI_ASSISTANT;
    if ((priorTenant != null && currentTenant !== priorTenant) || accessLost) {
        useAssistantPanelStore.getState().resetForOwner(null);
    }
});
