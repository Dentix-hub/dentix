import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Database, Upload, Download, AlertTriangle, FileSpreadsheet } from 'lucide-react';
import * as api from '@/api';
import { ConfirmDialog } from '@/shared/ui';
const BackupSettings = ({ backupStatus, currentUser, setMessage, loadUserInfo, refreshBackupStatus }) => {
    const { t, i18n } = useTranslation();
    const dateLocale = i18n?.language?.startsWith('ar') ? 'ar-EG' : 'en-US';
    const [restoring, setRestoring] = useState(false);
    const [exportingXlsx, setExportingXlsx] = useState(false);
    const [restorePreview, setRestorePreview] = useState(null);
    const [restorePassword, setRestorePassword] = useState('');
    const [restoreOperation, setRestoreOperation] = useState(null);
    const [backupOperation, setBackupOperation] = useState(null);
    const [driveBackups, setDriveBackups] = useState([]);
    const [nextPage, setNextPage] = useState(null);
    const [purgeConfirmOpen, setPurgeConfirmOpen] = useState(false);
    const backupRequestKey = useRef(null);

    const readBlobText = async (blob) => {
        if (typeof blob?.text === 'function') {
            return await blob.text();
        }
        if (typeof FileReader !== 'undefined') {
            return new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(reader.result);
                reader.onerror = () => reject(reader.error);
                reader.readAsText(blob);
            });
        }
        if (typeof Response !== 'undefined') {
            try {
                return await new Response(blob).text();
            } catch {
                // ignore
            }
        }
        return '';
    };

    const extractErrorMessage = async (err, fallbackText) => {
        let detail = '';
        const status = err?.response?.status;
        const data = err?.response?.data;

        if (data instanceof Blob || (data && typeof data.text === 'function')) {
            try {
                const text = await readBlobText(data);
                const parsed = JSON.parse(text);
                detail = parsed.detail || parsed.message || text;
            } catch {
                try {
                    const text = await readBlobText(data);
                    if (text && text.length < 300) detail = text;
                } catch {
                    // ignore
                }
            }
        } else if (data && typeof data === 'object') {
            detail = data.detail || data.message || '';
        } else if (typeof data === 'string') {
            try {
                const parsed = JSON.parse(data);
                detail = parsed.detail || parsed.message || data;
            } catch {
                detail = data;
            }
        } else if (err?.message) {
            detail = err.message;
        }

        if (detail) {
            return status ? `${detail} (${status})` : detail;
        }
        return status ? `${fallbackText} (${status})` : fallbackText;
    };

    const handleExportXlsx = async () => {
        try {
            setExportingXlsx(true);
            setMessage({ type: 'info', text: t('backup.export_excel_loading') });
            const response = await api.exportTenantBackupXlsx();
            const blob = new Blob([response.data], {
                type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            });
            const url = window.URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;

            let filename = '';
            const disposition = response.headers?.['content-disposition'];
            if (disposition) {
                const match = disposition.match(/filename="?([^"]+)"?/);
                if (match && match[1]) filename = match[1];
            }
            if (!filename) {
                const tenantName = currentUser?.tenant?.name || `tenant_${currentUser?.tenant_id || 'backup'}`;
                const slug = tenantName.toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^_+|_+$/g, '') || 'backup';
                const today = new Date().toISOString().split('T')[0];
                filename = `dentix-backup-${slug}-${today}.xlsx`;
            }

            link.setAttribute('download', filename);
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
            setMessage({ type: 'success', text: t('backup.export_excel_success') });
        } catch (err) {
            const msg = await extractErrorMessage(err, t('backup.export_excel_fail'));
            setMessage({ type: 'error', text: msg });
        } finally {
            setExportingXlsx(false);
        }
    };
    const handleDownload = async () => {
        try {
            const response = await api.exportTenantBackup();
            const url = window.URL.createObjectURL(new Blob([response.data]));
            const link = document.createElement('a');
            link.href = url;
            const timestamp = new Date().toISOString().split('T')[0];
            link.setAttribute('download', `clinic_backup_${timestamp}.json`);
            document.body.appendChild(link);
            link.click();
            link.remove();
        } catch (err) {
            const msg = await extractErrorMessage(err, t('backup.download_fail', 'فشل تحميل النسخة الاحتياطية'));
            setMessage({ type: 'error', text: msg });
        }
    };
    const handleEncryptedDownload = async () => {
        try {
            const response = await api.downloadClinicArchive();
            const url = window.URL.createObjectURL(new Blob([response.data]));
            const link = document.createElement('a');
            link.href = url;
            link.download = `dentix-clinic-${new Date().toISOString().split('T')[0]}.dentix`;
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.download_fail')) });
        }
    };
    const handleUpload = async (e) => {
        const file = e.target.files[0];
        e.target.value = '';
        if (!file) return;
        try {
            setRestoring(true);
            setRestorePreview(null);
            setRestoreOperation(null);
            const response = await api.previewClinicRestore(file);
            setRestorePreview(response.data);
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        } finally {
            setRestoring(false);
        }
    };
    const handleConfirmRestore = async (event) => {
        event.preventDefault();
        if (!restorePreview || !restorePassword) return;
        try {
            setRestoring(true);
            const response = await api.confirmClinicRestore({
                operation_id: restorePreview.operation_id,
                confirmation: restorePreview.confirmation,
                archive_digest: restorePreview.archive_digest,
                password: restorePassword,
            });
            setRestoreOperation(response.data);
            setRestorePreview(null);
            setMessage({ type: 'info', text: t('backup.restore_queued') });
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        } finally {
            setRestorePassword('');
            setRestoring(false);
        }
    };
    const refreshRestoreStatus = async () => {
        try {
            const response = await api.getClinicRestoreStatus(restoreOperation.operation_id);
            const operation = response.data;
            setRestoreOperation(operation);
            if (operation.status === 'completed') {
                setMessage({ type: 'success', text: t('backup.restore_completed') });
                loadUserInfo?.();
            } else if (['failed', 'expired'].includes(operation.status)) {
                setMessage({ type: 'error', text: t('backup.restore_failed_safe') });
            }
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        }
    };
    const handleDriveBackup = async () => {
        try {
            if (!backupRequestKey.current) backupRequestKey.current = globalThis.crypto.randomUUID();
            const response = await api.triggerManualBackup(backupRequestKey.current);
            setBackupOperation(response.data);
            setMessage({ type: 'info', text: t('backup.backup_queued') });
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.backup_failed')) });
        }
    };
    const refreshBackupOperation = async () => {
        try {
            const response = await api.getClinicRestoreStatus(backupOperation.operation_id);
            setBackupOperation(response.data);
            if (['completed', 'failed', 'expired'].includes(response.data.status)) backupRequestKey.current = null;
            if (response.data.status === 'completed') setMessage({ type: 'success', text: t('backup.backup_success') });
            if (response.data.status === 'failed') setMessage({ type: 'error', text: response.data.message || t('backup.backup_failed') });
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.backup_failed')) });
        }
    };
    const loadDriveBackups = async (pageToken = null) => {
        try {
            const response = await api.listDriveBackups(pageToken);
            setDriveBackups((previous) => pageToken ? [...previous, ...response.data.files] : response.data.files);
            setNextPage(response.data.next_page_token);
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.list_failed')) });
        }
    };
    const previewRemoteBackup = async (id) => {
        try {
            setRestoring(true);
            const response = await api.previewDriveBackup(id);
            setRestorePreview(response.data);
            setRestoreOperation(null);
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        } finally {
            setRestoring(false);
        }
    };
    const handlePurge = () => {
        setPurgeConfirmOpen(true);
    };
    const confirmPurge = async () => {
        try {
            await api.purgeDeletedPatients(currentUser.tenant_id);
            setMessage({ type: 'success', text: t('backup.danger_zone.purge_success') });
        } catch (err) {
            const msg = await extractErrorMessage(err, t('backup.purge_fail', 'فشل تنفيذ العملية'));
            setMessage({ type: 'error', text: msg });
        }
    };
    return (
        <div className="space-y-8">
            {/* Google Drive */}
            <div className="space-y-4">
                <h3 className="flex items-center gap-2 text-lg font-bold text-text-primary">
                    <Database size={20} className="shrink-0 text-primary" aria-hidden="true" />
                    {t('backup.cloud_title')}
                </h3>
                <div className={`rounded-card border p-5 sm:p-6 ${backupStatus.connected ? 'border-emerald-200 bg-emerald-50/70 dark:border-emerald-900/50 dark:bg-emerald-950/20' : 'border-border bg-surface-subtle/50'}`}>
                    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                        <div>
                            <p className="font-bold text-text-primary">{t('backup.status_label')}</p>
                            <p className={`text-sm ${backupStatus.connected ? 'text-emerald-600 dark:text-emerald-400' : 'text-text-secondary'}`}>
                                {backupStatus.loading ? t('backup.checking') : (backupStatus.connected ? t('backup.connected') : (backupStatus.connectionStatus === 'needs_reconnect' ? t('backup.needs_reconnect') : t('backup.disconnected')))}
                            </p>
                            {backupStatus.accountEmail && <p className="text-sm text-text-secondary" dir="ltr">{backupStatus.accountEmail}</p>}
                        </div>
                        {backupStatus.connected && (
                            <button
                                type="button"
                                onClick={async () => {
                                    try {
                                        await api.disconnectGoogleDrive();
                                        await refreshBackupStatus?.();
                                        setMessage({ type: 'success', text: t('backup.disconnect_done') });
                                    } catch (err) {
                                        setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.disconnect_failed')) });
                                    }
                                }}
                                className="rounded-control border border-border bg-surface px-4 py-2 font-bold text-text-primary transition-colors hover:bg-surface-hover"
                            >
                                {t('backup.disconnect_btn')}
                            </button>
                        )}
                        {!backupStatus.connected && !backupStatus.loading && (
                            <div className="flex flex-col items-end gap-1">
                                <button
                                    type="button"
                                    onClick={async () => {
                                        try {
                                            const res = await api.getGoogleAuthUrl();
                                            window.location.href = res.data.url;
                                        } catch (err) {
                                            setMessage({
                                                type: 'error',
                                                text: await extractErrorMessage(err, t('backup.connect_fail', 'فشل الاتصال')),
                                            });
                                        }
                                    }}
                                    disabled={backupStatus.google_configured === false}
                                    title={backupStatus.google_configured === false ? (backupStatus.google_unconfigured_reason || t('backup.google_not_configured')) : undefined}
                                    className={`rounded-control px-6 py-2 font-bold transition-colors ${
                                        backupStatus.google_configured === false
                                            ? 'cursor-not-allowed bg-surface-subtle text-text-muted border border-border opacity-70'
                                            : 'bg-primary-700 text-white hover:bg-primary-800'
                                    }`}
                                >
                                    {t('backup.connect_btn')}
                                </button>
                                {backupStatus.google_configured === false && (
                                    <span className="max-w-xs text-end text-xs font-medium text-amber-700 dark:text-amber-400">
                                        {backupStatus.google_unconfigured_reason || t('backup.google_not_configured', 'إعدادات ربط Google غير مكتملة')}
                                    </span>
                                )}
                            </div>
                        )}
                    </div>
                    <p className="mb-3 text-sm text-text-secondary">{t('backup.google_ownership')}</p>
                    <p className="mb-3 text-sm text-text-secondary">{t('backup.disconnect_explanation')}</p>
                    {backupStatus.connected && (
                        <div className="grid grid-cols-1 gap-4 border-t border-border pt-4 md:grid-cols-2">
                            <div>
                                <label htmlFor="auto-backup-freq" className="text-sm font-bold text-text-secondary">{t('backup.auto_backup_label')}</label>
                                {/* Automatic backups are NOT executed by the backend yet
                                    (HIGH-12); the control is disabled to avoid a false promise. */}
                                <select
                                    id="auto-backup-freq"
                                    defaultValue={currentUser?.tenant?.backup_frequency || 'off'}
                                    disabled
                                    title={t('backup.auto_not_available', 'النسخ الاحتياطي التلقائي غير متوفر حالياً')}
                                    className="mt-2 w-full cursor-not-allowed rounded-control border border-border bg-surface-subtle p-3 text-text-muted"
                                >
                                    <option value="off">{t('backup.off')}</option>
                                    <option value="daily">{t('backup.daily')}</option>
                                    <option value="weekly">{t('backup.weekly')}</option>
                                    <option value="monthly">{t('backup.monthly')}</option>
                                </select>
                                <p className="mt-1 text-xs text-text-muted">
                                    {t('backup.auto_not_available_hint', 'النسخ التلقائي غير متوفر بعد — استخدم زر النسخ اليدوي.')}
                                </p>
                            </div>
                            <div className="flex items-end">
                                <button
                                    type="button"
                                    onClick={handleDriveBackup}
                                    className="w-full rounded-control bg-primary-700 py-3 text-center font-bold text-white transition-colors hover:bg-primary-800"
                                >
                                    {t('backup.backup_now')}
                                </button>
                            </div>
                            {backupOperation && (
                                <div className="text-sm text-text-primary md:col-span-2" role="status">
                                    <span>{t('backup.operation_status')}: {t(`backup.operation_${backupOperation.status}`)}</span>
                                    <button type="button" onClick={refreshBackupOperation} className="ms-3 rounded-control border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-text-primary hover:bg-surface-hover">{t('backup.refresh_status')}</button>
                                </div>
                            )}
                            <div className="md:col-span-2">
                                <button type="button" onClick={() => loadDriveBackups()} className="rounded-control border border-border bg-surface px-3 py-2 text-sm font-semibold text-text-primary hover:bg-surface-hover">{t('backup.list_drive')}</button>
                                <ul className="space-y-1.5 text-sm text-text-secondary">
                                    {driveBackups.map((file) => (
                                        <li key={file.id} className="mt-2 flex flex-wrap items-center gap-2 tabular-nums">
                                            <span>{file.name} — {file.date} — {file.size}</span>
                                            <button type="button" disabled={restoring} onClick={() => previewRemoteBackup(file.id)} className="rounded-control border border-border bg-surface px-3 py-1 text-xs font-semibold text-text-primary hover:bg-surface-hover">{t('backup.preview_title')}</button>
                                        </li>
                                    ))}
                                </ul>
                                {nextPage && <button type="button" onClick={() => loadDriveBackups(nextPage)} className="mt-2 rounded-control border border-border bg-surface px-3 py-2 text-xs font-semibold text-text-primary hover:bg-surface-hover">{t('backup.more_files')}</button>}
                            </div>
                            {currentUser?.tenant?.last_backup_at && (
                                <p className="text-center text-xs tabular-nums text-text-secondary md:col-span-2">
                                    {t('backup.curr_backup')} {new Date(currentUser.tenant.last_backup_at + "Z").toLocaleString(dateLocale)}
                                </p>
                            )}
                        </div>
                    )}
                </div>
            </div>
            {/* Local Backup */}
            <div className="space-y-4 border-t border-border pt-6">
                <h3 className="flex items-center gap-2 text-lg font-bold text-text-primary">
                    <Upload size={20} className="shrink-0 text-amber-600 dark:text-amber-400" aria-hidden="true" />
                    {t('backup.local_title')}
                </h3>
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
                    <button
                        type="button"
                        onClick={handleEncryptedDownload}
                        disabled={backupStatus.archive_configured === false}
                        title={backupStatus.archive_configured === false ? (backupStatus.archive_unconfigured_reason || t('backup.archive_not_configured')) : undefined}
                        className={`flex flex-col items-center justify-center gap-3 rounded-card border border-dashed p-5 transition-colors ${
                            backupStatus.archive_configured === false
                                ? 'cursor-not-allowed border-border bg-surface-subtle/50 text-text-muted opacity-60'
                                : 'border-primary/40 bg-primary/5 text-primary hover:bg-primary/10'
                        }`}
                    >
                        <Download className={backupStatus.archive_configured === false ? 'text-text-muted' : 'text-primary'} size={28} aria-hidden="true" />
                        <span className="font-bold">{t('backup.encrypted_download')}</span>
                        {backupStatus.archive_configured === false && (
                            <span className="text-center text-xs font-medium text-amber-700 dark:text-amber-400">
                                {backupStatus.archive_unconfigured_reason || t('backup.archive_not_configured', 'إعدادات النسخ غير مكتملة')}
                            </span>
                        )}
                    </button>
                    <button type="button" onClick={handleDownload} className="flex flex-col items-center justify-center gap-3 rounded-card border border-dashed border-border bg-surface-subtle/40 p-5 text-text-primary transition-colors hover:bg-surface-hover">
                        <Download className="text-text-secondary" size={28} aria-hidden="true" />
                        <span className="font-bold text-text-primary">{t('backup.download_btn')} (.json)</span>
                    </button>
                    <button
                        type="button"
                        onClick={handleExportXlsx}
                        disabled={exportingXlsx}
                        data-testid="export-excel-button"
                        className="flex flex-col items-center justify-center gap-3 rounded-card border border-dashed border-emerald-300 bg-emerald-50/60 p-5 text-emerald-700 transition-colors hover:bg-emerald-100/60 disabled:opacity-50 dark:border-emerald-800/60 dark:bg-emerald-950/20 dark:text-emerald-300 dark:hover:bg-emerald-950/40"
                    >
                        {exportingXlsx ? (
                            <div className="h-7 w-7 animate-spin rounded-full border-4 border-emerald-500 border-t-transparent" />
                        ) : (
                            <FileSpreadsheet className="text-emerald-600 dark:text-emerald-400" size={28} aria-hidden="true" />
                        )}
                        <span className="font-bold">{t('backup.export_excel_btn')} (.xlsx)</span>
                    </button>
                    <div className="relative">
                        <input type="file" accept=".json,.dentix" onChange={handleUpload} aria-label={t('backup.restore_btn')} disabled={restoring} className="absolute inset-0 z-10 h-full w-full cursor-pointer opacity-0" />
                        <div className="flex h-full flex-col items-center justify-center gap-3 rounded-card border border-dashed border-amber-300 bg-amber-50/60 p-5 text-amber-800 transition-colors dark:border-amber-800/60 dark:bg-amber-950/20 dark:text-amber-300">
                            {restoring ? <div className="h-7 w-7 animate-spin rounded-full border-4 border-amber-500 border-t-transparent" /> : <Upload className="text-amber-600 dark:text-amber-400" size={28} aria-hidden="true" />}
                            <span className="font-bold">{t('backup.restore_btn')} (.dentix / .json)</span>
                        </div>
                    </div>
                </div>
                {restorePreview && (
                    <form onSubmit={handleConfirmRestore} className="space-y-3 rounded-card border border-amber-300 bg-amber-50/80 p-4 text-text-primary dark:border-amber-800/60 dark:bg-amber-950/25" aria-label={t('backup.preview_title')}>
                        <h4 className="font-bold">{t('backup.preview_title')}</h4>
                        <p className="text-sm text-text-secondary">{t('backup.restore_explanation')}</p>
                        <p className="text-sm tabular-nums">{t('backup.preview_date')}: {restorePreview.backup_date}</p>
                        <p className="text-sm tabular-nums">{t('backup.preview_counts')}: {Object.values(restorePreview.counts || {}).reduce((sum, count) => sum + count, 0)}</p>
                        {restorePreview.attachment_availability && <p className="text-sm tabular-nums">{t('backup.attachments_missing')}: {restorePreview.attachment_availability.missing} · {t('backup.attachments_unverified')}: {restorePreview.attachment_availability.unverified}</p>}
                        <ul className="grid grid-cols-1 gap-1 text-sm tabular-nums sm:grid-cols-2" aria-label={t('backup.preview_counts')}>
                            {Object.entries(restorePreview.counts || {}).filter(([, count]) => count > 0).map(([section, count]) => <li key={section}>{t(`backup.sections.${section}`, section)}: {count}</li>)}
                        </ul>
                        {restorePreview.staff_mapping?.length > 0 && <div><p className="font-bold">{t('backup.staff_mapping')}</p><ul className="text-sm">{restorePreview.staff_mapping.map((staff) => <li key={staff.existing_user_id}>{staff.name}</li>)}</ul></div>}
                        {restorePreview.legacy_unverified && <p className="font-bold">{t('backup.legacy_unverified')}</p>}
                        {restorePreview.missing_sections?.length > 0 && <p className="text-sm">{t('backup.missing_sections')}: {restorePreview.missing_sections.map((section) => t(`backup.sections.${section}`, section)).join('، ')}</p>}
                        <label className="block text-sm font-bold text-text-primary">{t('backup.confirm_password')}<input required type="password" autoComplete="current-password" value={restorePassword} onChange={(event) => setRestorePassword(event.target.value)} className="mt-1 block w-full rounded-control border border-border bg-surface p-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20" /></label>
                        <p className="text-sm text-text-secondary">{t('backup.confirm_password_hint')}</p>
                        <div className="flex flex-wrap gap-2 pt-1">
                            <button type="submit" disabled={restoring || !restorePassword} className="rounded-control bg-amber-700 px-4 py-2 text-sm font-bold text-white transition-colors hover:bg-amber-800 disabled:opacity-50">{t('backup.confirm_restore')}</button>
                            <button type="button" onClick={() => { setRestorePreview(null); setRestorePassword(''); }} className="rounded-control border border-border bg-surface px-4 py-2 text-sm font-semibold text-text-primary hover:bg-surface-hover">{t('backup.cancel_restore')}</button>
                        </div>
                    </form>
                )}
                {restoreOperation && <div className="rounded-card border border-border bg-surface p-4 text-text-primary" role="status">
                    <p>{t('backup.operation_status')}: {t(`backup.operation_${restoreOperation.status}`)}</p>
                    <button type="button" onClick={refreshRestoreStatus} className="mt-2 rounded-control border border-border bg-surface-subtle px-4 py-2 text-sm font-semibold text-text-primary hover:bg-surface-hover">{t('backup.refresh_status')}</button>
                </div>}
            </div>
            {/* Danger Zone */}
            <div className="space-y-4 border-t border-rose-200 pt-6 dark:border-rose-900/40">
                <h3 className="flex items-center gap-2 text-lg font-bold text-rose-600 dark:text-rose-400">
                    <AlertTriangle size={20} className="shrink-0" aria-hidden="true" />
                    {t('backup.danger_zone.title')}
                </h3>
                <div className="flex flex-col items-center justify-between gap-4 rounded-card border border-rose-200 bg-rose-50/70 p-5 md:flex-row dark:border-rose-900/50 dark:bg-rose-950/20">
                    <div>
                        <h4 className="font-bold text-rose-700 dark:text-rose-300">{t('backup.danger_zone.purge_patients')}</h4>
                        <p className="mt-1 text-sm text-rose-700/80 dark:text-rose-300/80">{t('backup.danger_zone.purge_desc')}</p>
                    </div>
                    <button
                        type="button"
                        onClick={handlePurge}
                        className="whitespace-nowrap rounded-control bg-rose-600 px-6 py-2 font-bold text-white transition-colors hover:bg-rose-700"
                    >
                        {t('common.delete')}
                    </button>
                </div>
            </div>
            <ConfirmDialog
                isOpen={purgeConfirmOpen}
                onClose={() => setPurgeConfirmOpen(false)}
                onConfirm={confirmPurge}
                title={t('backup.danger_zone.title')}
                message={t('backup.danger_zone.purge_confirm')}
                confirmText={t('common.delete')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="danger"
            />
        </div>
    );
};
export default BackupSettings;

