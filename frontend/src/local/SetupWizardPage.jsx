import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    Building2,
    Check,
    CheckCircle2,
    Copy,
    KeyRound,
    MessageCircle,
    Upload,
} from 'lucide-react';
import { api } from '@/api';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import ConnectDevicesPage from './ConnectDevicesPage';

const STEP_LABELS = [
    { id: 1, title: 'بيانات العيادة والمدير', icon: Building2 },
    { id: 2, title: 'تفعيل الترخيص', icon: KeyRound },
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
    const [activationCode, setActivationCode] = useState('');

    const loadActivationInfo = useCallback(async () => {
        try {
            const res = await api.get('/api/v1/local/setup/activation-info');
            setActivationInfo(res.data?.data ?? res.data);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر تحميل بيانات التفعيل. تأكد من تسجيل الدخول بحساب المدير.');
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
                const nextStep = (data?.current_step || 1) >= 2 ? 2 : 1;
                setStep(nextStep);
                if (nextStep === 2) {
                    await loadActivationInfo();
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
    }, [navigate, loadActivationInfo]);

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

    const completeAndFinishSetup = async () => {
        await api.post('/api/v1/local/setup/complete');
        setCompletedView(true);
        if (typeof onFinished === 'function') {
            onFinished();
        }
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
            await completeAndFinishSetup();
        } catch (err) {
            setError(err?.response?.data?.detail || 'فشل التحقق من ملف الترخيص (.dlic).');
        } finally {
            setBusy(false);
        }
    };

    const handleActivateByCode = async (e) => {
        e.preventDefault();
        if (!activationCode.trim()) return;
        setError('');
        setBusy(true);
        try {
            const res = await api.post('/api/v1/local/setup/activate-code', {
                activation_code: activationCode.trim(),
            });
            const licStatus = res.data?.data ?? res.data;
            setActivationInfo((prev) => ({ ...(prev || {}), license_status: licStatus }));
            await completeAndFinishSetup();
        } catch (err) {
            setError(err?.response?.data?.detail || 'فشل التحقق من كود التفعيل.');
        } finally {
            setBusy(false);
        }
    };

    const handleFinishWithExistingLicense = async () => {
        setError('');
        setBusy(true);
        try {
            await completeAndFinishSetup();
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
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                        يمكنك في أي وقت عرض أو طباعة مفتاح استرداد النسخ الاحتياطي وتحديد مجلد النسخ الإضافي من{' '}
                        <span className="font-bold">إعدادات النظام ← النسخ الاحتياطي</span>.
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
                <div className="no-print grid grid-cols-2 gap-2">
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
                            <h2 className="text-lg font-extrabold text-slate-900 dark:text-white">الخطوة 2: تفعيل النسخة المحلية</h2>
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
                                                disabled={busy}
                                                onClick={handleFinishWithExistingLicense}
                                                className="rounded-lg bg-emerald-700 px-4 py-1.5 text-xs text-white disabled:opacity-50"
                                            >
                                                {busy ? 'جاري الإنهاء...' : 'إنهاء والدخول إلى النظام'}
                                            </button>
                                        </div>
                                    )}
                                </>
                            )}
                            <form onSubmit={handleActivateByCode} className="space-y-3 rounded-2xl border border-sky-200 bg-sky-50/50 p-4 dark:border-sky-800 dark:bg-sky-950/30">
                                <label htmlFor="setup-activation-code" className="block text-sm font-bold text-slate-900 dark:text-white">
                                    كود التفعيل (الصق الكود الذي وصلك على واتساب)
                                </label>
                                <textarea
                                    id="setup-activation-code"
                                    dir="ltr"
                                    rows={3}
                                    value={activationCode}
                                    onChange={(e) => setActivationCode(e.target.value)}
                                    placeholder="DLIC1-..."
                                    disabled={busy}
                                    className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 font-mono text-xs dark:border-slate-700 dark:bg-slate-800"
                                />
                                <button
                                    type="submit"
                                    disabled={busy || !activationCode.trim()}
                                    className="w-full rounded-xl bg-sky-600 px-5 py-3 text-sm font-extrabold text-white hover:bg-sky-700 disabled:opacity-50"
                                >
                                    {busy ? 'جاري التحقق من التفعيل...' : 'تفعيل النسخة الآن'}
                                </button>
                            </form>
                            <div className="relative py-1">
                                <div className="absolute inset-0 flex items-center">
                                    <div className="w-full border-t border-slate-200 dark:border-slate-700" />
                                </div>
                                <div className="relative flex justify-center text-xs">
                                    <span className="bg-white px-3 font-bold text-slate-500 dark:bg-slate-900">أو رفع ملف ترخيص (.dlic)</span>
                                </div>
                            </div>
                            <div>
                                <label className="flex cursor-pointer items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-sky-300 bg-sky-50 px-4 py-4 text-sm font-bold text-sky-800 hover:bg-sky-100">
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
                </div>
            </div>
        </div>
    );
}
