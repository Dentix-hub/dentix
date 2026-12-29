import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Database, Upload, Download, AlertTriangle, FileSpreadsheet } from 'lucide-react';
import * as api from '@/api';
import { ConfirmDialog, Modal } from '@/shared/ui';
import { queryClient } from '@/lib/queryClient';

const MAX_RESTORE_START_NUMBER = 2147483647;

const normalizeRestoreStartDigits = (value = '') =>
    String(value ?? '').replace(/[٠-٩۰-۹]/g, (ch) => {
        const code = ch.charCodeAt(0);
        if (code >= 0x0660 && code <= 0x0669) return String(code - 0x0660);
        if (code >= 0x06f0 && code <= 0x06f9) return String(code - 0x06f0);
        return ch;
    });

const parseRestoreStartNumber = (rawValue) => {
    const raw = String(rawValue ?? '').trim();
    if (!raw) return { value: null, invalid: false };
    const normalized = normalizeRestoreStartDigits(raw);
    if (!/^\d+$/.test(normalized)) return { value: null, invalid: true };
    const parsed = Number.parseInt(normalized, 10);
    if (!Number.isSafeInteger(parsed) || parsed < 1 || parsed > MAX_RESTORE_START_NUMBER) {
        return { value: null, invalid: true };
    }
    return { value: parsed, invalid: false };
};

const resolveAcceptedRestoreStarts = (previewData, requestedStarts) => {
    if (!previewData || typeof previewData !== 'object') {
        return null;
    }
    const hasExplicitFileField = Object.prototype.hasOwnProperty.call(previewData, 'explicit_file_floor');
    const hasExplicitReceiptField = Object.prototype.hasOwnProperty.call(previewData, 'explicit_receipt_floor');
    const serverFileStart = hasExplicitFileField ? previewData.explicit_file_floor : null;
    const serverReceiptStart = hasExplicitReceiptField ? previewData.explicit_receipt_floor : null;

    if (requestedStarts.fileStart !== null && (!hasExplicitFileField || serverFileStart !== requestedStarts.fileStart)) {
        return null;
    }
    if (requestedStarts.receiptStart !== null && (!hasExplicitReceiptField || serverReceiptStart !== requestedStarts.receiptStart)) {
        return null;
    }
    if (requestedStarts.fileStart === null && serverFileStart !== null) {
        return null;
    }
    if (requestedStarts.receiptStart === null && serverReceiptStart !== null) {
        return null;
    }
    return {
        fileStart: serverFileStart,
        receiptStart: serverReceiptStart,
    };
};

