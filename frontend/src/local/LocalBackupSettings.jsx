import { useCallback, useEffect, useState } from 'react';
import { Check, Copy, Download, FolderOpen, HardDrive, History, KeyRound, Printer, RefreshCw, ShieldCheck, Upload } from 'lucide-react';
import { api } from '@/api';

export default function LocalBackupSettings({ setMessage }) {
    const [status, setStatus] = useState(null);
    const [secondaryDir, setSecondaryDir] = useState('');
    const [scheduleTime, setScheduleTime] = useState('02:00');
    const [runningBackup, setRunningBackup] = useState(false);
    const [savingSettings, setSavingSettings] = useState(false);

    // Recovery Sheet state (loaded lazily on demand)
    const [recoveryOpen, setRecoveryOpen] = useState(false);
    const [recoveryInfo, setRecoveryInfo] = useState(null);
    const [recoveryLoading, setRecoveryLoading] = useState(false);
    const [copiedRecoveryKey, setCopiedRecoveryKey] = useState(false);

    // Staged restore wizard state
    const [restoreFile, setRestoreFile] = useState(null);
    const [recoveryKey, setRecoveryKey] = useState('');
    const [preview, setPreview] = useState(null);
    const [password, setPassword] = useState('');
    const [confirmText, setConfirmText] = useState('');
    const [staging, setStaging] = useState(false);
    const [stagedResult, setStagedResult] = useState(null);

    // Cloud -> Local .dmig migration import state
    const [migFile, setMigFile] = useState(null);
    const [migTransferKey, setMigTransferKey] = useState('');
    const [migPreview, setMigPreview] = useState(null);
    const [migPassword, setMigPassword] = useState('');
    const [migConfirmText, setMigConfirmText] = useState('');
    const [migPreserveAdmin, setMigPreserveAdmin] = useState(true);
    const [migBusy, setMigBusy] = useState(false);
    const [migError, setMigError] = useState('');
    const [migResult, setMigResult] = useState(null);

    const loadStatus = useCallback(async () => {
        try {
            const res = await api.get('/api/v1/local/backups/status');
            const data = res.data?.data ?? res.data;
            setStatus(data);
            setSecondaryDir(data?.offdisk?.secondary_dir || '');
            setScheduleTime(data?.schedule_time || '02:00');
        } catch (err) {
            setMessage?.({
                type: 'error',
                text: err?.response?.data?.detail || 'تعذر تحميل حالة النسخ الاحتياطي المحلي',
            });
        }
    }, [setMessage]);

    useEffect(() => {
        loadStatus();
    }, [loadStatus]);

    const handleRunNow = async () => {
        setRunningBackup(true);
        try {
            const res = await api.post('/api/v1/local/backups/run');
            setMessage?.({ type: 'success', text: res.data?.message || 'تم إنشاء النسخة الاحتياطية المشفرة' });
            await loadStatus();
        } catch (err) {
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'فشل إنشاء النسخة الاحتياطية' });
        } finally {
            setRunningBackup(false);
        }
    };

    const handleSaveSettings = async (e) => {
        e.preventDefault();
        setSavingSettings(true);
        try {
            const res = await api.put('/api/v1/local/backups/settings', {
                secondary_dir: secondaryDir,
                schedule_time: scheduleTime,
            });
            setMessage?.({ type: 'success', text: res.data?.message || 'تم حفظ الإعدادات' });
            await loadStatus();
        } catch (err) {
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'فشل حفظ إعدادات النسخ الاحتياطي' });
        } finally {
            setSavingSettings(false);
        }
    };

    const handlePreviewRestore = async (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (!file) return;
        setRestoreFile(file);
        setPreview(null);
        setStagedResult(null);
        setStaging(true);
        try {
            const formData = new FormData();
            formData.append('file', file);
            if (recoveryKey.trim()) {
                formData.append('recovery_key', recoveryKey.trim());
            }
            const res = await api.post('/api/v1/local/backups/restore/preview', formData, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setPreview(res.data?.data ?? res.data);
        } catch (err) {
            setRestoreFile(null);
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'تعذر التحقق من ملف النسخة الاحتياطية' });
        } finally {
            setStaging(false);
        }
    };

    const handleStageRestore = async (e) => {
        e.preventDefault();
        if (!restoreFile) return;
        setStaging(true);
        try {
            const formData = new FormData();
            formData.append('file', restoreFile);
            formData.append('password', password);
            formData.append('confirm_text', confirmText);
            if (recoveryKey.trim()) {
                formData.append('recovery_key', recoveryKey.trim());
            }
            const res = await api.post('/api/v1/local/backups/restore/stage', formData, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setStagedResult(res.data?.data ?? res.data);
            setPassword('');
            setConfirmText('');
            setMessage?.({ type: 'success', text: res.data?.message || 'تم تجهيز الاستعادة' });
            await loadStatus();
        } catch (err) {
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'فشل تجهيز الاستعادة' });
        } finally {
            setStaging(false);
        }
    };

    const handleDownloadBundle = async () => {
        try {
            const res = await api.get('/api/v1/local/support/bundle', { responseType: 'blob' });
            const url = window.URL.createObjectURL(new Blob([res.data]));
            const link = document.createElement('a');
            link.href = url;
            link.setAttribute('download', `dentix-support-${new Date().toISOString().slice(0, 10)}.zip`);
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'تعذر تصدير حزمة الدعم الفني' });
        }
    };

    const handleToggleRecoverySheet = async () => {
        if (recoveryOpen) {
            setRecoveryOpen(false);
            return;
        }
        setRecoveryOpen(true);
        if (recoveryInfo) return;
        setRecoveryLoading(true);
        try {
            const res = await api.get('/api/v1/local/backups/recovery-sheet');
            setRecoveryInfo(res.data?.data ?? res.data);
        } catch (err) {
            setRecoveryOpen(false);
            setMessage?.({ type: 'error', text: err?.response?.data?.detail || 'تعذر تحميل مفتاح الاسترداد' });
        } finally {
            setRecoveryLoading(false);
        }
    };

    const handleCopyRecoveryKey = async () => {
        if (!recoveryInfo?.backup_encryption_key) return;
        await navigator.clipboard?.writeText(recoveryInfo.backup_encryption_key);
        setCopiedRecoveryKey(true);
        setTimeout(() => setCopiedRecoveryKey(false), 2000);
    };

    const handleMigrationPreview = async (e) => {
        e.preventDefault();
        if (!migFile || !migTransferKey.trim()) return;
        setMigBusy(true);
        setMigError('');
        setMigPreview(null);
        setMigResult(null);
        try {
            const fd = new FormData();
            fd.append('file', migFile);
            fd.append('transfer_key', migTransferKey.trim());
            const res = await api.post('/api/v1/local/migrations/preview', fd, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setMigPreview(res.data?.data ?? res.data);
        } catch (err) {
            const detail = err?.response?.data?.detail || 'فشل فحص ملف النقل (.dmig)';
            setMigError(detail);
            setMessage?.({ type: 'error', text: detail });
        } finally {
            setMigBusy(false);
        }
    };

    const handleMigrationImport = async (e) => {
        e.preventDefault();
        if (!migFile || !migTransferKey.trim() || !migPassword || !migConfirmText.trim()) return;
        setMigBusy(true);
        setMigError('');
        try {
            const fd = new FormData();
            fd.append('file', migFile);
            fd.append('transfer_key', migTransferKey.trim());
            fd.append('password', migPassword);
            fd.append('confirm_text', migConfirmText.trim());
            fd.append('preserve_local_admin', migPreserveAdmin ? 'true' : 'false');
            const res = await api.post('/api/v1/local/migrations/import', fd, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setMigResult(res.data?.data ?? res.data);
            setMigPreview(null);
            setMigPassword('');
            setMigConfirmText('');
            setMessage?.({
                type: 'success',
                text: res.data?.message || 'تم استيراد بيانات العيادة بنجاح',
            });
        } catch (err) {
            const detail = err?.response?.data?.detail || 'فشل استيراد ملف النقل (.dmig)';
            setMigError(detail);
            setMessage?.({ type: 'error', text: detail });
        } finally {
            setMigBusy(false);
        }
    };

    return (
        <div dir="rtl" className="space-y-6 rounded-2xl border border-sky-200 bg-sky-50/40 p-6 dark:border-sky-900/40 dark:bg-slate-900/50">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                    <div className="rounded-xl bg-sky-100 p-2 text-sky-700"><HardDrive size={20} /></div>
                    <div>
                        <h3 className="text-lg font-extrabold text-slate-900 dark:text-white">النسخ الاحتياطي المحلي الكامل (.dbak)</h3>
                        <p className="text-xs text-slate-500">يشمل قاعدة البيانات والمرفقات ومفتاح التشفير بصيغة AES-256-GCM (احتفاظ 14 يوماً + 4 أسابيع)</p>
                    </div>
                </div>
                <div className="flex flex-wrap gap-2">
                    <button
                        type="button"
                        disabled={runningBackup}
                        onClick={handleRunNow}
                        className="inline-flex items-center gap-2 rounded-xl bg-sky-600 px-4 py-2 text-sm font-bold text-white hover:bg-sky-700 disabled:opacity-50"
                    >
                        <RefreshCw size={15} className={runningBackup ? 'animate-spin' : ''} />
                        {runningBackup ? 'جاري النسخ...' : 'إنشاء نسخة احتياطية الآن'}
                    </button>
                    <button
                        type="button"
                        onClick={handleToggleRecoverySheet}
                        className="inline-flex items-center gap-2 rounded-xl border border-amber-300 bg-amber-50 px-4 py-2 text-sm font-bold text-amber-900 hover:bg-amber-100"
                    >
                        <KeyRound size={15} />
                        {recoveryOpen ? 'إخفاء مفتاح الاسترداد' : 'عرض مفتاح الاسترداد'}
                    </button>
                    <button
                        type="button"
                        onClick={handleDownloadBundle}
                        className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2 text-sm font-bold text-slate-700 hover:bg-slate-50"
                    >
                        <ShieldCheck size={15} />
                        تصدير حزمة الدعم الفني (.zip)
                    </button>
                </div>
            </div>

            {recoveryOpen && (
                <div className="rounded-xl border-2 border-amber-300 bg-amber-50/70 p-4 space-y-3 dark:border-amber-800 dark:bg-slate-800">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <h4 className="text-sm font-extrabold text-amber-900 dark:text-amber-300">
                            مفتاح استرداد النسخ الاحتياطية (Recovery Key)
                        </h4>
                        <div className="flex gap-2">
                            {recoveryInfo?.backup_encryption_key && (
                                <button
                                    type="button"
                                    onClick={handleCopyRecoveryKey}
                                    className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-bold text-white"
                                >
                                    {copiedRecoveryKey ? <Check size={13} /> : <Copy size={13} />}
                                    {copiedRecoveryKey ? 'تم النسخ' : 'نسخ المفتاح'}
                                </button>
                            )}
                            <button
                                type="button"
                                onClick={() => window.print()}
                                className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50"
                            >
                                <Printer size={13} />
                                طباعة / PDF
                            </button>
                        </div>
                    </div>
                    <p className="text-xs font-bold text-amber-900 dark:text-amber-200">
                        احتفظ بهذا المفتاح خارج هذا الجهاز لفك تشفير النسخ الاحتياطية عند استعادتها على جهاز جديد.
                    </p>
                    {recoveryLoading ? (
                        <div className="text-xs font-bold text-slate-500">جاري تحميل بيانات الاسترداد...</div>
                    ) : recoveryInfo && (
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 items-center rounded-xl bg-white p-3 border border-amber-200 dark:bg-slate-900 dark:border-slate-700">
                            <div className="sm:col-span-2 space-y-2 text-xs">
                                <div>
                                    <span className="font-bold text-slate-500">العيادة: </span>
                                    <span className="font-extrabold text-slate-900 dark:text-white">{recoveryInfo.clinic_name || '—'}</span>
                                </div>
                                <div>
                                    <span className="font-bold text-slate-500">معرّف التثبيت (Installation ID): </span>
                                    <code dir="ltr" className="font-mono text-slate-800 dark:text-slate-200 break-all">{recoveryInfo.installation_id}</code>
                                </div>
                                <div>
                                    <div className="font-bold text-slate-500 mb-1">مفتاح استرداد النسخ الاحتياطية (Backup Key):</div>
                                    <code dir="ltr" className="block rounded-lg bg-slate-100 p-2 font-mono text-xs text-slate-900 dark:bg-slate-800 dark:text-slate-100 break-all">
                                        {recoveryInfo.backup_encryption_key || 'غير مُكوّن'}
                                    </code>
                                </div>
                            </div>
                            {recoveryInfo.qr_svg && (
                                <div className="flex justify-center">
                                    <img
                                        src={recoveryInfo.qr_svg}
                                        alt="Backup Key QR"
                                        className="h-28 w-28 rounded-lg border p-1 bg-white"
                                    />
                                </div>
                            )}
                        </div>
                    )}
                </div>
            )}

            {status?.pending_restore && (
                <div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm font-bold text-amber-900">
                    توجد استعادة مُجهّزة في الانتظار. أعد تشغيل خدمة DENTIX (من اختصار Restart DENTIX) لتطبيقها قبل استخدام النظام.
                </div>
            )}

            <form onSubmit={handleSaveSettings} className="grid grid-cols-1 md:grid-cols-3 gap-4 rounded-xl bg-white p-4 border border-slate-200 dark:bg-slate-800 dark:border-slate-700">
                <div className="md:col-span-2">
                    <label className="block text-xs font-bold mb-1">
                        <FolderOpen size={14} className="inline me-1" />
                        مجلد النسخ الخارجي (قرص إضافي / USB)
                    </label>
                    <input
                        dir="ltr"
                        value={secondaryDir}
                        onChange={(e) => setSecondaryDir(e.target.value)}
                        placeholder="D:\DENTIX-Backups"
                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono dark:border-slate-700 dark:bg-slate-900"
                    />
                </div>
                <div>
                    <label className="block text-xs font-bold mb-1">وقت النسخ التلقائي اليومي</label>
                    <div className="flex gap-2">
                        <input
                            dir="ltr"
                            value={scheduleTime}
                            onChange={(e) => setScheduleTime(e.target.value)}
                            placeholder="02:00"
                            className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono dark:border-slate-700 dark:bg-slate-900"
                        />
                        <button
                            type="submit"
                            disabled={savingSettings}
                            className="rounded-xl bg-slate-900 px-4 py-2 text-xs font-bold text-white"
                        >
                            حفظ
                        </button>
                    </div>
                </div>
            </form>

            {status?.backups?.length > 0 && (
                <div className="space-y-2">
                    <h4 className="text-sm font-bold flex items-center gap-1.5">
                        <History size={16} />
                        النسخ المحلية المحفوظة ({status.backups.length})
                    </h4>
                    <div className="max-h-48 overflow-y-auto rounded-xl border border-slate-200 bg-white divide-y dark:bg-slate-800 dark:border-slate-700">
                        {status.backups.slice(0, 10).map((b) => (
                            <div key={b.filename} className="flex items-center justify-between px-3 py-2 text-xs">
                                <div>
                                    <span dir="ltr" className="font-mono font-bold">{b.filename}</span>
                                    <span className="ms-2 text-slate-500">({Math.round((b.size_bytes || 0) / 1024)} KB)</span>
                                </div>
                                <a
                                    href={`/api/v1/local/backups/download/${encodeURIComponent(b.filename)}`}
                                    className="inline-flex items-center gap-1 font-bold text-sky-700 hover:underline"
                                >
                                    <Download size={13} />
                                    تنزيل
                                </a>
                            </div>
                        ))}
                    </div>
                </div>
            )}

            {/* Staged Restore Wizard */}
            <div className="rounded-xl border border-amber-200 bg-white p-4 space-y-3 dark:bg-slate-800 dark:border-amber-900/40">
                <h4 className="text-sm font-extrabold text-amber-800 dark:text-amber-300">استعادة آمنة من ملف (.dbak)</h4>
                <p className="text-xs text-slate-600 dark:text-slate-300">
                    يتم فحص النسخة وتجهيزها دون مساس بالبيانات الحالية، وتُطبَّق تلقائياً عند إعادة تشغيل DENTIX بعد أخذ نسخة أمان مسبقة.
                </p>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-center">
                    <input
                        dir="ltr"
                        value={recoveryKey}
                        onChange={(e) => setRecoveryKey(e.target.value)}
                        placeholder="مفتاح ورقة الاسترداد (مطلوب فقط عند الاستعادة على جهاز جديد)"
                        className="rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono dark:border-slate-700 dark:bg-slate-900"
                    />
                    <label className="inline-flex cursor-pointer items-center justify-center gap-2 rounded-xl border-2 border-dashed border-amber-300 bg-amber-50 px-4 py-2 text-xs font-bold text-amber-800 hover:bg-amber-100">
                        <Upload size={15} />
                        <span>{staging ? 'جاري الفحص...' : 'اختيار ملف .dbak للفحص والاستعادة'}</span>
                        <input type="file" accept=".dbak" disabled={staging} onChange={handlePreviewRestore} className="hidden" />
                    </label>
                </div>

                {preview && (
                    <form onSubmit={handleStageRestore} className="space-y-3 rounded-xl bg-amber-50 p-3 border border-amber-200 text-xs">
                        <div className="font-bold">تم التحقق من الملف بنجاح ({preview.created_at})</div>
                        <div>الإصدار: {preview.app_version} | التوافق: {preview.schema_compatibility === 'older' ? 'نسخة أقدم (سيتم الترقية تلقائياً)' : 'مطابق'}</div>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            <input
                                required
                                type="password"
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                placeholder="كلمة مرور المدير للتأكيد"
                                className="rounded-lg border px-3 py-1.5"
                            />
                            <input
                                required
                                value={confirmText}
                                onChange={(e) => setConfirmText(e.target.value)}
                                placeholder="اكتب: استعادة أو RESTORE"
                                className="rounded-lg border px-3 py-1.5"
                            />
                        </div>
                        <button
                            type="submit"
                            disabled={staging}
                            className="rounded-lg bg-amber-700 px-4 py-2 font-bold text-white hover:bg-amber-800"
                        >
                            تأكيد وتجهيز الاستعادة عند إعادة التشغيل
                        </button>
                    </form>
                )}

                {stagedResult && (
                    <div className="rounded-lg bg-emerald-50 p-3 text-xs font-bold text-emerald-800">
                        تم تجهيز الاستعادة ({stagedResult.alembic_revision}). يرجى تشغيل اختصار Restart DENTIX من قائمة Start لإتمام الاستعادة.
                    </div>
                )}
            </div>

            {/* Cloud -> Local (.dmig) Migration Importer */}
            <div className="rounded-xl border border-indigo-200 bg-white p-4 space-y-4 dark:bg-slate-800 dark:border-indigo-900/40">
                <div>
                    <h4 className="text-sm font-extrabold text-indigo-800 dark:text-indigo-300">
                        نقل بيانات عيادة من النسخة الأونلاين (.dmig)
                    </h4>
                    <p className="text-xs text-slate-600 dark:text-slate-300 mt-1">
                        اختر ملف النقل المُصدّر من لوحة الأونلاين وأدخل مفتاح النقل لنقل المرضى والحسابات والأشعة وحسابات الفريق كاملة.
                    </p>
                </div>

                <form onSubmit={handleMigrationPreview} className="space-y-3">
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-center">
                        <label className="inline-flex cursor-pointer items-center justify-center gap-2 rounded-xl border-2 border-dashed border-indigo-300 bg-indigo-50 px-4 py-2 text-xs font-bold text-indigo-800 hover:bg-indigo-100">
                            <Upload size={15} />
                            <span>{migFile ? migFile.name : 'اختيار ملف النقل (.dmig)'}</span>
                            <input
                                type="file"
                                accept=".dmig"
                                disabled={migBusy}
                                onChange={(e) => {
                                    setMigFile(e.target.files?.[0] || null);
                                    setMigPreview(null);
                                    setMigResult(null);
                                    setMigError('');
                                }}
                                className="hidden"
                            />
                        </label>
                        <input
                            dir="ltr"
                            value={migTransferKey}
                            onChange={(e) => setMigTransferKey(e.target.value)}
                            placeholder="مفتاح النقل (Transfer Key)"
                            disabled={migBusy}
                            className="rounded-xl border border-slate-300 px-3 py-2 text-xs font-mono dark:border-slate-700 dark:bg-slate-900"
                        />
                    </div>
                    <button
                        type="submit"
                        disabled={migBusy || !migFile || !migTransferKey.trim()}
                        className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                    >
                        {migBusy ? 'جاري الفحص...' : 'فحص ملف النقل (معاينة)'}
                    </button>
                </form>

                {migError && (
                    <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-bold text-rose-700">
                        {migError}
                    </div>
                )}

                {migPreview && (
                    <form onSubmit={handleMigrationImport} className="space-y-3 rounded-xl bg-indigo-50/70 p-4 border border-indigo-200 text-xs dark:bg-indigo-950/30 dark:border-indigo-800">
                        <div className="font-extrabold text-indigo-900 dark:text-indigo-200">
                            معاينة العيادة: {migPreview.clinic_name}
                        </div>
                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                            <div className="rounded-lg bg-white p-2 dark:bg-slate-800">
                                <span className="text-slate-500 block">المرضى</span>
                                <strong className="text-sm">{migPreview.counts?.patients ?? 0}</strong>
                            </div>
                            <div className="rounded-lg bg-white p-2 dark:bg-slate-800">
                                <span className="text-slate-500 block">العلاجات</span>
                                <strong className="text-sm">{migPreview.counts?.treatments ?? 0}</strong>
                            </div>
                            <div className="rounded-lg bg-white p-2 dark:bg-slate-800">
                                <span className="text-slate-500 block">المدفوعات</span>
                                <strong className="text-sm">{migPreview.counts?.payments ?? 0}</strong>
                            </div>
                            <div className="rounded-lg bg-white p-2 dark:bg-slate-800">
                                <span className="text-slate-500 block">الصور المرفقة</span>
                                <strong className="text-sm">
                                    {migPreview.attachments_summary?.downloaded ?? 0} / {migPreview.attachments_summary?.total ?? 0}
                                </strong>
                            </div>
                        </div>
                        {migPreview.seat_warning && (
                            <div className="rounded-lg bg-amber-100 px-3 py-2 font-bold text-amber-900">
                                {migPreview.seat_warning}
                            </div>
                        )}
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            <input
                                required
                                type="password"
                                value={migPassword}
                                onChange={(e) => setMigPassword(e.target.value)}
                                placeholder="كلمة مرور المدير المحلي الحالية"
                                className="rounded-lg border px-3 py-2 dark:bg-slate-900 dark:border-slate-700"
                            />
                            <input
                                required
                                value={migConfirmText}
                                onChange={(e) => setMigConfirmText(e.target.value)}
                                placeholder="اكتب: استيراد أو IMPORT"
                                className="rounded-lg border px-3 py-2 dark:bg-slate-900 dark:border-slate-700"
                            />
                        </div>
                        <label className="flex items-start gap-2 rounded-lg bg-white/80 dark:bg-slate-900/60 border border-indigo-200 dark:border-indigo-800 px-3 py-2 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={migPreserveAdmin}
                                onChange={(e) => setMigPreserveAdmin(e.target.checked)}
                                className="mt-0.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                            />
                            <span className="space-y-0.5">
                                <span className="block font-bold text-slate-900 dark:text-white">
                                    الاحتفاظ بحساب المدير المحلي الحالي (عدم تغييره لمدير النسخة الأونلاين)
                                </span>
                                <span className="block text-[11px] text-slate-600 dark:text-slate-300">
                                    عند التفعيل، تظل مسجلاً بنفس اسم المستخدم وكلمة المرور المحلية الحالية، ويتم نقل المرضى والحسابات والأشعة والطاقم بالكامل.
                                </span>
                            </span>
                        </label>
                        <button
                            type="submit"
                            disabled={migBusy}
                            className="rounded-lg bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50"
                        >
                            {migBusy ? 'جاري الاستيراد...' : 'تأكيد واستيراد كل البيانات الآن'}
                        </button>
                    </form>
                )}

                {migResult && (
                    <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-4 text-xs text-emerald-900 space-y-2">
                        <p className="font-extrabold">
                            تم استيراد عيادة &quot;{migResult.clinic_name}&quot; بنجاح (المرضى: {migResult.counts?.patients ?? 0}، الصور المستعادة: {migResult.attachments_restored ?? 0}).
                        </p>
                        {migResult.relogin_required === false ? (
                            <>
                                <p>
                                    تم الاحتفاظ بحساب المدير المحلي الحالي كما هو؛ يمكنك العودة للوحة التحكم واستخدام كل البيانات المستوردة مباشرة.
                                </p>
                                <button
                                    type="button"
                                    onClick={() => window.location.assign('/')}
                                    className="rounded-lg bg-emerald-700 px-4 py-2 font-bold text-white hover:bg-emerald-800"
                                >
                                    العودة للوحة التحكم وتحديث البيانات
                                </button>
                            </>
                        ) : (
                            <>
                                <p>
                                    يرجى تسجيل الدخول الآن باستخدام اسم المستخدم وكلمة المرور الخاصة بالعيادة من النسخة الأونلاين.
                                </p>
                                <button
                                    type="button"
                                    onClick={() => window.location.assign('/login')}
                                    className="rounded-lg bg-emerald-700 px-4 py-2 font-bold text-white hover:bg-emerald-800"
                                >
                                    تسجيل الدخول بحساب العيادة المستورد
                                </button>
                            </>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
}
