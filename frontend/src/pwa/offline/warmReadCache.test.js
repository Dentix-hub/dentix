import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
    native: true,
    getPatients: vi.fn().mockResolvedValue({ data: [] }),
    getPatientDirectory: vi.fn().mockResolvedValue({ data: [] }),
    getPatientTreatments: vi.fn().mockResolvedValue({ data: [] }),
    getPatientTeeth: vi.fn().mockResolvedValue({ data: [] }),
    getPatientClinicalWorkspace: vi.fn().mockResolvedValue({ data: {} }),
    getPatientClinicalWorkItems: vi.fn().mockResolvedValue({ data: [] }),
    getPatientCareSessions: vi.fn().mockResolvedValue({ data: [] }),
    getPatientClinicalPlans: vi.fn().mockResolvedValue({ data: [] }),
    getPrescriptions: vi.fn().mockResolvedValue({ data: [] }),
    getPatientPayments: vi.fn().mockResolvedValue({ data: [] }),
    getAppointments: vi.fn().mockResolvedValue({ data: [] }),
    getReceptionNextVisitRequests: vi.fn().mockResolvedValue({ data: [] }),
    getDashboardStats: vi.fn().mockResolvedValue({ data: {} }),
    getPayments: vi.fn().mockResolvedValue({ data: [] }),
    getExpenses: vi.fn().mockResolvedValue({ data: [] }),
    getMaterials: vi.fn().mockResolvedValue({ data: [] }),
    getStockSummary: vi.fn().mockResolvedValue({ data: [] }),
    getCategories: vi.fn().mockResolvedValue({ data: [] }),
    getWarehouses: vi.fn().mockResolvedValue({ data: [] }),
    getLabOrders: vi.fn().mockResolvedValue({ data: [] }),
    getLaboratories: vi.fn().mockResolvedValue({ data: [] }),
    getPatientLabOrders: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => mocks.native },
}));

vi.mock('../../api/patients', () => ({
    getPatients: mocks.getPatients,
    getPatientDirectory: mocks.getPatientDirectory,
    getPatientTeeth: mocks.getPatientTeeth,
    getPatientClinicalWorkspace: mocks.getPatientClinicalWorkspace,
    getPatientClinicalWorkItems: mocks.getPatientClinicalWorkItems,
    getPatientCareSessions: mocks.getPatientCareSessions,
    getPatientClinicalPlans: mocks.getPatientClinicalPlans,
    getPrescriptions: mocks.getPrescriptions,
    getPatientPayments: mocks.getPatientPayments,
}));

vi.mock('../../api/treatments', () => ({
    getPatientTreatments: mocks.getPatientTreatments,
}));

vi.mock('../../api/appointments', () => ({
    getAppointments: mocks.getAppointments,
    getReceptionNextVisitRequests: mocks.getReceptionNextVisitRequests,
}));

vi.mock('../../api/billing', () => ({
    getDashboardStats: mocks.getDashboardStats,
    getPayments: mocks.getPayments,
    getExpenses: mocks.getExpenses,
}));

vi.mock('../../api/inventory', () => ({
    getMaterials: mocks.getMaterials,
    getStockSummary: mocks.getStockSummary,
    getCategories: mocks.getCategories,
    getWarehouses: mocks.getWarehouses,
}));

vi.mock('../../api/labs', () => ({
    getLabOrders: mocks.getLabOrders,
    getLaboratories: mocks.getLaboratories,
    getPatientLabOrders: mocks.getPatientLabOrders,
}));

import { CONNECTION_STATES, useConnectivityStore } from '../connectivity/connectivityStore';
import { warmReadCache, resetWarmReadCacheForTests } from './warmReadCache';

