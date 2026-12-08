import { beforeEach, describe, expect, it, vi } from 'vitest';

describe('tenant store commercial controls (PR-10)', () => {
    beforeEach(() => {
        vi.resetModules();
    });

    it('clears tenant identity, entitlements, feature flags, loading, and errors', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.setState({
            tenant: { id: 11, name: 'Sensitive Clinic', plan: 'enterprise' },
            entitlements: { effective_subscription_status: 'ACTIVE', capacities: { ai: { remaining_quota: 10 } } },
            loading: true,
            error: new Error('sensitive tenant error'),
            features: { BILLING: true, AI_ASSISTANT: true },
        });

        useTenantStore.getState().clearTenant();

        expect(useTenantStore.getState()).toMatchObject({
            tenant: null,
            entitlements: null,
            loading: false,
            error: null,
            features: {},
        });
    });

    it('unknown plan name never enables commercial features (fail-closed contract)', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        // Simulate setTenant with an unknown plan name
        useTenantStore.getState().setTenant({ id: 42, plan: 'unrecognized_gold_super_tier' });

        const state = useTenantStore.getState();
        // Baseline clinical navigation may exist, but all commercial capabilities MUST be false
        expect(state.hasFeature('BILLING')).toBe(false);
        expect(state.hasFeature('INVENTORY')).toBe(false);
        expect(state.hasFeature('LABORATORIES')).toBe(false);
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.hasFeature('EXPORT_REPORTS')).toBe(false);
        expect(state.hasFeature('TENANT_BACKUPS')).toBe(false);
    });

    it('null/missing plan name defaults to fail-closed baseline, not full access', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        useTenantStore.getState().setTenant({ id: 50, plan: null });

        const state = useTenantStore.getState();
        expect(state.hasFeature('BILLING')).toBe(false);
        expect(state.hasFeature('INVENTORY')).toBe(false);
        expect(state.hasFeature('LABORATORIES')).toBe(false);
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
    });

    it('canonical entitlements snapshot correctly enables granted capabilities and quotas', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        const mockSnapshot = {
            tenant_id: 101,
            tenant_name: 'Cairo Dental Center',
            effective_subscription_status: 'ACTIVE',
            can_read_clinical: true,
            can_write_clinical: true,
            can_write_billable: true,
            can_create_appointments: true,
            capacities: {
                seats: { limit: 5, used: 2, remaining: 3, is_exhausted: false },
                ai: { is_enabled: true, daily_limit: 10, remaining_quota: 8, window_reset: 'clinic_local_midnight', timezone: 'Africa/Cairo' },
            },
            capabilities: {
                BILLING: { effective_allowed: true, reason_code: 'ACTIVE_PLAN_GRANT' },
                INVENTORY: { effective_allowed: true, reason_code: 'ACTIVE_PLAN_GRANT' },
                LABORATORIES: { effective_allowed: false, reason_code: 'FEATURE_DISABLED_IN_PLAN' },
                AI_ASSISTANT: { effective_allowed: true, reason_code: 'ACTIVE_PLAN_GRANT' },
                EXPORT_REPORTS: { effective_allowed: false, reason_code: 'COMMERCIAL_UPGRADE_REQUIRED' },
            },
        };

        useTenantStore.getState().setEntitlements(mockSnapshot);

        const state = useTenantStore.getState();
        expect(state.hasFeature('BILLING')).toBe(true);
        expect(state.hasFeature('INVENTORY')).toBe(true);
        expect(state.hasFeature('LABORATORIES')).toBe(false);
        expect(state.hasFeature('AI_ASSISTANT')).toBe(true);
        expect(state.hasFeature('EXPORT_REPORTS')).toBe(false);

        expect(state.getAIQuota()).toMatchObject({
            daily_limit: 10,
            remaining_quota: 8,
            is_enabled: true,
        });
        expect(state.getSeatsQuota()).toMatchObject({
            limit: 5,
            used: 2,
            remaining: 3,
        });
        expect(state.getEffectiveStatus()).toBe('ACTIVE');
    });

    it('expired or read-only subscription disables write capabilities while preserving clinical read', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        const mockExpiredSnapshot = {
            tenant_id: 102,
            effective_subscription_status: 'EXPIRED',
            is_past_end: true,
            is_in_grace: false,
            can_read_clinical: true,
            can_write_clinical: false,
            can_write_billable: false,
            can_create_appointments: false,
            capacities: {
                seats: { limit: 2, used: 2, remaining: 0, is_exhausted: true },
                ai: { is_enabled: false, daily_limit: 0, remaining_quota: 0 },
            },
            capabilities: {
                BILLING: { effective_allowed: false, reason_code: 'SUBSCRIPTION_EXPIRED' },
                INVENTORY: { effective_allowed: false, reason_code: 'SUBSCRIPTION_EXPIRED' },
                LABORATORIES: { effective_allowed: false, reason_code: 'SUBSCRIPTION_EXPIRED' },
                AI_ASSISTANT: { effective_allowed: false, reason_code: 'SUBSCRIPTION_EXPIRED' },
            },
        };

        useTenantStore.getState().setEntitlements(mockExpiredSnapshot);

        const state = useTenantStore.getState();
        // Clinical reading remains true under Clinical History Invariant
        expect(state.hasFeature('PATIENTS')).toBe(true);
        // All mutations/commercial capabilities are false
        expect(state.hasFeature('BILLING')).toBe(false);
        expect(state.hasFeature('INVENTORY')).toBe(false);
        expect(state.hasFeature('LABORATORIES')).toBe(false);
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.getEffectiveStatus()).toBe('EXPIRED');
    });

    it('canonical server snapshot (ai_insights + is_enabled) controls AI_ASSISTANT without altering other capabilities', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        // Snapshot matching backend build_tenant_entitlement_diagnostics (/api/v1/settings/entitlements)
        const canonicalAllowedSnapshot = {
            tenant_id: 201,
            tenant_name: 'Nile Clinic',
            plan_id: 2,
            plan_name: 'professional',
            effective_subscription_status: 'active',
            can_read_clinical: true,
            can_write_clinical: true,
            can_write_billable: true,
            can_create_appointments: true,
            capacities: {
                seats: { limit: 5, used: 2, remaining: 3, is_exhausted: false },
                ai: { is_enabled: true, daily_limit: 10, remaining_quota: 7, window_reset: '2026-11-13T22:00:00Z' },
            },
            capabilities: {
                clinical: { key: 'clinical', effective_allowed: true, runtime_allowed: true, reason_code: 'active_grant' },
                billing: { key: 'billing', effective_allowed: true, runtime_allowed: true, reason_code: 'active_grant' },
                inventory: { key: 'inventory', effective_allowed: true, runtime_allowed: true, reason_code: 'active_grant' },
                laboratories: { key: 'laboratories', effective_allowed: false, runtime_allowed: false, reason_code: 'plan_restricted' },
                export_reports: { key: 'export_reports', effective_allowed: true, runtime_allowed: true, reason_code: 'active_grant' },
                ai_insights: { key: 'ai_insights', effective_allowed: true, runtime_allowed: true, reason_code: 'active_grant' },
                tenant_backups: { key: 'tenant_backups', effective_allowed: false, runtime_allowed: false, reason_code: 'plan_restricted' },
            },
        };

        useTenantStore.getState().setEntitlements(canonicalAllowedSnapshot);

        let state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(true);
        expect(state.hasFeature('ai_insights')).toBe(true);
        // Other capabilities preserved per existing behavior
        expect(state.hasFeature('billing')).toBe(true);
        expect(state.hasFeature('inventory')).toBe(true);
        expect(state.hasFeature('laboratories')).toBe(false);
        expect(state.hasFeature('PATIENTS')).toBe(true);
        expect(state.hasFeature('BILLING')).toBe(true);

        // Denied when ai_insights.effective_allowed is false even if is_enabled is true
        useTenantStore.getState().setEntitlements({
            ...canonicalAllowedSnapshot,
            capabilities: {
                ...canonicalAllowedSnapshot.capabilities,
                ai_insights: { key: 'ai_insights', effective_allowed: false, runtime_allowed: false, reason_code: 'plan_restricted' },
            },
        });
        state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.hasFeature('ai_insights')).toBe(false);

        // Denied when capacities.ai.is_enabled is false even if ai_insights.effective_allowed is true
        useTenantStore.getState().setEntitlements({
            ...canonicalAllowedSnapshot,
            capacities: {
                ...canonicalAllowedSnapshot.capacities,
                ai: { is_enabled: false, daily_limit: 0, remaining_quota: 0 },
            },
        });
        state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.hasFeature('ai_insights')).toBe(false);

        // Fail-closed when capacities.ai or is_enabled is missing (deficient snapshot)
        useTenantStore.getState().setEntitlements({
            ...canonicalAllowedSnapshot,
            capacities: { seats: canonicalAllowedSnapshot.capacities.seats },
        });
        state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.hasFeature('ai_insights')).toBe(false);

        // Fail-closed when ai_insights capability key is absent / unknown
        const capsWithoutAi = { ...canonicalAllowedSnapshot.capabilities };
        delete capsWithoutAi.ai_insights;
        useTenantStore.getState().setEntitlements({
            ...canonicalAllowedSnapshot,
            capabilities: capsWithoutAi,
        });
        state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);

        // Contradictory legacy uppercase AI_ASSISTANT cannot override canonical ai_insights=false
        useTenantStore.getState().setEntitlements({
            ...canonicalAllowedSnapshot,
            capabilities: {
                ...canonicalAllowedSnapshot.capabilities,
                ai_insights: { key: 'ai_insights', effective_allowed: false, reason_code: 'emergency_restricted' },
                AI_ASSISTANT: { key: 'AI_ASSISTANT', effective_allowed: true, reason_code: 'stale_fixture' },
            },
        });
        state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.hasFeature('ai_insights')).toBe(false);
    });

    it('missing snapshot never enables AI_ASSISTANT even on professional plan while keeping plan derivation untouched', async () => {
        const { api } = await import('@/api');
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        // Direct setTenant before snapshot
        useTenantStore.getState().setTenant({ id: 77, name: 'Pro Clinic', plan: 'professional' });
        expect(useTenantStore.getState().hasFeature('AI_ASSISTANT')).toBe(false);
        expect(useTenantStore.getState().hasFeature('BILLING')).toBe(true);
        expect(useTenantStore.getState().hasFeature('INVENTORY')).toBe(true);

        // fetchTenant where /api/v1/users/me returns professional plan, but /api/v1/settings/entitlements fails
        vi.spyOn(api, 'get').mockImplementation(async (url) => {
            if (url === '/api/v1/users/me') {
                return { data: { tenant: { id: 77, name: 'Pro Clinic', plan: 'professional' } } };
            }
            throw new Error('entitlements unavailable');
        });

        await useTenantStore.getState().fetchTenant();

        const state = useTenantStore.getState();
        expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        expect(state.entitlements).toBeNull();
        expect(state.hasFeature('BILLING')).toBe(true);
    });

    it('maps real backend lowercase capability keys (laboratories, inventory, export_reports, tenant_backups) to uppercase UI keys', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');
        useTenantStore.getState().clearTenant();

        useTenantStore.getState().setEntitlements({
            tenant_id: 301,
            plan_name: 'essential',
            effective_subscription_status: 'active',
            can_read_clinical: true,
            can_write_clinical: true,
            can_write_billable: true,
            can_create_appointments: true,
            capacities: {
                seats: { limit: 2, used: 1, remaining: 1, is_exhausted: false },
                ai: { is_enabled: true, daily_limit: 2, remaining_quota: 2 },
            },
            capabilities: {
                clinical: { key: 'clinical', effective_allowed: true },
                billing: { key: 'billing', effective_allowed: true },
                laboratories: { key: 'laboratories', effective_allowed: true },
                inventory: { key: 'inventory', effective_allowed: true },
                export_reports: { key: 'export_reports', effective_allowed: true },
                tenant_backups: { key: 'tenant_backups', effective_allowed: true },
                ai_insights: { key: 'ai_insights', effective_allowed: true },
            },
        });

        const state = useTenantStore.getState();
        expect(state.hasFeature('LABORATORIES')).toBe(true);
        expect(state.hasFeature('LAB_INTEGRATION')).toBe(true);
        expect(state.hasFeature('INVENTORY')).toBe(true);
        expect(state.hasFeature('EXPORT_REPORTS')).toBe(true);
        expect(state.hasFeature('TENANT_BACKUPS')).toBe(true);
        expect(state.hasFeature('BILLING')).toBe(true);

        // Explicit lowercase false stays fail-closed even if uppercase fallback exists
        useTenantStore.getState().setEntitlements({
            effective_subscription_status: 'active',
            capabilities: {
                laboratories: { key: 'laboratories', effective_allowed: false },
                LABORATORIES: { key: 'LABORATORIES', effective_allowed: true },
            },
        });
        expect(useTenantStore.getState().hasFeature('LABORATORIES')).toBe(false);
        expect(useTenantStore.getState().hasFeature('LAB_INTEGRATION')).toBe(false);
    });

    it('supports essential and business launch plan baseline derivation while keeping AI fail-closed', async () => {
        const { useTenantStore } = await import('@/store/tenant.store');

        for (const plan of ['essential', 'business', 'local', 'clinic', 'center']) {
            useTenantStore.getState().clearTenant();
            useTenantStore.getState().setTenant({ id: 302, plan });
            const state = useTenantStore.getState();
            expect(state.hasFeature('LABORATORIES')).toBe(true);
            expect(state.hasFeature('LAB_INTEGRATION')).toBe(true);
            expect(state.hasFeature('INVENTORY')).toBe(true);
            expect(state.hasFeature('BILLING')).toBe(true);
            expect(state.hasFeature('EXPORT_REPORTS')).toBe(true);
            expect(state.hasFeature('TENANT_BACKUPS')).toBe(true);
            expect(state.hasFeature('AI_ASSISTANT')).toBe(false);
        }
    });
});
