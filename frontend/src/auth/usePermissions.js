import { useMemo } from 'react';
import { useAuth } from '@/auth/useAuth';
import { useAuthStore } from '@/store/auth.store';

export const MODULE_KEYS = [
    'patients',
    'appointments',
    'clinical',
    'finance',
    'reports',
    'inventory',
    'labs',
    'ai',
];

const VALID_ACCESS_LEVELS = new Set(['none', 'read', 'write']);
const ADMIN_ROLES = new Set(['admin', 'super_admin']);

const allWrite = () => Object.fromEntries(MODULE_KEYS.map((key) => [key, 'write']));

/**
 * Mirrors backend `default_module_access_for_role` from legacy ROLE_PERMISSIONS.
 * Used as a backward-compatible fallback for mocks and legacy sessions that do
 * not carry `module_access` or a version-2 permissions payload.
 */
export const ROLE_DEFAULT_MODULE_ACCESS = {
    admin: allWrite(),
    super_admin: allWrite(),
    manager: {
        patients: 'write',
        appointments: 'write',
        clinical: 'read',
        finance: 'write',
        reports: 'write',
        inventory: 'write',
        labs: 'write',
        ai: 'write',
    },
    doctor: {
        patients: 'write',
        appointments: 'write',
        clinical: 'write',
        finance: 'none',
        reports: 'none',
        inventory: 'read',
        labs: 'write',
        ai: 'write',
    },
    receptionist: {
        patients: 'write',
        appointments: 'write',
        clinical: 'read',
        finance: 'write',
        reports: 'none',
        inventory: 'read',
        labs: 'read',
        ai: 'write',
    },
    nurse: {
        patients: 'read',
        appointments: 'read',
        clinical: 'write',
        finance: 'none',
        reports: 'none',
        inventory: 'read',
        labs: 'read',
        ai: 'write',
    },
    assistant: {
        patients: 'read',
        appointments: 'read',
        clinical: 'read',
        finance: 'none',
        reports: 'none',
        inventory: 'read',
        labs: 'read',
        ai: 'write',
    },
    accountant: {
        patients: 'read',
        appointments: 'read',
        clinical: 'read',
        finance: 'write',
        reports: 'write',
        inventory: 'none',
        labs: 'read',
        ai: 'write',
    },
};

const MODULE_PERMISSIONS = {
    patients: {
        read: ['patient:read', 'patient:search'],
        write: ['patient:create', 'patient:update', 'patient:delete'],
    },
    appointments: {
        read: ['appointment:read'],
        write: ['appointment:create', 'appointment:update', 'appointment:cancel'],
    },
    clinical: {
        read: ['clinical:read'],
        write: ['clinical:write', 'treatment:write'],
    },
    finance: {
        read: ['finance:receivable:read', 'finance:payment:read', 'finance:expense:read'],
        write: [
            'finance:payment:create',
            'finance:expense:manage',
            'financial:read',
            'financial:write',
        ],
    },
    reports: {
        read: [
            'finance:overview:read',
            'finance:report:read',
            'finance:compensation:read',
            'finance:payroll:read',
        ],
        write: ['finance:report:export', 'finance:payroll:manage'],
    },
    inventory: {
        read: ['inventory:read'],
        write: ['inventory:manage'],
    },
    labs: {
        read: ['lab:read'],
        write: ['lab:write'],
    },
    ai: {
        read: ['ai:chat'],
        write: [],
    },
};

function emptyModuleAccess() {
    return Object.fromEntries(MODULE_KEYS.map((key) => [key, 'none']));
}

function normalizeAccessLevel(level) {
    return typeof level === 'string' && VALID_ACCESS_LEVELS.has(level) ? level : null;
}

function parseJsonMaybe(raw) {
    if (typeof raw !== 'string') return raw;
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
        return JSON.parse(trimmed);
    } catch {
        return raw;
    }
}

export function parsePermissionsModules(raw) {
    const parsed = parseJsonMaybe(raw);
    if (
        parsed
        && typeof parsed === 'object'
        && !Array.isArray(parsed)
        && parsed.version === 2
        && parsed.modules
        && typeof parsed.modules === 'object'
        && !Array.isArray(parsed.modules)
    ) {
        return parsed.modules;
    }
    return null;
}

