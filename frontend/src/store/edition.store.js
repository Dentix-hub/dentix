import { create } from 'zustand';
import { api } from '@/api';
import { isLocalEdition } from '@/local/edition';

const DEFAULT_SAAS_CAPABILITIES = {
    super_admin: true,
    billing_subscriptions: true,
    ai_assistant: true,
    ocr: true,
    google_drive: true,
    web_push: true,
    whatsapp_api: true,
    forgot_password_email: true,
    self_registration: true,
};

const DEFAULT_LOCAL_CAPABILITIES = {
    super_admin: false,
    billing_subscriptions: false,
    ai_assistant: false,
    ocr: false,
    google_drive: false,
    web_push: false,
    whatsapp_api: false,
    forgot_password_email: false,
    self_registration: false,
};

function initialCapabilities() {
    return isLocalEdition()
        ? { ...DEFAULT_LOCAL_CAPABILITIES }
        : { ...DEFAULT_SAAS_CAPABILITIES };
}

export const useEditionStore = create((set) => ({
    edition: isLocalEdition() ? 'local' : 'saas',
    capabilities: initialCapabilities(),
    loaded: false,

    setEditionInfo: (payload) => {
        if (!payload || typeof payload !== 'object') return;
        const edition = payload.edition === 'local' ? 'local' : 'saas';
        const fallback = edition === 'local' ? DEFAULT_LOCAL_CAPABILITIES : DEFAULT_SAAS_CAPABILITIES;
        set({
            edition,
            capabilities: {
                ...fallback,
                ...(payload.capabilities || {}),
            },
            loaded: true,
        });
    },

    fetchEditionInfo: async () => {
        try {
            const res = await api.get('/api/v1/global-settings');
            const payload = res.data?.data ?? res.data;
            if (payload && (payload.edition || payload.capabilities)) {
                const edition = payload.edition === 'local' ? 'local' : (isLocalEdition() ? 'local' : 'saas');
                const fallback = edition === 'local' ? DEFAULT_LOCAL_CAPABILITIES : DEFAULT_SAAS_CAPABILITIES;
                set({
                    edition,
                    capabilities: {
                        ...fallback,
                        ...(payload.capabilities || {}),
                    },
                    loaded: true,
                });
            }
        } catch {
            // Retain build-time edition defaults safely
        }
    },
}));