describe('warmReadCache', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mocks.native = true;
        resetWarmReadCacheForTests();
        useConnectivityStore.getState().resetForTests();
        useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
    });

    it('fetches the three daily lists when online in Capacitor mode', async () => {
        await warmReadCache();
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
        expect(mocks.getPatientDirectory).toHaveBeenCalledWith({ q: '', cursor: null, limit: 30, scope: 'all' });
        expect(mocks.getAppointments).toHaveBeenCalledTimes(1);
        expect(mocks.getDashboardStats).toHaveBeenCalledTimes(1);
    });

    it('is a no-op on the plain web', async () => {
        mocks.native = false;
        await warmReadCache();
        expect(mocks.getPatients).not.toHaveBeenCalled();
    });

    it('is a no-op while DEGRADED (recovery is the trigger there)', async () => {
        useConnectivityStore.getState().setState(CONNECTION_STATES.DEGRADED);
        await warmReadCache();
        expect(mocks.getPatients).not.toHaveBeenCalled();
    });

    it('never throws when a list fetch fails (a warm-up must not break boot)', async () => {
        mocks.getPatients.mockRejectedValueOnce(new Error('cold server'));
        await expect(warmReadCache()).resolves.toBe(true);
        expect(mocks.getAppointments).toHaveBeenCalledTimes(1);
    });

    it('throttles repeat attempts to at most once per 5 minutes', async () => {
        await warmReadCache();
        await warmReadCache();
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
    });

    it('force bypasses the throttle (the sync pull after a flush must never be throttled away)', async () => {
        await warmReadCache();
        await warmReadCache({ force: true });
        expect(mocks.getPatients).toHaveBeenCalledTimes(2);
    });

    it('reports per-collection status through onCollection, including failures', async () => {
        mocks.getExpenses.mockRejectedValueOnce(new Error('down'));
        const seen = {};
        await warmReadCache({ onCollection: (key, status) => { seen[key] = status.status; } });
        expect(seen.patients).toBe('done');
        expect(seen.appointments).toBe('done');
        expect(seen.expenses).toBe('failed');
        expect(seen['directory-pages']).toBe('done');
        // No upcoming appointments in the default mocks: no per-patient step.
        expect(seen['patient-clinical']).toBeUndefined();
    });

    it('reports the per-patient clinical step when upcoming appointments exist', async () => {
        const soon = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString();
        mocks.getAppointments.mockResolvedValueOnce({ data: [{ id: 1, patient_id: 10, date_time: soon }] });
        const seen = {};
        await warmReadCache({ onCollection: (key, status) => { seen[key] = status.status; } });
        expect(seen['patient-clinical']).toBe('done');
    });

    it('seeds every mirrored global collection, not just the three daily lists', async () => {
        await warmReadCache();
        expect(mocks.getPayments).toHaveBeenCalledTimes(1);
        expect(mocks.getExpenses).toHaveBeenCalledTimes(1);
        expect(mocks.getMaterials).toHaveBeenCalledTimes(1);
        expect(mocks.getStockSummary).toHaveBeenCalledTimes(1);
        expect(mocks.getCategories).toHaveBeenCalledTimes(1);
        expect(mocks.getWarehouses).toHaveBeenCalledTimes(1);
        expect(mocks.getLabOrders).toHaveBeenCalledTimes(1);
        expect(mocks.getLaboratories).toHaveBeenCalledTimes(1);
        expect(mocks.getReceptionNextVisitRequests).toHaveBeenCalledWith({ status: 'all' });
    });

    it('walks the remaining directory pages so the patient mirror covers the whole directory', async () => {
        const page1 = [{ id: 1, name: 'A' }];
        Object.defineProperty(page1, '_pagination', {
            value: { next_cursor: 'c1', has_more: true, limit: 30 },
        });
        const page2 = [{ id: 2, name: 'B' }];
        Object.defineProperty(page2, '_pagination', {
            value: { next_cursor: null, has_more: false, limit: 100 },
        });
        mocks.getPatientDirectory
            .mockResolvedValueOnce({ data: page1 })
            .mockResolvedValueOnce({ data: page2 });
        await warmReadCache();
        expect(mocks.getPatientDirectory).toHaveBeenCalledTimes(2);
        expect(mocks.getPatientDirectory).toHaveBeenNthCalledWith(2, { q: '', cursor: 'c1', limit: 100, scope: 'all' });
    });

    it('warms per-patient clinical data only for patients with an appointment in the next 7 days', async () => {
        const soon = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString();
        const far = new Date(Date.now() + 30 * 24 * 60 * 60 * 1000).toISOString();
        const past = new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString();
        mocks.getAppointments.mockResolvedValueOnce({ data: [
            { id: 1, patient_id: 10, date_time: soon },
            { id: 2, patient_id: 11, date_time: far },
            { id: 3, patient_id: 12, date_time: past },
            { id: 4, patient_id: 10, date_time: soon },
        ] });
        await warmReadCache();
        expect(mocks.getPatientTreatments).toHaveBeenCalledTimes(1);
        expect(mocks.getPatientTreatments).toHaveBeenCalledWith(10);
        expect(mocks.getPatientTeeth).toHaveBeenCalledWith(10);
        expect(mocks.getPatientClinicalWorkspace).toHaveBeenCalledWith(10);
        expect(mocks.getPatientClinicalWorkItems).toHaveBeenCalledWith(10);
        expect(mocks.getPatientCareSessions).toHaveBeenCalledWith(10);
        expect(mocks.getPatientClinicalPlans).toHaveBeenCalledWith(10);
        expect(mocks.getPrescriptions).toHaveBeenCalledWith(10);
        expect(mocks.getPatientPayments).toHaveBeenCalledWith(10);
        expect(mocks.getPatientLabOrders).toHaveBeenCalledWith(10);
    });

    it('warms no per-patient clinical data when there are no upcoming appointments', async () => {
        await warmReadCache();
        expect(mocks.getPatientTreatments).not.toHaveBeenCalled();
        expect(mocks.getPrescriptions).not.toHaveBeenCalled();
    });
});