const BackupSettings = ({ backupStatus, currentUser, setMessage, loadUserInfo, refreshBackupStatus }) => {
    const { t, i18n } = useTranslation();
    const dateLocale = i18n?.language?.startsWith('ar') ? 'ar-EG' : 'en-US';
    const [restoring, setRestoring] = useState(false);
    const [exportingXlsx, setExportingXlsx] = useState(false);
    const [restorePreview, setRestorePreview] = useState(null);
    const [restorePassword, setRestorePassword] = useState('');
    const [restoreFileStart, setRestoreFileStart] = useState('');
    const [restoreReceiptStart, setRestoreReceiptStart] = useState('');
    const [restoreRequestedStarts, setRestoreRequestedStarts] = useState(null);
    const [restoreOperation, setRestoreOperation] = useState(null);
    const [restoreSummary, setRestoreSummary] = useState(null);
    const restoreFinalized = useRef(false);
    const restorePreviewRequestId = useRef(0);
    const restorePreviewRequestActive = useRef(false);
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

        return detail || fallbackText;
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
                // Prefer the RFC 5987 encoded name, then the plain quoted form.
                const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
                if (utf8Match && utf8Match[1]) {
                    try {
                        filename = decodeURIComponent(utf8Match[1].trim());
                    } catch {
                        filename = utf8Match[1].trim();
                    }
                }
                if (!filename) {
                    const match = disposition.match(/filename="([^"]+)"|filename=([^;]+)/i);
                    const candidate = match && (match[1] || match[2]);
                    if (candidate) filename = candidate.trim();
                }
            }
            if (!filename) {
                const clinicName = currentUser?.tenant?.name || 'clinic';
                const slug = clinicName.toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^_+|_+$/g, '') || 'clinic';
                const today = new Date().toISOString().split('T')[0];
                filename = `dentix-clinic-backup-${slug}-${today}.xlsx`;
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
    const handleRestoreStartChange = (setter) => (event) => {
        setter(event.target.value);
        restorePreviewRequestId.current += 1;
        if (restorePreviewRequestActive.current) {
            restorePreviewRequestActive.current = false;
            setRestoring(false);
        }
        setRestorePreview(null);
        setRestorePassword('');
        setRestoreRequestedStarts(null);
    };
    const closeRestorePreview = () => {
        restorePreviewRequestId.current += 1;
        if (restorePreviewRequestActive.current) {
            restorePreviewRequestActive.current = false;
            setRestoring(false);
        }
        setRestorePreview(null);
        setRestorePassword('');
        setRestoreRequestedStarts(null);
    };
    useEffect(() => () => {
        restorePreviewRequestId.current += 1;
    }, []);
    const runRestorePreview = async (requestPreview) => {
        const currentFileStart = parseRestoreStartNumber(restoreFileStart);
        const currentReceiptStart = parseRestoreStartNumber(restoreReceiptStart);
        if (currentFileStart.invalid || currentReceiptStart.invalid) {
            closeRestorePreview();
            setMessage({ type: 'error', text: t('backup.restore_start_number_invalid') });
            return;
        }
        const requestedStarts = {
            fileStart: currentFileStart.value,
            receiptStart: currentReceiptStart.value,
        };
        const startParams = {};
        if (requestedStarts.fileStart !== null) startParams.explicit_file_floor = requestedStarts.fileStart;
        if (requestedStarts.receiptStart !== null) startParams.explicit_receipt_floor = requestedStarts.receiptStart;
        const requestId = ++restorePreviewRequestId.current;
        restorePreviewRequestActive.current = true;
        try {
            setRestoring(true);
            setRestorePreview(null);
            setRestorePassword('');
            setRestoreRequestedStarts(null);
            setRestoreOperation(null);
            setRestoreSummary(null);
            restoreFinalized.current = false;
            const response = await requestPreview(startParams);
            if (requestId !== restorePreviewRequestId.current) return;
            const acceptedStarts = resolveAcceptedRestoreStarts(response?.data, requestedStarts);
            if (!acceptedStarts) {
                setRestorePreview(null);
                setRestorePassword('');
                setRestoreRequestedStarts(null);
                setMessage({ type: 'error', text: t('backup.restore_start_numbers_mismatch') });
                return;
            }
            setRestorePreview(response.data);
            setRestoreRequestedStarts(acceptedStarts);
        } catch (err) {
            if (requestId !== restorePreviewRequestId.current) return;
            setRestorePreview(null);
            setRestorePassword('');
            setRestoreRequestedStarts(null);
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        } finally {
            if (requestId === restorePreviewRequestId.current) {
                restorePreviewRequestActive.current = false;
                setRestoring(false);
            }
        }
    };
    const handleUpload = async (e) => {
        const file = e.target.files[0];
        e.target.value = '';
        if (!file) return;
        await runRestorePreview((startParams) =>
            Object.keys(startParams).length > 0
                ? api.previewClinicRestore(file, startParams)
                : api.previewClinicRestore(file)
        );
    };
    const handleConfirmRestore = async (event) => {
        event.preventDefault();
        if (!restorePreview || !restorePassword) return;
        const previewCounts = restorePreview.counts || {};
        try {
            setRestoring(true);
            restoreFinalized.current = false;
            const response = await api.confirmClinicRestore({
                operation_id: restorePreview.operation_id,
                confirmation: restorePreview.confirmation,
                archive_digest: restorePreview.archive_digest,
                password: restorePassword,
            });
            setRestoreOperation(response.data);
            setRestoreSummary({
                status: response.data?.status || 'confirmed',
                counts: previewCounts,
                total: Object.values(previewCounts).reduce((sum, count) => sum + (Number(count) || 0), 0),
            });
            setRestorePreview(null);
            setRestoreRequestedStarts(null);
            setMessage({ type: 'info', text: t('backup.restore_queued') });
        } catch (err) {
            setMessage({ type: 'error', text: await extractErrorMessage(err, t('backup.restore_fail')) });
        } finally {
            setRestorePassword('');
            setRestoring(false);
        }
    };

    // Poll the restore operation every 2 seconds until it reaches a terminal state.
    useEffect(() => {
        const operationId = restoreOperation?.operation_id;
        const status = restoreOperation?.status;
        if (!operationId || restoreFinalized.current || ['completed', 'failed', 'expired'].includes(status)) {
            return undefined;
        }
        const poll = async () => {
            try {
                const response = await api.getClinicRestoreStatus(operationId);
                const operation = response.data;
                setRestoreOperation(operation);
                if (restoreFinalized.current) return;
                if (operation.status === 'completed') {
                    restoreFinalized.current = true;
                    setRestoreSummary((previous) => ({
                        ...previous,
                        status: 'completed',
                        counts: operation.counts || previous?.counts || {},
                    }));
                    setMessage({ type: 'success', text: t('backup.restore_completed') });
                    queryClient.clear();
                    loadUserInfo?.();
                    refreshBackupStatus?.();
                } else if (['failed', 'expired'].includes(operation.status)) {
                    restoreFinalized.current = true;
                    setRestoreSummary((previous) => ({ ...previous, status: operation.status }));
                    setMessage({ type: 'error', text: operation.message || t('backup.restore_failed_safe') });
                }
            } catch {
                setMessage({ type: 'error', text: t('backup.restore_fail') });
            }
        };
        const interval = window.setInterval(() => { void poll(); }, 2000);
        return () => window.clearInterval(interval);
    }, [restoreOperation?.operation_id, restoreOperation?.status, loadUserInfo, refreshBackupStatus, setMessage, t]);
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
        await runRestorePreview((startParams) =>
            Object.keys(startParams).length > 0
                ? api.previewDriveBackup(id, startParams)
                : api.previewDriveBackup(id)
        );
    };
    const parsedFileStart = parseRestoreStartNumber(restoreFileStart);
    const parsedReceiptStart = parseRestoreStartNumber(restoreReceiptStart);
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
                                            <button type="button" disabled={restoring || backupStatus?.archive_configured === false} onClick={() => previewRemoteBackup(file.id)} className="rounded-control border border-border bg-surface px-3 py-1 text-xs font-semibold text-text-primary hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-60">{t('backup.preview_title')}</button>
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
            {/* Shared Restore Start Numbers */}
            <div className="space-y-4 border-t border-border pt-6" data-testid="restore-start-numbers-section">
                <div className="space-y-3 rounded-card border border-border bg-surface-subtle/40 p-4">
                    <div>
                        <p className="text-sm font-bold text-text-primary">{t('backup.restore_start_numbers_title')}</p>
                        <p className="mt-1 text-xs text-text-secondary">{t('backup.restore_start_numbers_hint')}</p>
                    </div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <div>
                            <label htmlFor="restore-patient-file-start" className="block text-sm font-semibold text-text-primary">
                                {t('backup.patient_file_start_label')}
                            </label>
                            <input
                                id="restore-patient-file-start"
                                data-testid="restore-patient-file-start-input"
                                type="text"
                                inputMode="numeric"
                                autoComplete="off"
                                value={restoreFileStart}
                                onChange={handleRestoreStartChange(setRestoreFileStart)}
                                disabled={backupStatus?.archive_configured === false}
                                aria-invalid={parsedFileStart.invalid || undefined}
                                placeholder={t('backup.restore_start_number_placeholder')}
                                className="mt-1 block w-full rounded-control border border-border bg-surface p-2 text-sm tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60"
                            />
                            {parsedFileStart.invalid && (
                                <p className="mt-1 text-xs font-medium text-rose-600 dark:text-rose-400" role="alert">
                                    {t('backup.restore_start_number_invalid')}
                                </p>
                            )}
                        </div>
                        <div>
                            <label htmlFor="restore-payment-receipt-start" className="block text-sm font-semibold text-text-primary">
                                {t('backup.payment_receipt_start_label')}
                            </label>
                            <input
                                id="restore-payment-receipt-start"
                                data-testid="restore-payment-receipt-start-input"
                                type="text"
                                inputMode="numeric"
                                autoComplete="off"
                                value={restoreReceiptStart}
                                onChange={handleRestoreStartChange(setRestoreReceiptStart)}
                                disabled={backupStatus?.archive_configured === false}
                                aria-invalid={parsedReceiptStart.invalid || undefined}
                                placeholder={t('backup.restore_start_number_placeholder')}
                                className="mt-1 block w-full rounded-control border border-border bg-surface p-2 text-sm tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60"
                            />
                            {parsedReceiptStart.invalid && (
                                <p className="mt-1 text-xs font-medium text-rose-600 dark:text-rose-400" role="alert">
                                    {t('backup.restore_start_number_invalid')}
                                </p>
                            )}
                        </div>
                    </div>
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
                        <input
                            type="file"
                            accept=".json,.dentix"
                            onChange={handleUpload}
                            aria-label={t('backup.restore_btn')}
                            disabled={restoring || backupStatus?.archive_configured === false}
                            className="absolute inset-0 z-10 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
                        />
                        <div className={`flex h-full flex-col items-center justify-center gap-3 rounded-card border border-dashed p-5 transition-colors ${
                            backupStatus?.archive_configured === false
                                ? 'cursor-not-allowed border-border bg-surface-subtle/50 text-text-muted opacity-60'
                                : 'border-amber-300 bg-amber-50/60 text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/20 dark:text-amber-300'
                        }`}>
                            {restoring ? <div className="h-7 w-7 animate-spin rounded-full border-4 border-amber-500 border-t-transparent" /> : <Upload className={backupStatus?.archive_configured === false ? 'text-text-muted' : 'text-amber-600 dark:text-amber-400'} size={28} aria-hidden="true" />}
                            <span className="font-bold">{t('backup.restore_btn')} (.dentix / .json)</span>
                            {backupStatus?.archive_configured === false && (
                                <span className="text-center text-xs font-medium text-amber-700 dark:text-amber-400">
                                    {backupStatus.archive_unconfigured_reason || t('backup.archive_not_configured')}
                                </span>
                            )}
                        </div>
                    </div>
                </div>
                {restoreOperation && (
                    <div className="space-y-3 rounded-card border border-border bg-surface p-4 text-text-primary" role="status">
                        <p className="font-bold">{t('backup.operation_status')}: {t(`backup.operation_${restoreOperation.status}`, restoreOperation.status)}</p>
                        {!['completed', 'failed', 'expired'].includes(restoreOperation.status) && (
                            <div className="space-y-2">
                                <div
                                    className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle"
                                    role="progressbar"
                                    aria-valuetext={t('backup.restore_in_progress')}
                                >
                                    <div className="h-full w-1/2 animate-pulse rounded-full bg-amber-600" />
                                </div>
                                <p className="text-xs text-text-secondary">{t('backup.restore_in_progress')} {t('backup.restore_auto_polling')}</p>
                            </div>
                        )}
                        {restoreSummary?.status === 'completed' && (
                            <div className="space-y-2 rounded-control border border-emerald-200 bg-emerald-50/70 p-3 text-emerald-800 dark:border-emerald-900/50 dark:bg-emerald-950/20 dark:text-emerald-300">
                                <p className="font-bold">{t('backup.restore_completed_summary', { total: Object.values(restoreSummary.counts || {}).reduce((sum, count) => sum + (Number(count) || 0), 0) })}</p>
                                {Object.entries(restoreSummary.counts || {}).filter(([, count]) => count > 0).length > 0 && (
                                    <>
                                        <p className="text-sm font-semibold">{t('backup.restore_counts_title')}</p>
                                        <ul className="grid grid-cols-1 gap-1 text-sm tabular-nums sm:grid-cols-2">
                                            {Object.entries(restoreSummary.counts).filter(([, count]) => count > 0).map(([section, count]) => (
                                                <li key={section}>{t(`backup.sections.${section}`, section)}: {count}</li>
                                            ))}
                                        </ul>
                                    </>
                                )}
                            </div>
                        )}
                        {['failed', 'expired'].includes(restoreSummary?.status) && (
                            <div className="rounded-control border border-rose-200 bg-rose-50/70 p-3 text-sm font-semibold text-rose-800 dark:border-rose-900/50 dark:bg-rose-950/20 dark:text-rose-300" role="alert">
                                {restoreOperation.message || t('backup.restore_failed_safe')}
                            </div>
                        )}
                    </div>
                )}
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
            <Modal
                isOpen={Boolean(restorePreview)}
                onClose={closeRestorePreview}
                title={t('backup.preview_title')}
                size="lg"
            >
                {restorePreview && (
                    <form onSubmit={handleConfirmRestore} className="space-y-4 text-text-primary">
                        <div className="rounded-control border border-rose-200 bg-rose-50/80 p-3 text-sm font-semibold text-rose-800 dark:border-rose-900/50 dark:bg-rose-950/25 dark:text-rose-300" role="alert">
                            {t('backup.restore_warning')}
                        </div>
                        <p className="text-sm text-text-secondary">{t('backup.restore_explanation')}</p>
                        <p className="text-sm tabular-nums">{t('backup.preview_date')}: {restorePreview.backup_date}</p>
                        <p className="text-sm font-semibold tabular-nums">{t('backup.preview_counts')}: {Object.values(restorePreview.counts || {}).reduce((sum, count) => sum + (Number(count) || 0), 0)}</p>
                        {restorePreview.attachment_availability && <p className="text-sm tabular-nums">{t('backup.attachments_missing')}: {restorePreview.attachment_availability.missing} · {t('backup.attachments_unverified')}: {restorePreview.attachment_availability.unverified}</p>}
                        <ul className="grid grid-cols-1 gap-1 rounded-control border border-border bg-surface-subtle/50 p-3 text-sm tabular-nums sm:grid-cols-2" aria-label={t('backup.preview_counts')}>
                            {Object.entries(restorePreview.counts || {}).filter(([, count]) => count > 0).map(([section, count]) => <li key={section}>{t(`backup.sections.${section}`, section)}: {count}</li>)}
                        </ul>
                        {restoreRequestedStarts && (restoreRequestedStarts.fileStart !== null || restoreRequestedStarts.receiptStart !== null) && (
                            <div className="space-y-1.5 rounded-control border border-amber-200 bg-amber-50/70 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/20 dark:text-amber-200">
                                <p className="font-bold">{t('backup.restore_requested_starts_title')}</p>
                                {restoreRequestedStarts.fileStart !== null && (
                                    <p data-testid="restore-requested-file-start" className="tabular-nums">
                                        {t('backup.patient_file_start_label')}: <span className="font-bold">{restoreRequestedStarts.fileStart}</span>
                                    </p>
                                )}
                                {restoreRequestedStarts.receiptStart !== null && (
                                    <p data-testid="restore-requested-receipt-start" className="tabular-nums">
                                        {t('backup.payment_receipt_start_label')}: <span className="font-bold">{restoreRequestedStarts.receiptStart}</span>
                                    </p>
                                )}
                                <p className="text-xs text-amber-800 dark:text-amber-300">{t('backup.restore_next_may_be_higher')}</p>
                            </div>
                        )}
                        {restorePreview.staff_mapping?.length > 0 && <div><p className="font-bold">{t('backup.staff_mapping')}</p><ul className="text-sm">{restorePreview.staff_mapping.map((staff) => <li key={staff.existing_user_id}>{staff.name}</li>)}</ul></div>}
                        {restorePreview.legacy_unverified && <p className="font-bold text-amber-700 dark:text-amber-400">{t('backup.legacy_unverified')}</p>}
                        {restorePreview.missing_sections?.length > 0 && <p className="text-sm">{t('backup.missing_sections')}: {restorePreview.missing_sections.map((section) => t(`backup.sections.${section}`, section)).join('، ')}</p>}
                        <label className="block text-sm font-bold text-text-primary">
                            {t('backup.confirm_password')}
                            <input
                                required
                                type="password"
                                autoComplete="current-password"
                                value={restorePassword}
                                onChange={(event) => setRestorePassword(event.target.value)}
                                className="mt-1 block w-full rounded-control border border-border bg-surface p-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </label>
                        <p className="text-sm text-text-secondary">{t('backup.confirm_password_hint')}</p>
                        <div className="flex flex-wrap gap-2 pt-1">
                            <button type="submit" disabled={restoring || !restorePassword} className="rounded-control bg-amber-700 px-4 py-2 text-sm font-bold text-white transition-colors hover:bg-amber-800 disabled:opacity-50">{t('backup.confirm_restore')}</button>
                            <button type="button" onClick={closeRestorePreview} className="rounded-control border border-border bg-surface px-4 py-2 text-sm font-semibold text-text-primary hover:bg-surface-hover">{t('backup.cancel_restore')}</button>
                        </div>
                    </form>
                )}
            </Modal>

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

