import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    Building2,
    Check,
    CheckCircle2,
    Copy,
    FolderOpen,
    KeyRound,
    MessageCircle,
    Printer,
    ShieldAlert,
    Upload,
} from 'lucide-react';
import { api } from '@/api';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import ConnectDevicesPage from './ConnectDevicesPage';

const STEP_LABELS = [
    { id: 1, title: 'بيانات العيادة والمدير', icon: Building2 },
    { id: 2, title: 'تفعيل الترخيص', icon: KeyRound },
    { id: 3, title: 'ورقة الاسترداد', icon: ShieldAlert },
    { id: 4, title: 'النسخ الاحتياطي', icon: FolderOpen },
];

export default function SetupWizardPage({ onFinished }) {
    const navigate = useNavigate();
    const setUser = useAuthStore((state) => state.setUser);
    const [loadingStatus, setLoadingStatus] = useState(true);
    const [step, setStep] = useState(1);
    const [completedView, setCompletedView] = useState(false);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    // Step 1: Clinic & Owner
    const [clinicForm, setClinicForm] = useState({
        clinic_name: '',
        contact_phone: '',
        owner_full_name: '',
        owner_username: '',
        owner_email: '',
        owner_password: '',
        owner_password_confirm: '',
    });

    // Step 2: License Activation
    const [activationInfo, setActivationInfo] = useState(null);
    const [copiedCode, setCopiedCode] = useState(false);

    // Step 3: Recovery Sheet
    const [recoveryInfo, setRecoveryInfo] = useState(null);
    const [recoveryConfirmed, setRecoveryConfirmed] = useState(false);

    // Step 4: Secondary Backup Directory
    const [secondaryDir, setSecondaryDir] = useState('');

    const loadActivationInfo = useCallback(async () => {
        try {
            const res = await api.get('/api/v1/local/setup/activation-info');
            setActivationInfo(res.data?.data ?? res.data);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر تحميل بيانات التفعيل. تأكد من تسجيل الدخول بحساب المدير.');
        }
    }, []);

    const loadRecoverySheet = useCallback(async () => {
        try {
            const res = await api.get('/api/v1/local/setup/recovery-sheet');
            setRecoveryInfo(res.data?.data ?? res.data);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر تحميل ورقة الاسترداد.');
        }
    }, []);

    useEffect(() => {
        let cancelled = false;
        const init = async () => {
            try {
                const res = await api.get('/api/v1/local/setup/status');
                if (cancelled) return;
                const data = res.data?.data ?? res.data;
                if (data?.setup_completed) {
                    navigate('/', { replace: true });
                    return;
                }
                const nextStep = data?.current_step || 1;
                setStep(nextStep);
                if (nextStep === 2) {
                    await loadActivationInfo();
                } else if (nextStep === 3) {
                    await loadRecoverySheet();
                }
                if (data?.backup_secondary_dir) {
                    setSecondaryDir(data.backup_secondary_dir);
                }
            } catch (err) {
                if (!cancelled) {
                    setError(err?.response?.data?.detail || 'تعذر تحميل حالة الإعداد الأولي.');
                }
            } finally {
                if (!cancelled) setLoadingStatus(false);
            }
        };
        init();
        return () => {
            cancelled = true;
        };
    }, [navigate, loadActivationInfo, loadRecoverySheet]);

    const handleStep1Submit = async (e) => {
        e.preventDefault();
        setError('');
        if (clinicForm.owner_password !== clinicForm.owner_password_confirm) {
            setError('كلمتا المرور غير متطابقتين.');
            return;
        }
        setBusy(true);
        try {
            const res = await api.post('/api/v1/local/setup/clinic', {
                clinic_name: clinicForm.clinic_name,
                contact_phone: clinicForm.contact_phone,
                owner_full_name: clinicForm.owner_full_name || undefined,
                owner_username: clinicForm.owner_username,
                owner_email: clinicForm.owner_email || undefined,
                owner_password: clinicForm.owner_password,
            });
            const data = res.data?.data ?? res.data;
            if (data?.user) {
                try {
                    await useTenantStore.getState().fetchTenant();
                } catch {
                    // Continue smoothly into step 2 even if tenant store reload is deferred
                }
                setUser({
                    id: data.user.id,
                    username: data.user.name || data.user.username,
                    role: data.user.role,
                    tenant_id: data.user.tenant_id,
                });
            }
            setStep(2);
            await loadActivationInfo();
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر إنشاء العيادة وحساب المدير.');
        } finally {
            setBusy(false);
        }
    };

    const handleCopyCode = async () => {
        if (!activationInfo?.request_code) return;
        await navigator.clipboard?.writeText(activationInfo.request_code);
        setCopiedCode(true);
        setTimeout(() => setCopiedCode(false), 2000);
    };

    const handleLicenseUpload = async (e) => {
        const file = e.target.files?.[0];
        if (!file) return;
        setError('');
        setBusy(true);
        try {
            const formData = new FormData();
            formData.append('file', file);
            const res = await api.post('/api/v1/local/setup/activate', formData, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            const licStatus = res.data?.data ?? res.data;
            setActivationInfo((prev) => ({ ...(prev || {}), license_status: licStatus }));
            setStep(3);
            await loadRecoverySheet();
        } catch (err) {
            setError(err?.response?.data?.detail || 'فشل التحقق من ملف الترخيص (.dlic).');
        } finally {
            setBusy(false);
        }
    };

    const handleContinueStep2 = async () => {
        setStep(3);
        await loadRecoverySheet();
    };

    const handleConfirmRecovery = async () => {
        setError('');
        if (!recoveryConfirmed) {
            setError('يرجى التأشير على مربع التأكيد بأنك حفظت أو طبعت ورقة الاسترداد.');
            return;
        }
        setBusy(true);
        try {
            await api.post('/api/v1/local/setup/confirm-recovery', { confirmed: true });
            setStep(4);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر تأكيد ورقة الاسترداد.');
        } finally {
            setBusy(false);
        }
    };

    const handleFinishSetup = async (skipSecondary = false) => {
        setError('');
        setBusy(true);
        try {
            await api.post('/api/v1/local/setup/backup-destination', {
                secondary_dir: skipSecondary ? null : secondaryDir,
            });
            await api.post('/api/v1/local/setup/complete');
            setCompletedView(true);
            if (typeof onFinished === 'function') {
                onFinished();
            }
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر إنهاء الإعداد الأولي.');
        } finally {
            setBusy(false);
        }
    };

    if (loadingStatus) {
        return (
            <div dir="rtl" className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-slate-950 p-6">
                <p className="text-slate-600 dark:text-slate-300 font-bold">جاري التحقق من حالة الإعداد الأولي...</p>
            </div>
        );
    }

    if (completedView) {
        return (
            <div dir="rtl" className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-slate-950 p-4">
                <div className="w-full max-w-xl rounded-3xl border border-emerald-200 bg-white p-8 text-center shadow-sm dark:border-emerald-800 dark:bg-slate-900 space-y-5">
                    <div className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl bg-emerald-100 text-emerald-700">
                        <CheckCircle2 size={36} />
                    </div>
                    <h1 className="text-2xl font-extrabold text-slate-900 dark:text-white">تم إعداد العيادة بنجاح!</h1>
                    <p className="text-sm text-slate-600 dark:text-slate-300">
                        تم قفل معالج الإعداد الأولي لحماية النظام. يمكنك الآن البدء بالعمل أو ربط أجهزة الاستقبال والأطباء على الشبكة المحلية.
                    </p>
                    <div className="flex flex-col sm:flex-row gap-3 justify-center pt-2">
                        <button
                            type="button"
                            onClick={() => navigate('/', { replace: true })}
                            className="rounded-xl bg-sky-600 px-6 py-3 text-sm font-bold text-white hover:bg-sky-700"
                        >
                            الانتقال إلى لوحة التحكم
                        </button>
                        <button
                            type="button"
                            onClick={() => navigate('/settings?tab=devices', { replace: true })}
                            className="rounded-xl border border-slate-300 px-6 py-3 text-sm font-bold text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200"
                        >
                            ربط باقي الأجهزة الآن
                        </button>
                    </div>
                    <div className="pt-4 border-t border-slate-200 dark:border-slate-800 text-right">
                        <ConnectDevicesPage compact />
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div dir="rtl" className="min-h-screen bg-slate-50 dark:bg-slate-950 py-8 px-4">
            <style>{`@media print { .no-print { display: none !important; } body { background: white !important; } }`}</style>
            <div className="mx-auto max-w-3xl space-y-6">
                <div className="no-print text-center space-y-1">
                    <h1 className="text-2xl font-extrabold text-slate-900 dark:text-white">معالج الإعداد الأولي — DENTIX المحلية</h1>
                    <p className="text-sm text-slate-500">خطوات سريعة لتجهيز جهاز العيادة الرئيسي للعمل بدون إنترنت</p>
                </div>

                {/* Progress Steps */}
                <div className="no-print grid grid-cols-2 sm:grid-cols-4 gap-2">
                    {STEP_LABELS.map((item) => {
                        const Icon = item.icon;
                        const active = step === item.id;
                        const done = step > item.id;
                        return (
                            <div
                                key={item.id}
                                className={`flex items-center gap-2 rounded-2xl border p-3 text-xs font-bold ${
                                    active
                                        ? 'border-sky-500 bg-sky-50 text-sky-800 dark:bg-sky-950 dark:text-sky-200'
                                        : done
                                            ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                                            : 'border-slate-200 bg-white text-slate-400 dark:border-slate-800 dark:bg-slate-900'
                                }`}
                            >
                                <Icon size={16} className="shrink-0" />
                                <span>{item.id}. {item.title}</span>
                            </div>
                        );
                    })}
                </div>

                {error && (
                    <div role="alert" className="no-print rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-bold text-red-700">
                        {error}
                    </div>
                )}

                <div className="rounded-3xl border border-slate-200 bg-white p-6 sm:p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
                    {step === 1 && (
                        <form onSubmit={handleStep1Submit} className="space-y-4">
                            <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">الخطوة 1: بيانات العيادة وحساب المدير</h2>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                                <div>
                                    <label className="block text-sm font-bold mb-1">اسم العيادة *</label>
                                    <input
                                        required
                                        value={clinicForm.clinic_name}
                                        onChange={(e) => setClinicForm({ ...clinicForm, clinic_name: e.target.value })}
                                        placeholder="عيادة النور لطب الأسنان"
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div>
                                    <label className="block text-sm font-bold mb-1">هاتف العيادة *</label>
                                    <input
                                        required
                                        value={clinicForm.contact_phone}
                                        onChange={(e) => setClinicForm({ ...clinicForm, contact_phone: e.target.value })}
                                        placeholder="01012345678"
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div>
                                    <label className="block text-sm font-bold mb-1">الاسم الكامل للمدير</label>
                                    <input
                                        value={clinicForm.owner_full_name}
                                        onChange={(e) => setClinicForm({ ...clinicForm, owner_full_name: e.target.value })}
                                        placeholder="د. أحمد محمود"
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div>
                                    <label className="block text-sm font-bold mb-1">اسم مستخدم المدير *</label>
                                    <input
                                        required
                                        dir="ltr"
                                        value={clinicForm.owner_username}
                                        onChange={(e) => setClinicForm({ ...clinicForm, owner_username: e.target.value })}
                                        placeholder="clinic_owner"
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div className="sm:col-span-2">
                                    <label className="block text-sm font-bold mb-1">البريد الإلكتروني (اختياري)</label>
                                    <input
                                        type="email"
                                        dir="ltr"
                                        value={clinicForm.owner_email}
                                        onChange={(e) => setClinicForm({ ...clinicForm, owner_email: e.target.value })}
                                        placeholder="owner@clinic.local"
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div>
                                    <label className="block text-sm font-bold mb-1">كلمة المرور *</label>
                                    <input
                                        required
                                        type="password"
                                        value={clinicForm.owner_password}
                                        onChange={(e) => setClinicForm({ ...clinicForm, owner_password: e.target.value })}
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                                <div>
                                    <label className="block text-sm font-bold mb-1">تأكيد كلمة المرور *</label>
                                    <input
                                        required
                                        type="password"
                                        value={clinicForm.owner_password_confirm}
                                        onChange={(e) => setClinicForm({ ...clinicForm, owner_password_confirm: e.target.value })}
                                        className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800"
                                    />
                                </div>
                            </div>
                            <button
                                type="submit"
                                disabled={busy}
                                className="w-full rounded-xl bg-sky-600 px-5 py-3 text-sm font-extrabold text-white hover:bg-sky-700 disabled:opacity-50"
                            >
                                {busy ? 'جاري الحفظ...' : 'حفظ ومتابعة إلى تفعيل الترخيص'}
                            </button>
                        </form>
                    )}

                    {step === 2 && (
                        <div className="space-y-5">
                            <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">الخطوة 2: تفعيل النسخة المحلية (.dlic)</h2>
                            {activationInfo && (
                                <>
                                    <div>
                                        <label className="block text-sm font-bold mb-1">كود طلب التفعيل الخاص بهذا الجهاز</label>
                                        <div className="flex items-center gap-2">
                                            <code dir="ltr" className="flex-1 rounded-xl border bg-slate-50 px-3 py-2 text-xs font-mono break-all dark:bg-slate-800">
                                                {activationInfo.request_code}
                                            </code>
                                            <button
                                                type="button"
                                                onClick={handleCopyCode}
                                                className="inline-flex items-center gap-1 rounded-xl bg-slate-900 px-3 py-2 text-xs font-bold text-white"
                                            >
                                                {copiedCode ? <Check size={14} /> : <Copy size={14} />}
                                                {copiedCode ? 'تم النسخ' : 'نسخ'}
                                            </button>
                                        </div>
                                    </div>
                                    <div className="flex flex-col sm:flex-row items-center gap-4 rounded-2xl border border-slate-200 p-4 dark:border-slate-700">
                                        {activationInfo.qr_svg && (
                                            <img
                                                src={activationInfo.qr_svg}
                                                alt="WhatsApp Request Code QR"
                                                className="h-36 w-36 rounded-xl border bg-white p-1"
                                            />
                                        )}
                                        <div className="space-y-2 text-sm">
                                            <p className="font-bold">امسح رمز QR من هاتفك لإرسال الكود عبر واتساب للدعم الفني:</p>
                                            <a
                                                href={activationInfo.whatsapp_url}
                                                target="_blank"
                                                rel="noreferrer"
                                                className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-700"
                                            >
                                                <MessageCircle size={16} />
                                                إرسال كود التفعيل عبر واتساب
                                            </a>
                                        </div>
                                    </div>
                                    {activationInfo.license_status?.can_write && (
                                        <div className="rounded-xl bg-emerald-50 p-3 text-sm font-bold text-emerald-800 flex items-center justify-between">
                                            <span>الترخيص مفعل بالفعل ({activationInfo.license_status.tier})</span>
                                            <button
                                                type="button"
                                                onClick={handleContinueStep2}
                                                className="rounded-lg bg-emerald-700 px-4 py-1.5 text-xs text-white"
                                            >
                                                متابعة
                                            </button>
                                        </div>
                                    )}
                                </>
                            )}
                            <div>
                                <label className="flex cursor-pointer items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-sky-300 bg-sky-50 px-4 py-6 text-sm font-bold text-sky-800 hover:bg-sky-100">
                                    <Upload size={20} />
                                    <span>{busy ? 'جاري التحقق من الترخيص...' : 'اختر ملف الترخيص (.dlic)'}</span>
                                    <input
                                        type="file"
                                        accept=".dlic,application/json"
                                        disabled={busy}
                                        onChange={handleLicenseUpload}
                                        className="hidden"
                                    />
                                </label>
                            </div>
                        </div>
                    )}

                    {step === 3 && (
                        <div className="space-y-5">
                            <div className="flex items-center justify-between gap-3">
                                <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">الخطوة 3: ورقة الاسترداد (Recovery Sheet)</h2>
                                <button
                                    type="button"
                                    onClick={() => window.print()}
                                    className="no-print inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-3 py-2 text-xs font-bold text-white"
                                >
                                    <Printer size={15} />
                                    طباعة / حفظ كـ PDF
                                </button>
                            </div>
                            <div className="rounded-2xl border-2 border-amber-300 bg-amber-50/60 p-5 space-y-4">
                                <p className="text-sm font-bold text-amber-900">
                                    مهم جداً: احتفظ بهذه الورقة مطبوعة أو بصيغة PDF خارج هذا الجهاز (مثل فلاشة USB أو خزنة العيادة). هذا المفتاح مطلوب لفك تشفير النسخ الاحتياطية إذا احتجت نقل العيادة إلى جهاز جديد.
                                </p>
                                {recoveryInfo && (
                                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 items-center rounded-xl bg-white p-4 border border-amber-200">
                                        <div className="sm:col-span-2 space-y-2 text-xs">
                                            <div>
                                                <span className="font-bold text-slate-500">العيادة: </span>
                                                <span className="font-extrabold text-slate-900">{recoveryInfo.clinic_name || '—'}</span>
                                            </div>
                                            <div>
                                                <span className="font-bold text-slate-500">معرّف التثبيت (Installation ID): </span>
                                                <code dir="ltr" className="font-mono text-slate-800 break-all">{recoveryInfo.installation_id}</code>
                                            </div>
                                            <div>
                                                <div className="font-bold text-slate-500 mb-1">مفتاح استرداد النسخ الاحتياطية (Backup Key):</div>
                                                <code dir="ltr" className="block rounded-lg bg-slate-100 p-2 font-mono text-xs text-slate-900 break-all">
                                                    {recoveryInfo.backup_encryption_key || 'غير مُكوّن في البيئة الحالية (DEV)'}
                                                </code>
                                            </div>
                                        </div>
                                        {recoveryInfo.qr_svg && (
                                            <div className="flex justify-center">
                                                <img
                                                    src={recoveryInfo.qr_svg}
                                                    alt="Backup Key QR"
                                                    className="h-32 w-32 rounded-lg border p-1 bg-white"
                                                />
                                            </div>
                                        )}
                                    </div>
                                )}
                            </div>
                            <label className="no-print flex items-start gap-2 rounded-xl border border-slate-200 p-3 text-sm font-bold cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={recoveryConfirmed}
                                    onChange={(e) => setRecoveryConfirmed(e.target.checked)}
                                    className="mt-1 h-4 w-4"
                                />
                                <span>أؤكد أنني طبعت أو حفظت ورقة الاسترداد في مكان آمن خارج هذا الجهاز</span>
                            </label>
                            <button
                                type="button"
                                disabled={busy || !recoveryConfirmed}
                                onClick={handleConfirmRecovery}
                                className="no-print w-full rounded-xl bg-sky-600 px-5 py-3 text-sm font-extrabold text-white hover:bg-sky-700 disabled:opacity-50"
                            >
                                {busy ? 'جاري التأكيد...' : 'تأكيد والمتابعة للخطوة الأخيرة'}
                            </button>
                        </div>
                    )}

                    {step === 4 && (
                        <div className="space-y-5">
                            <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">الخطوة 4: مجلد النسخ الاحتياطي الإضافي (اختياري)</h2>
                            <p className="text-sm text-slate-600 dark:text-slate-300">
                                يُنصح باختيار مجلد على قرص آخر أو فلاشة USB لحفظ نسخة إضافية تلقائياً بعد كل نسخ احتياطي (مثلاً <code>D:\DENTIX-Backups</code>).
                            </p>
                            <div>
                                <label className="block text-sm font-bold mb-1">مسار المجلد الخارجي (اختياري)</label>
                                <input
                                    dir="ltr"
                                    value={secondaryDir}
                                    onChange={(e) => setSecondaryDir(e.target.value)}
                                    placeholder="D:\DENTIX-Backups"
                                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm font-mono dark:border-slate-700 dark:bg-slate-800"
                                />
                            </div>
                            <div className="flex flex-col sm:flex-row gap-3">
                                <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => handleFinishSetup(false)}
                                    className="flex-1 rounded-xl bg-emerald-600 px-5 py-3 text-sm font-extrabold text-white hover:bg-emerald-700 disabled:opacity-50"
                                >
                                    {busy ? 'جاري الإنهاء...' : 'حفظ وإنهاء الإعداد'}
                                </button>
                                <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => handleFinishSetup(true)}
                                    className="rounded-xl border border-slate-300 px-5 py-3 text-sm font-bold text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200"
                                >
                                    تخطي المجلد الإضافي وإنهاء الإعداد
                                </button>
                            </div>
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}
