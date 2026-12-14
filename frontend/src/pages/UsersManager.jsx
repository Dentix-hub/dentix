import { passwordPolicyError, PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH } from '@/auth/passwordPolicy';
import { useCallback, useState, useEffect, useRef } from 'react';
import logger from '@/utils/logger';
import { getUsers, registerUser, updateUser, deleteUser } from '../api';
import { UserPlus, Trash2, Shield, User, Users, Edit } from 'lucide-react';
import { ConfirmDialog, EmptyState, Modal, PageHeader, Button, Badge, SkeletonBox, toast } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
const CLINIC_USERS_PAGE_SIZE = 100;

export default function UsersManager() {
    const { t } = useTranslation();
    const tRef = useRef(t);
    tRef.current = t;
    const [users, setUsers] = useState([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(false);
    const [hasMore, setHasMore] = useState(false);
    const [loadingMore, setLoadingMore] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [deleteUserId, setDeleteUserId] = useState(null);
    // Form
    const [newUser, setNewUser] = useState({
        username: '',
        password: '',
        role: 'doctor',
        permissions: [],
        patient_visibility_mode: 'all_assigned'
    });
    // Permission Presets
    const permissionPresets = {
        doctor: ['view_patients', 'edit_patients', 'view_treatments', 'edit_treatments', 'view_calendar'],
        assistant: ['view_patients', 'view_calendar', 'view_treatments'],
        receptionist: ['view_patients', 'view_calendar', 'edit_patients'], // edit_patients for registration
        accountant: ['view_financials', 'view_reports'],
        custom: []
    };
    const loadUsers = useCallback(async () => {
        setLoading(true);
        setLoadError(false);
        try {
            const res = await getUsers();
            const list = res.data?.data ?? res.data;
            const normalized = Array.isArray(list) ? list : [];
            setUsers(normalized);
            setHasMore(normalized.length === CLINIC_USERS_PAGE_SIZE);
        } catch (err) {
            logger.error(err);
            setLoadError(true);
            setHasMore(false);
            if (err.response && err.response.status === 403) {
                toast.error(tRef.current('common.access_denied', 'Access Denied'));
            }
        } finally {
            setLoading(false);
        }
    }, []);
    const handleLoadMore = useCallback(async () => {
        if (loadingMore) return;
        setLoadingMore(true);
        try {
            const res = await getUsers({ skip: users.length, limit: CLINIC_USERS_PAGE_SIZE });
            const list = res.data?.data ?? res.data;
            const nextBatch = Array.isArray(list) ? list : [];
            setUsers((prev) => {
                const seen = new Set(prev.map((u) => u?.id).filter((id) => id !== undefined && id !== null));
                const merged = [...prev];
                for (const u of nextBatch) {
                    if (u?.id !== undefined && u?.id !== null) {
                        if (seen.has(u.id)) continue;
                        seen.add(u.id);
                    }
                    merged.push(u);
                }
                return merged;
            });
            setHasMore(nextBatch.length === CLINIC_USERS_PAGE_SIZE);
        } catch (err) {
            logger.error(err);
            toast.error(t('users.load_error'));
        } finally {
            setLoadingMore(false);
        }
    }, [loadingMore, t, users.length]);
    // Check admin, although App.jsx protects route, this is extra safety
    useEffect(() => {
        loadUsers();
    }, [loadUsers]);
    const handleOpenModal = (user = null) => {
        if (user) {
            let perms = [];
            try {
                if (user.permissions) {
                    perms = typeof user.permissions === 'string' ? JSON.parse(user.permissions) : user.permissions;
                }
            } catch (e) {
                logger.error("Error parsing permissions", e);
            }
            setNewUser({
                id: user.id,
                username: user.username,
                password: '', // Password empty on edit means unchanged
                role: user.role,
                permissions: perms,
                patient_visibility_mode: user.patient_visibility_mode || 'all_assigned'
            });
        } else {
            setNewUser({
                username: '',
                password: '',
                role: 'doctor',
                permissions: [],
                patient_visibility_mode: 'all_assigned'
            });
        }
        setIsModalOpen(true);
    };
    const handleSave = async () => {
        if (!newUser.username) return toast.error(t('common.messages.fill_all'));
        // Password required only for new users
        if (!newUser.id && !newUser.password) return toast.error(t('common.messages.fill_all'));
        if (newUser.password) {
            const policyError = passwordPolicyError(newUser.password, newUser.username);
            if (policyError) return toast.error(t(`auth.register.errors.${policyError}`));
        }
        setIsSaving(true);
        try {
            const dataToSend = {
                ...newUser,
                permissions: newUser.permissions ? JSON.stringify(newUser.permissions) : ''
            };
            if (newUser.id) {
                await updateUser(newUser.id, dataToSend);
            } else {
                await registerUser(dataToSend);
            }
            setIsModalOpen(false);
            setNewUser({ username: '', password: '', role: 'doctor', permissions: [], patient_visibility_mode: 'all_assigned' });
            loadUsers();
        } catch (err) {
            const detail = err.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('users.messages.save_error', 'فشل حفظ بيانات المستخدم'));
        } finally {
            setIsSaving(false);
        }
    };
    const handleDelete = (id) => {
        if (!id) {
            logger.error('Cannot delete user: id is undefined');
            return;
        }
        setDeleteUserId(id);
    };
    const confirmDeleteUser = async () => {
        if (!deleteUserId) return;
        try {
            await deleteUser(deleteUserId);
            loadUsers();
        } catch (err) {
            const detail = err.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('users.messages.delete_error', 'فشل حذف المستخدم'));
        }
    };

    const getRoleBadgeMeta = (role) => {
        switch (role) {
            case 'admin':
                return { variant: 'primary', label: t('users.roles.admin') };
            case 'doctor':
                return { variant: 'info', label: t('users.roles.doctor') };
            case 'assistant':
                return { variant: 'default', label: t('users.roles.assistant') };
            case 'receptionist':
                return { variant: 'default', label: t('users.roles.receptionist') };
            case 'accountant':
                return { variant: 'default', label: t('users.roles.accountant') };
            case 'custom':
                return { variant: 'default', label: t('users.roles.custom') };
            default:
                return { variant: 'default', label: t('users.roles.doctor') };
        }
    };

    const getVisibilityLabel = (mode) => {
        switch (mode) {
            case 'appointments_only':
                return t('users.form.vis_appt');
            case 'mixed':
                return t('users.form.vis_mixed');
            default:
                return t('users.form.vis_all');
        }
    };

    const parsePermissions = (raw) => {
        if (!raw) return [];
        if (Array.isArray(raw)) return raw;
        try {
            const parsed = JSON.parse(raw);
            return Array.isArray(parsed) ? parsed : [];
        } catch {
            return [];
        }
    };

    return (
        <div className="space-y-6">
            <PageHeader
                title={t('users.title')}
                subtitle={t('users.subtitle')}
                icon={Shield}
                actions={
                    <Button
                        type="button"
                        variant="primary"
                        icon={UserPlus}
                        onClick={() => handleOpenModal()}
                    >
                        {t('users.add_new')}
                    </Button>
                }
            />
            {loading && users.length === 0 ? (
                <div className="space-y-3 rounded-card border border-border bg-surface p-5" role="status">
                    <p className="text-sm font-medium text-text-secondary">{t('users.loading')}</p>
                    {Array.from({ length: 5 }).map((_, index) => (
                        <SkeletonBox key={index} height="3.5rem" className="rounded-control" />
                    ))}
                </div>
            ) : loadError && users.length === 0 ? (
                <div className="space-y-3 rounded-card border border-rose-200 bg-surface p-8 text-center dark:border-rose-900/50">
                    <p className="font-bold text-text-primary">{t('users.load_error')}</p>
                    <Button
                        type="button"
                        variant="primary"
                        onClick={loadUsers}
                    >
                        {t('common.retry')}
                    </Button>
                </div>
            ) : users.length === 0 ? (
                <EmptyState
                    icon={Users}
                    title={t('users.empty')}
                    action={
                        <Button
                            type="button"
                            variant="primary"
                            icon={UserPlus}
                            onClick={() => handleOpenModal()}
                        >
                            {t('users.add_new')}
                        </Button>
                    }
                />
            ) : (
                <>
                    <div className="overflow-x-auto rounded-card border border-border bg-surface">
                        <table className="w-full text-start text-sm">
                            <thead className="border-b border-border bg-surface-subtle text-text-secondary">
                                <tr>
                                    <th className="px-4 py-3 text-start font-bold">{t('users.table.user', 'المستخدم')}</th>
                                    <th className="px-4 py-3 text-start font-bold">{t('users.table.role', 'الدور')}</th>
                                    <th className="hidden px-4 py-3 text-start font-bold sm:table-cell">{t('users.table.scope', 'النطاق / الصلاحيات')}</th>
                                    <th className="px-4 py-3 text-end font-bold">{t('users.table.actions', 'الإجراءات')}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {users.map((user, index) => {
                                    const roleMeta = getRoleBadgeMeta(user.role);
                                    const perms = parsePermissions(user.permissions);
                                    const scopeText = user.role === 'admin'
                                        ? t('users.roles.admin')
                                        : user.role === 'doctor'
                                            ? getVisibilityLabel(user.patient_visibility_mode)
                                            : perms.length > 0
                                                ? t('users.table.custom_perms_count', { count: perms.length, defaultValue: `${perms.length}` })
                                                : '—';

                                    return (
                                        <tr key={user.id || `user-${index}`} className="transition-colors hover:bg-surface-hover/50">
                                            <td className="px-4 py-3.5">
                                                <div className="flex items-center gap-3">
                                                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-surface-subtle text-text-secondary">
                                                        {user.role === 'admin' ? <Shield size={17} aria-hidden="true" /> : <User size={17} aria-hidden="true" />}
                                                    </div>
                                                    <span className="font-bold text-text-primary">{user.username}</span>
                                                </div>
                                            </td>
                                            <td className="px-4 py-3.5">
                                                <Badge variant={roleMeta.variant} size="md">
                                                    {roleMeta.label}
                                                </Badge>
                                            </td>
                                            <td className="hidden px-4 py-3.5 text-xs tabular-nums text-text-secondary sm:table-cell">
                                                {scopeText}
                                            </td>
                                            <td className="px-4 py-3.5 text-end">
                                                {user.role !== 'admin' && (
                                                    <div className="inline-flex items-center justify-end gap-2">
                                                        <button
                                                            type="button"
                                                            onClick={() => handleOpenModal(user)}
                                                            className="inline-flex h-10 w-10 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-surface-hover hover:text-primary-700 dark:hover:text-primary-400"
                                                            title={t('users.edit_user')}
                                                            aria-label={t('users.edit_user')}
                                                        >
                                                            <Edit size={18} aria-hidden="true" />
                                                        </button>
                                                        <button
                                                            type="button"
                                                            onClick={() => handleDelete(user.id)}
                                                            className="inline-flex h-10 w-10 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-rose-50 hover:text-rose-700 dark:hover:bg-rose-950/30 dark:hover:text-rose-400"
                                                            title={t('common.delete', 'Delete')}
                                                            aria-label={t('common.delete', 'Delete')}
                                                        >
                                                            <Trash2 size={18} aria-hidden="true" />
                                                        </button>
                                                    </div>
                                                )}
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                    {hasMore && (
                        <div className="flex justify-center pt-2">
                            <Button
                                type="button"
                                variant="secondary"
                                onClick={handleLoadMore}
                                disabled={loadingMore}
                            >
                                {loadingMore ? t('users.loading') : t('common.load_more')}
                            </Button>
                        </div>
                    )}
                </>
            )}
            {/* Modal */}
            <Modal
                isOpen={isModalOpen}
                onClose={() => setIsModalOpen(false)}
                title={newUser.id ? t('users.edit_user') : t('users.add_new')}
                size="lg"
            >
                <div className="space-y-4">
                    <div>
                        <label htmlFor="user-modal-username" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('users.form.username')}</label>
                        <input
                            id="user-modal-username"
                            name="username"
                            value={newUser.username}
                            onChange={e => setNewUser({ ...newUser, username: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                    </div>
                    <div>
                        {newUser.id && <p className="mb-1 text-xs text-amber-600 dark:text-amber-400">{t('users.form.password_placeholder')}</p>}
                        <label htmlFor="user-modal-password" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('users.form.password')}</label>
                        <input
                            id="user-modal-password"
                            name="password"
                            type="password"
                            minLength={PASSWORD_MIN_LENGTH}
                            maxLength={PASSWORD_MAX_LENGTH * 2}
                            value={newUser.password}
                            onChange={e => setNewUser({ ...newUser, password: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                        <p className="mt-1 text-xs text-text-muted">{t('users.form.password_rule_hint')}</p>
                    </div>
                    <div>
                        <label htmlFor="user-modal-role" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('users.form.role')}</label>
                        <select
                            id="user-modal-role"
                            name="role"
                            value={newUser.role}
                            onChange={e => {
                                const r = e.target.value;
                                setNewUser({
                                    ...newUser,
                                    role: r,
                                    // Auto-fill permissions based on role, unless admin (full) or custom (empty)
                                    permissions: r === 'admin' ? [] : (permissionPresets[r] || [])
                                });
                            }}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        >
                            <option value="doctor">{t('users.roles.doctor')}</option>
                            <option value="assistant">{t('users.roles.assistant')}</option>
                            <option value="receptionist">{t('users.roles.receptionist')}</option>
                            <option value="accountant">{t('users.roles.accountant')}</option>
                            <option value="custom">{t('users.roles.custom')}</option>
                            <option value="admin">{t('users.roles.admin')}</option>
                        </select>
                        {newUser.role === 'custom' && (
                            <p className="mt-1.5 text-xs text-text-muted">
                                {t('users.roles.custom')}
                            </p>
                        )}
                    </div>
                    {/* Data Visibility Mode (For Doctors) */}
                    {newUser.role === 'doctor' && (
                        <div>
                            <label htmlFor="user-modal-visibility" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('users.form.visibility')}</label>
                            <select
                                id="user-modal-visibility"
                                value={newUser.patient_visibility_mode}
                                onChange={e => setNewUser({ ...newUser, patient_visibility_mode: e.target.value })}
                                className="w-full rounded-control border border-amber-300 bg-amber-50/70 p-3 text-text-primary outline-none transition-colors focus:border-amber-500 dark:border-amber-800/60 dark:bg-amber-950/20"
                            >
                                <option value="all_assigned">{t('users.form.vis_all')}</option>
                                <option value="appointments_only">{t('users.form.vis_appt')}</option>
                                <option value="mixed">{t('users.form.vis_mixed')}</option>
                            </select>
                            <p className="mt-1 text-xs text-text-muted">{t('users.form.visibility_hint')}</p>
                        </div>
                    )}
                    {/* Granular Permissions (Not for Admin) */}
                    {newUser.role !== 'admin' && (
                        <div className="mt-2 border-t border-border pt-4">
                            <span className="mb-2 block text-sm font-bold text-text-secondary">{t('users.form.detailed_perms')}</span>
                            <div className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
                                {[
                                    { id: 'view_patients', label: t('users.permissions.view_patients') },
                                    { id: 'edit_patients', label: t('users.permissions.edit_patients') },
                                    { id: 'delete_patients', label: t('users.permissions.delete_patients') },
                                    { id: 'view_treatments', label: t('users.permissions.view_treatments') },
                                    { id: 'edit_treatments', label: t('users.permissions.edit_treatments') },
                                    { id: 'view_calendar', label: t('users.permissions.view_calendar') },
                                    { id: 'manage_lab', label: t('users.permissions.manage_lab') },
                                    { id: 'manage_inventory', label: t('users.permissions.manage_inventory') },
                                    { id: 'view_financials', label: t('users.permissions.view_financials') },
                                    { id: 'view_reports', label: t('users.permissions.view_reports') },
                                    { id: 'manage_users', label: t('users.permissions.manage_users') },
                                    { id: 'manage_settings', label: t('users.permissions.manage_settings') },
                                ].map(perm => (
                                    <label key={perm.id} className="flex cursor-pointer items-center gap-2 text-text-secondary">
                                        <input
                                            type="checkbox"
                                            checked={newUser.permissions?.includes(perm.id)}
                                            onChange={e => {
                                                const current = newUser.permissions || [];
                                                if (e.target.checked) {
                                                    setNewUser({ ...newUser, permissions: [...current, perm.id] });
                                                } else {
                                                    setNewUser({ ...newUser, permissions: current.filter(p => p !== perm.id) });
                                                }
                                            }}
                                            className="rounded border-border text-primary focus:ring-primary/20"
                                        />
                                        <span>{perm.label}</span>
                                    </label>
                                ))}
                            </div>
                        </div>
                    )}
                    <div className="flex justify-end gap-3 pt-4">
                        <Button type="button" variant="secondary" disabled={isSaving} onClick={() => setIsModalOpen(false)}>
                            {t('users.form.cancel')}
                        </Button>
                        <Button type="button" variant="primary" isLoading={isSaving} onClick={handleSave}>
                            {newUser.id ? t('users.form.update') : t('users.form.save')}
                        </Button>
                    </div>
                </div>
            </Modal>
            <ConfirmDialog
                isOpen={deleteUserId !== null}
                onClose={() => setDeleteUserId(null)}
                onConfirm={confirmDeleteUser}
                title={t('common.confirm', 'Confirm')}
                message={t('users.form.delete_confirm')}
                confirmText={t('common.delete', 'Delete')}
                cancelText={t('users.form.cancel')}
                variant="danger"
            />
        </div>
    );
}

