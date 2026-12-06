import { useCallback, useEffect, useState } from 'react';
import { Download, FolderOpen, HardDrive, History, RefreshCw, ShieldCheck, Upload } from 'lucide-react';
import { api } from '@/api';

export default function LocalBackupSettings({ setMessage }) {
    const [status, setStatus] = useState(null);
    const [secondaryDir, setSecondaryDir] = useState('');
    const [scheduleTime, setScheduleTime] = useState('02:00');
    const [runningBackup, setRunningBackup] = useState(false);
    const [savingSettings, setSavingSettings] = useState(false);

    // Staged restore wizard state
    const [restoreFile, setRestoreFile] = useState(null);
    const [recoveryKey, setRecoveryKey] = useState('');
    const [preview, setPreview] = useState(null);
    const [password, setPassword] = useState('');
    const [confirmText, setConfirmText] = useState('');
    const [staging, setStaging] = useState(false);
    const [stagedResult, setStagedResult] = useState(null);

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
                        onClick={handleDownloadBundle}
                        className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2 text-sm font-bold text-slate-700 hover:bg-slate-50"
                    >
                        <ShieldCheck size={15} />
                        تصدير حزمة الدعم الفني (.zip)
                    </button>
                </div>
            </div>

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
        </div>
    );
}