describe('warmReadCache — PR #391 M3 role/entitlement filtering', () => {
    // NOTE: this describe is top-level, so the first describe's beforeEach does
    // NOT run here — repeat the shared setup (clear mocks, reset the 5-minute
    // throttle, force the connection ONLINE) or stale call counts leak in.
    beforeEach(async () => {
        vi.clearAllMocks();
        mocks.native = true;
        resetWarmReadCacheForTests();
        useConnectivityStore.getState().resetForTests();
        useConnectivityStore.getState().setState(CONNECTION_STATES.ONLINE);
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        useAuthStore.getState().clearAuth();
        useTenantStore.setState({ features: {}, tenant: null, entitlements: null });
    });

    it('skips entirely for SUPER_ADMIN (no clinic data to warm)', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { collectionsToWarm } = await import('./warmReadCache');
        useAuthStore.getState().setUser({ id: 1, role: 'super_admin', tenant_id: null });
        expect(collectionsToWarm()).toEqual([]);
        await expect(warmReadCache()).resolves.toBe(false);
        expect(mocks.getPatients).not.toHaveBeenCalled();
        expect(mocks.getAppointments).not.toHaveBeenCalled();
    });

    it('warms only the collections the session is entitled to', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        useAuthStore.getState().setUser({ id: 2, role: 'doctor', tenant_id: 7 });
        useTenantStore.setState({
            features: { PATIENTS: true, APPOINTMENTS: true, BILLING: false, INVENTORY: false, LABORATORIES: false },
        });
        await warmReadCache();
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
        expect(mocks.getAppointments).toHaveBeenCalledTimes(1);
        expect(mocks.getDashboardStats).toHaveBeenCalledTimes(1);
        expect(mocks.getPayments).not.toHaveBeenCalled();
        expect(mocks.getExpenses).not.toHaveBeenCalled();
        expect(mocks.getMaterials).not.toHaveBeenCalled();
        expect(mocks.getStockSummary).not.toHaveBeenCalled();
        expect(mocks.getLabOrders).not.toHaveBeenCalled();
        expect(mocks.getLaboratories).not.toHaveBeenCalled();
    });

    it('warms everything when entitlements are not loaded yet (fail-open prefetch)', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        // Admin has no role exclusions, so the fail-open intent of
        // this test is preserved (a doctor would skip expenses and
        // inventory — see the role tests below).
        useAuthStore.getState().setUser({ id: 2, role: 'admin', tenant_id: 7 });
        useTenantStore.setState({ features: {} });
        await warmReadCache();
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
        expect(mocks.getPayments).toHaveBeenCalledTimes(1);
        expect(mocks.getMaterials).toHaveBeenCalledTimes(1);
        expect(mocks.getLabOrders).toHaveBeenCalledTimes(1);
    });

    it('receptionist warms no expenses, inventory, labs or clinical data', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        const { collectionsToWarm } = await import('./warmReadCache');
        useAuthStore.getState().setUser({ id: 3, role: 'receptionist', tenant_id: 7 });
        useTenantStore.setState({
            features: { PATIENTS: true, APPOINTMENTS: true, BILLING: true, INVENTORY: true, LABORATORIES: true },
        });
        expect(collectionsToWarm().map((c) => c.key)).toEqual([
            'patients', 'patients-directory', 'appointments', 'dashboard-stats', 'payments', 'next-visit-requests',
        ]);
        const soon = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString();
        mocks.getAppointments.mockResolvedValueOnce({ data: [{ id: 1, patient_id: 10, date_time: soon }] });
        await warmReadCache();
        expect(mocks.getPatients).toHaveBeenCalledTimes(1);
        expect(mocks.getAppointments).toHaveBeenCalledTimes(1);
        expect(mocks.getPayments).toHaveBeenCalledTimes(1);
        expect(mocks.getExpenses).not.toHaveBeenCalled();
        expect(mocks.getMaterials).not.toHaveBeenCalled();
        expect(mocks.getStockSummary).not.toHaveBeenCalled();
        expect(mocks.getLabOrders).not.toHaveBeenCalled();
        expect(mocks.getLaboratories).not.toHaveBeenCalled();
        expect(mocks.getPatientTreatments).not.toHaveBeenCalled();
        expect(mocks.getPrescriptions).not.toHaveBeenCalled();
    });

    it('accountant warms no clinical data or inventory', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        const { collectionsToWarm } = await import('./warmReadCache');
        useAuthStore.getState().setUser({ id: 4, role: 'accountant', tenant_id: 7 });
        useTenantStore.setState({
            features: { PATIENTS: true, APPOINTMENTS: true, BILLING: true, INVENTORY: true, LABORATORIES: true },
        });
        expect(collectionsToWarm().map((c) => c.key)).toEqual([
            'patients', 'patients-directory', 'appointments', 'dashboard-stats', 'payments', 'expenses',
            'lab-orders', 'laboratories', 'next-visit-requests',
        ]);
        const soon = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString();
        mocks.getAppointments.mockResolvedValueOnce({ data: [{ id: 1, patient_id: 10, date_time: soon }] });
        await warmReadCache();
        expect(mocks.getPayments).toHaveBeenCalledTimes(1);
        expect(mocks.getExpenses).toHaveBeenCalledTimes(1);
        expect(mocks.getMaterials).not.toHaveBeenCalled();
        expect(mocks.getStockSummary).not.toHaveBeenCalled();
        expect(mocks.getPatientTreatments).not.toHaveBeenCalled();
        expect(mocks.getPrescriptions).not.toHaveBeenCalled();
    });

    it('doctor warms no expenses or inventory, but does warm labs and clinical data', async () => {
        const { useAuthStore } = await import('../../store/auth.store');
        const { useTenantStore } = await import('../../store/tenant.store');
        const { collectionsToWarm } = await import('./warmReadCache');
        useAuthStore.getState().setUser({ id: 2, role: 'doctor', tenant_id: 7 });
        useTenantStore.setState({
            features: { PATIENTS: true, APPOINTMENTS: true, BILLING: true, INVENTORY: true, LABORATORIES: true },
        });
        expect(collectionsToWarm().map((c) => c.key)).toEqual([
            'patients', 'patients-directory', 'appointments', 'dashboard-stats', 'payments',
            'lab-orders', 'laboratories', 'next-visit-requests',
        ]);
        const soon = new Date(Date.now() + 2 * 24 * 60 * 60 * 1000).toISOString();
        mocks.getAppointments.mockResolvedValueOnce({ data: [{ id: 1, patient_id: 10, date_time: soon }] });
        await warmReadCache();
        expect(mocks.getExpenses).not.toHaveBeenCalled();
        expect(mocks.getMaterials).not.toHaveBeenCalled();
        expect(mocks.getPayments).toHaveBeenCalledTimes(1);
        expect(mocks.getLabOrders).toHaveBeenCalledTimes(1);
        expect(mocks.getPatientTreatments).toHaveBeenCalledWith(10);
    });
});
