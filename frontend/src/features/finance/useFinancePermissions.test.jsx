import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useFinancePermissions } from './useFinancePermissions';

const mockUserState = vi.hoisted(() => ({ current: null }));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: mockUserState.current }),
}));

describe('useFinancePermissions (PR-14)', () => {
    beforeEach(() => {
        mockUserState.current = null;
    });

    it('denies Cash Activity and finance reports for receptionist while preserving payments and patient accounts', () => {
        mockUserState.current = { id: 10, role: 'receptionist', tenant_id: 1 };
        const { result } = renderHook(() => useFinancePermissions());

        expect(result.current.canViewActivity).toBe(false);
        expect(result.current.canViewPayments).toBe(true);
        expect(result.current.canViewPatientAccounts).toBe(true);
        expect(result.current.canViewOverview).toBe(false);
        expect(result.current.canViewPayroll).toBe(false);
    });

    it.each(['admin', 'manager', 'accountant'])('allows Cash Activity for %s', (role) => {
        mockUserState.current = { id: 20, role, tenant_id: 1 };
        const { result } = renderHook(() => useFinancePermissions());

        expect(result.current.canViewActivity).toBe(true);
    });

    it('denies Cash Activity for doctor', () => {
        mockUserState.current = { id: 30, role: 'doctor', tenant_id: 1 };
        const { result } = renderHook(() => useFinancePermissions());

        expect(result.current.canViewActivity).toBe(false);
    });
});
