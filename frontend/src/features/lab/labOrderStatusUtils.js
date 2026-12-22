const LEGACY_ALIAS_MAP = {
    sent: 'in_progress',
    sent_to_lab: 'in_progress',
    ready: 'completed',
    received: 'completed',
};

export const normalizeLabOrderStatus = (value) => {
    if (!value) return 'pending';
    const raw = String(value).trim().toLowerCase().replace(/[\s-]+/g, '_');
    return LEGACY_ALIAS_MAP[raw] || raw || 'pending';
};
