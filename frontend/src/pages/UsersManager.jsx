import { passwordPolicyError, PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH } from '@/auth/passwordPolicy';
import { useCallback, useState, useEffect } from 'react';
import logger from '@/utils/logger';
import { getUsers, registerUser, updateUser, deleteUser } from '../api';
import { UserPlus, Trash2, Shield, User, Edit } from 'lucide-react';
import { ConfirmDialog, toast } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
const CLINIC_USERS_PAGE_SIZE = 100;

export default function UsersManager() {
    const { t } = useTranslation();
    const [users, setUsers] = useState([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(false);
    const [hasMore, setHasMore] = useState(false);
    const [loadingMore, setLoadingMore] = useState(false);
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
                toast.error('Access Denied');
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
            toast.error('Failed to save user: ' + (err.response?.data?.detail || err.message));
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
            toast.error('Error: ' + (err.response?.data?.detail || err.message));
        }
    };
    return (
        <div className="space-y-6 animate-in fade-in duration-500">
            <div className="flex justify-between items-center">
                <div>
                    <h2 className="text-2xl font-bold text-slate-800">{t('users.title')}</h2>
                    <p className="text-slate-500">{t('users.subtitle')}</p>
                </div>
                <button
                    onClick={() => handleOpenModal()}
                    className="flex items-center gap-2 px-6 py-3 bg-primary text-white font-bold rounded-xl hover:bg-sky-600 shadow-lg shadow-primary/20 transition-all"
                >
                    <UserPlus size={20} /> {t('users.add_new')}
                </button>
            </div>
            {loading && users.length === 0 ? (
                <div className="p-10 text-center text-slate-500">{t('users.loading')}</div>
            ) : loadError && users.length === 0 ? (
                <div className="bg-white dark:bg-slate-800 p-8 rounded-2xl border border-rose-200 dark:border-rose-900/40 text-center space-y-3">
                    <p className="font-bold text-slate-700 dark:text-slate-200">{t('users.load_error')}</p>
                    <button
                        type="button"
                        onClick={loadUsers}
                        className="px-5 py-2 bg-primary text-white font-bold rounded-xl hover:bg-sky-600 transition-colors"
                    >
                        {t('common.retry')}
                    </button>
                </div>
            ) : users.length === 0 ? (
                <div className="bg-white dark:bg-slate-800 p-10 rounded-2xl border border-dashed border-slate-200 dark:border-slate-700 text-center text-slate-500">
                    {t('users.empty')}
                </div>
            ) : (
            <>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
                {users.map((user, index) => {
                    const roleConfig = {
                        admin: { bg: 'bg-teal-100 dark:bg-teal-900/30', text: 'text-teal-600', label: `🔐 ${t('users.roles.admin')}`, icon: <Shield size={24} /> },
                        doctor: { bg: 'bg-blue-100 dark:bg-blue-900/30', text: 'text-blue-600', label: `👨‍⚕️ ${t('users.roles.doctor')}`, icon: <User size={24} /> },
                        assistant: { bg: 'bg-teal-100 dark:bg-teal-900/30', text: 'text-teal-600', label: `👩‍⚕️ ${t('users.roles.assistant')}`, icon: <User size={24} /> },
                        receptionist: { bg: 'bg-amber-100 dark:bg-amber-900/30', text: 'text-amber-600', label: `📋 ${t('users.roles.receptionist')}`, icon: <User size={24} /> },
                        accountant: { bg: 'bg-emerald-100 dark:bg-emerald-900/30', text: 'text-emerald-600', label: `💰 ${t('users.roles.accountant')}`, icon: <User size={24} /> },
                        custom: { bg: 'bg-gray-100 dark:bg-gray-700', text: 'text-gray-600', label: `🛠️ ${t('users.roles.custom')}`, icon: <User size={24} /> },
                    };
                    const config = roleConfig[user.role] || roleConfig.doctor;
                    return (
                        <div key={user.id || `user-${index}`} className="bg-white dark:bg-slate-800 p-6 rounded-2xl shadow-sm border border-slate-100 dark:border-white/5 flex items-center justify-between group hover:shadow-md transition-all">
                            <div className="flex items-center gap-4">
                                <div className={`p-4 rounded-full ${config.bg} ${config.text}`}>
                                    {user.role === 'admin' ? <Shield size={24} /> : <User size={24} />}
                                </div>
                                <div>
                                    <h3 className="font-bold text-lg text-slate-800 dark:text-white">{user.username}</h3>
                                    <span className={`text-xs px-2 py-1 rounded-full font-bold ${config.bg} ${config.text}`}>
                                        {config.label}
                                    </span>
                                </div>
                            </div>
                            {user.role !== 'admin' && (
                                <div className="flex gap-2">
                                    <button onClick={() => handleOpenModal(user)} className="p-2 text-slate-300 hover:text-blue-500 hover:bg-blue-50 dark:hover:bg-blue-500/10 rounded-lg transition-colors">
                                        <Edit size={20} />
                                    </button>
                                    <button onClick={() => handleDelete(user.id)} className="p-2 text-slate-300 hover:text-red-500 hover:bg-red-50 dark:hover:bg-red-500/10 rounded-lg transition-colors">
                                        <Trash2 size={20} />
                                    </button>
                                </div>
                            )}
                        </div>
                    );
                })}
            </div>
            {hasMore && (
                <div className="flex justify-center pt-2">
                    <button
                        type="button"
                        onClick={handleLoadMore}
                        disabled={loadingMore}
                        className="px-5 py-2.5 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-bold text-sm rounded-xl hover:bg-slate-50 dark:hover:bg-slate-700 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                        {loadingMore ? t('users.loading') : t('common.load_more')}
                    </button>
                </div>
            )}
            </>
            )}
            {/* Modal */}
            {isModalOpen && (
                <div className="fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4">
                    <div className="bg-white w-full max-w-md rounded-2xl p-6 shadow-2xl animate-in zoom-in duration-200">
                        <h3 className="text-xl font-bold mb-4 text-slate-800">{newUser.id ? t('users.edit_user') : t('users.add_new')}</h3>
                        <div className="space-y-4">
                            <div>
                                <label className="block text-sm font-bold text-slate-700 mb-1">{t('users.form.username')}</label>
                                <input
                                    value={newUser.username}
                                    onChange={e => setNewUser({ ...newUser, username: e.target.value })}
                                    className="w-full p-3 bg-slate-50 rounded-xl border border-slate-200 outline-none focus:border-primary transition-colors"
                                />
                            </div>
                            <div>
                                {newUser.id && <p className="text-xs text-amber-600 mb-1">{t('users.form.password_placeholder')}</p>}
                                <label className="block text-sm font-bold text-slate-700 mb-1">{t('users.form.password')}</label>
                                <input
                                    type="password"
                                    minLength={PASSWORD_MIN_LENGTH}
                                    maxLength={PASSWORD_MAX_LENGTH * 2}
                                    value={newUser.password}
                                    onChange={e => setNewUser({ ...newUser, password: e.target.value })}
                                    className="w-full p-3 bg-slate-50 rounded-xl border border-slate-200 outline-none focus:border-primary transition-colors"
                                />
                                <p className="text-xs text-slate-500 mt-1">{t('users.form.password_rule_hint')}</p>
                            </div>
                            <div>
                                <label className="block text-sm font-bold text-slate-700 mb-1">{t('users.form.role')}</label>
                                <select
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
                                    className="w-full p-3 bg-slate-50 rounded-xl border border-slate-200 outline-none focus:border-primary transition-colors"
                                >
                                    <option value="doctor">👨‍⚕️ {t('users.roles.doctor')}</option>
                                    <option value="assistant">👩‍⚕️ {t('users.roles.assistant')}</option>
                                    <option value="receptionist">📋 {t('users.roles.receptionist')}</option>
                                    <option value="accountant">💰 {t('users.roles.accountant')}</option>
                                    <option value="custom">🛠️ {t('users.roles.custom')}</option>
                                    <option value="admin">🔐 {t('users.roles.admin')}</option>
                                </select>
                                <p className="text-xs text-slate-500 mt-2">
                                    {newUser.role === 'custom' ? t('users.roles.custom') : ''}
                                </p>
                            </div>
                            {/* Data Visibility Mode (For Doctors) */}
                            {newUser.role === 'doctor' && (
                                <div>
                                    <label className="block text-sm font-bold text-slate-700 mb-1">{t('users.form.visibility')}</label>
                                    <select
                                        value={newUser.patient_visibility_mode}
                                        onChange={e => setNewUser({ ...newUser, patient_visibility_mode: e.target.value })}
                                        className="w-full p-3 bg-amber-50 rounded-xl border border-amber-200 outline-none focus:border-amber-500 transition-colors"
                                    >
                                        <option value="all_assigned">{t('users.form.vis_all')}</option>
                                        <option value="appointments_only">{t('users.form.vis_appt')}</option>
                                        <option value="mixed">{t('users.form.vis_mixed')}</option>
                                    </select>
                                    <p className="text-xs text-slate-500 mt-1">{t('users.form.visibility_hint')}</p>
                                </div>
                            )}
                            {/* Granular Permissions (Not for Admin) */}
                            {newUser.role !== 'admin' && (
                                <div className="border-t pt-4 mt-2">
                                    <label className="block text-sm font-bold text-slate-700 mb-2">{t('users.form.detailed_perms')}</label>
                                    <div className="grid grid-cols-2 gap-2 text-sm">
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
                                            <label key={perm.id} className="flex items-center gap-2 cursor-pointer">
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
                                                    className="rounded text-primary focus:ring-primary"
                                                />
                                                <span className="text-slate-600">{perm.label}</span>
                                            </label>
                                        ))}
                                    </div>
                                </div>
                            )}
                            <div className="flex justify-end gap-3 mt-6">
                                <button onClick={() => setIsModalOpen(false)} className="px-4 py-2 hover:bg-slate-100 rounded-lg font-bold text-slate-500">{t('users.form.cancel')}</button>
                                <button onClick={handleSave} className="px-6 py-2 bg-primary text-white font-bold rounded-lg hover:bg-sky-600 shadow-lg shadow-primary/20">{newUser.id ? t('users.form.update') : t('users.form.save')}</button>
                            </div>
                        </div>
                    </div>
                </div>
            )}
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

