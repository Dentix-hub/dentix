import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';

const mockState = vi.hoisted(() => ({ user: null, throwAuth: false }));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => {
        if (mockState.throwAuth) throw new Error('AuthProvider missing');
        return { user: mockState.user };
    },
}));

vi.mock('@/store/auth.store', () => ({
    useAuthStore: {
        getState: () => ({ user: mockState.user }),
    },
}));

import { usePermissions, ROLE_DEFAULT_MODULE_ACCESS } from './usePermissions';

describe('usePermissions', () => {
    beforeEach(() => {
        mockState.user = null;
        mockState.throwAuth = false;
    });

    it('reports no access for a module set to none', () => {
        mockState.user = { role: 'assistant', module_access: { clinical: 'none' } };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.getModuleAccess('clinical')).toBe('none');
        expect(result.current.canViewModule('clinical')).toBe(false);
        expect(result.current.canEditModule('clinical')).toBe(false);
    });

    it('allows viewing but not editing for read access', () => {
        mockState.user = { role: 'assistant', module_access: { finance: 'read' } };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.canViewModule('finance')).toBe(true);
        expect(result.current.canEditModule('finance')).toBe(false);
    });

    it('allows viewing and editing for write access', () => {
        mockState.user = { role: 'assistant', module_access: { inventory: 'write' } };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.canViewModule('inventory')).toBe(true);
        expect(result.current.canEditModule('inventory')).toBe(true);
    });

    it('gives admins full write access regardless of stored module access', () => {
        mockState.user = { role: 'admin', module_access: { finance: 'none', clinical: 'none' } };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.isAdmin).toBe(true);
        expect(result.current.canEditModule('finance')).toBe(true);
        expect(result.current.canEditModule('clinical')).toBe(true);
    });

    it('falls back to role defaults when no module access is stored', () => {
        mockState.user = { role: 'receptionist' };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.getModuleAccess('finance')).toBe(ROLE_DEFAULT_MODULE_ACCESS.receptionist.finance);
        expect(result.current.canEditModule('finance')).toBe(true);
        expect(result.current.canViewModule('inventory')).toBe(true);
        expect(result.current.canEditModule('inventory')).toBe(false);
        expect(result.current.canViewModule('reports')).toBe(false);
    });

    it('returns none for unknown roles', () => {
        mockState.user = { role: 'unknown_role' };
        const { result } = renderHook(() => usePermissions());

        expect(result.current.canViewModule('patients')).toBe(false);
        expect(result.current.canEditModule('patients')).toBe(false);
    });

    it('falls back to the auth store when the auth provider is unavailable', () => {
        mockState.user = { role: 'doctor', module_access: { labs: 'write' } };
        mockState.throwAuth = true;
        const { result } = renderHook(() => usePermissions());

        expect(result.current.canEditModule('labs')).toBe(true);
    });

    it('keeps nurse inventory read-only by default and grants inventory:session:use to doctor and nurse', () => {
        expect(ROLE_DEFAULT_MODULE_ACCESS.nurse.inventory).toBe('read');

        mockState.user = { role: 'nurse' };
        const nurseHook = renderHook(() => usePermissions());
        expect(nurseHook.result.current.canViewModule('inventory')).toBe(true);
        expect(nurseHook.result.current.canEditModule('inventory')).toBe(false);
        expect(nurseHook.result.current.hasPermission('inventory:session:use')).toBe(true);

        mockState.user = { role: 'doctor' };
        const doctorHook = renderHook(() => usePermissions());
        expect(doctorHook.result.current.canEditModule('inventory')).toBe(false);
        expect(doctorHook.result.current.hasPermission('inventory:session:use')).toBe(true);
    });
});