export function resolveRoleDefaultModuleAccess(role) {
    const key = String(role || '').toLowerCase();
    const defaults = ROLE_DEFAULT_MODULE_ACCESS[key];
    if (!defaults) return emptyModuleAccess();
    return { ...defaults };
}

function parseLegacyPermissionsList(raw) {
    const parsed = parseJsonMaybe(raw);
    if (Array.isArray(parsed)) {
        return parsed.filter((item) => typeof item === 'string');
    }
    return [];
}

function derivePermissionsFromModules(moduleAccess, isAdmin, role) {
    if (isAdmin) return [];
    const permissions = new Set();
    MODULE_KEYS.forEach((moduleKey) => {
        const level = moduleAccess[moduleKey];
        if (level === 'read' || level === 'write') {
            MODULE_PERMISSIONS[moduleKey].read.forEach((perm) => permissions.add(perm));
        }
        if (level === 'write') {
            (MODULE_PERMISSIONS[moduleKey].write || []).forEach((perm) => permissions.add(perm));
        }
    });
    if (moduleAccess.finance === 'write') {
        permissions.add('finance:payment:void');
        permissions.add('finance:patient_account:adjust');
    }
    if (moduleAccess.inventory === 'write' || (moduleAccess.inventory === 'read' && ['doctor', 'nurse', 'manager'].includes(role))) {
        permissions.add('inventory:session:use');
    }
    return [...permissions];
}

/**
 * Pure permission state builder. Exported so components that already resolve
 * the session user (e.g. PatientDetails fallback) can stay provider-safe.
 */
export function createPermissionState(user) {
    const role = String(user?.role || '').toLowerCase();
    const isAdmin = ADMIN_ROLES.has(role);
    const defaults = resolveRoleDefaultModuleAccess(role);
    const storedV2Modules = parsePermissionsModules(user?.permissions);
    const explicitModuleAccess =
        user?.module_access && typeof user.module_access === 'object' && !Array.isArray(user.module_access)
            ? user.module_access
            : null;

    const moduleAccess = {};
    MODULE_KEYS.forEach((moduleKey) => {
        if (isAdmin) {
            moduleAccess[moduleKey] = 'write';
            return;
        }
        const explicitLevel = normalizeAccessLevel(explicitModuleAccess?.[moduleKey]);
        if (explicitLevel) {
            moduleAccess[moduleKey] = explicitLevel;
            return;
        }
        const storedLevel = normalizeAccessLevel(storedV2Modules?.[moduleKey]);
        moduleAccess[moduleKey] = storedLevel || defaults[moduleKey] || 'none';
    });

    const effectivePermissions = Array.isArray(user?.effective_permissions)
        ? user.effective_permissions.filter((perm) => typeof perm === 'string')
        : (() => {
            const legacyList = parseLegacyPermissionsList(user?.permissions);
            if (legacyList.length > 0) return legacyList;
            return derivePermissionsFromModules(moduleAccess, isAdmin, role);
        })();

    const effectivePermissionsSet = new Set(effectivePermissions);

    const getModuleAccess = (moduleKey) => (
        MODULE_KEYS.includes(moduleKey) ? moduleAccess[moduleKey] || 'none' : 'none'
    );
    const canViewModule = (moduleKey) => (
        MODULE_KEYS.includes(moduleKey) && getModuleAccess(moduleKey) !== 'none'
    );
    const canEditModule = (moduleKey) => (
        MODULE_KEYS.includes(moduleKey) && getModuleAccess(moduleKey) === 'write'
    );
    const hasPermission = (permission) => {
        if (!permission) return false;
        if (isAdmin) return true;
        return effectivePermissionsSet.has(permission);
    };

    return {
        getModuleAccess,
        canViewModule,
        canEditModule,
        hasPermission,
        moduleAccess,
        effectivePermissions,
        isAdmin,
    };
}

export function usePermissions() {
    let user = null;
    try {
        const auth = useAuth();
        user = auth?.user ?? null;
    } catch {
        user = useAuthStore.getState?.()?.user ?? null;
    }

    return useMemo(() => createPermissionState(user), [user]);
}
