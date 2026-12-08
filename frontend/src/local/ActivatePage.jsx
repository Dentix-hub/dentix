import { useEffect, useState } from 'react';
import { Copy, Check, KeyRound, Upload, MessageCircle } from 'lucide-react';
import { api } from '@/api';

export default function ActivatePage() {
    const [status, setStatus] = useState(null);
    const [requestInfo, setRequestInfo] = useState(null);
    const [copied, setCopied] = useState(false);
    const [uploading, setUploading] = useState(false);
    const [activationCode, setActivationCode] = useState('');
    const [feedback, setFeedback] = useState(null);

    const loadAll = async () => {
        try {
            const [stRes, reqRes] = await Promise.all([
                api.get('/api/v1/local/license/status'),
                api.get('/api/v1/local/license/request-code'),
            ]);
            setStatus(stRes.data?.data ?? stRes.data);
            setRequestInfo(reqRes.data?.data ?? reqRes.data);
        } catch (err) {
            setFeedback({ type: 'error', text: err?.response?.data?.detail || 'تعذر تحميل بيانات التفعيل' });
        }
    };

    useEffect(() => {
        loadAll();
    }, []);

    const handleCopy = async () => {
        if (!requestInfo?.request_code) return;
        await navigator.clipboard?.writeText(requestInfo.request_code);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
    };

    const handleUpload = async (e) => {
        const file = e.target.files?.[0];
        if (!file) return;
        setUploading(true);
        setFeedback(null);
        try {
            const formData = new FormData();
            formData.append('file', file);
            const res = await api.post('/api/v1/local/license/activate', formData, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setStatus(res.data?.data ?? res.data);
            setFeedback({ type: 'success', text: 'تم تفعيل الترخيص بنجاح' });
        } catch (err) {
            setFeedback({ type: 'error', text: err?.response?.data?.detail || 'فشل تفعيل ملف الترخيص' });
        } finally {
            setUploading(false);
        }
    };

    const handleActivateCode = async (e) => {
        e.preventDefault();
        if (!activationCode.trim()) return;
        setUploading(true);
        setFeedback(null);
        try {
            const res = await api.post('/api/v1/local/license/activate-code', {
                activation_code: activationCode.trim(),
            });
            setStatus(res.data?.data ?? res.data);
            setActivationCode('');
            setFeedback({ type: 'success', text: 'تم تفعيل الترخيص بنجاح' });
        } catch (err) {
            setFeedback({ type: 'error', text: err?.response?.data?.detail || 'فشل تفعيل كود الترخيص' });
        } finally {
            setUploading(false);
        }
    };

    return (
        <div dir="rtl" className="mx-auto max-w-2xl space-y-6 p-6">
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm dark:border-slate-700 dark:bg-slate-800">
                <div className="flex items-center gap-3 mb-4">
                    <div className="rounded-xl bg-sky-100 p-2.5 text-sky-700">
                        <KeyRound size={24} />
                    </div>
                    <div>
                        <h1 className="text-xl font-extrabold text-slate-900 dark:text-white">تفعيل نسخة DENTIX المحلية</h1>
                        <p className="text-sm text-slate-500">أرسل كود الطلب للدعم الفني ثم الصق كود التفعيل أو ارفع ملف الترخيص (.dlic)</p>
                    </div>
                </div>

                {status && (
                    <div className={`mb-4 rounded-xl p-3 text-sm font-bold ${status.can_write ? 'bg-emerald-50 text-emerald-800' : 'bg-amber-50 text-amber-800'}`}>
                        <div>الحالة الحالية: {status.message_ar}</div>
                        {status.tier && (
                            <div className="mt-1 text-xs font-normal">
                                الفئة: {status.tier === 'center' ? 'Center (15 مستخدم)' : 'Clinic (5 مستخدمين)'} | النوع: {status.license_type === 'trial' ? 'تجريبي' : 'دائم'}
                            </div>
                        )}
                    </div>
                )}

                {requestInfo && (
                    <div className="space-y-4">
                        <div>
                            <label className="block text-sm font-bold text-slate-700 dark:text-slate-200 mb-1">كود طلب التفعيل (Request Code)</label>
                            <div className="flex items-center gap-2">
                                <code dir="ltr" className="flex-1 rounded-xl border bg-slate-50 px-3 py-2 text-xs font-mono break-all dark:bg-slate-900">
                                    {requestInfo.request_code}
                                </code>
                                <button
                                    type="button"
                                    onClick={handleCopy}
                                    className="inline-flex items-center gap-1 rounded-xl bg-slate-900 px-3 py-2 text-xs font-bold text-white"
                                >
                                    {copied ? <Check size={14} /> : <Copy size={14} />}
                                    {copied ? 'تم النسخ' : 'نسخ'}
                                </button>
                            </div>
                        </div>

                        <div className="flex flex-col sm:flex-row items-center gap-4 rounded-xl border border-slate-200 p-4 dark:border-slate-700">
                            {requestInfo.qr_svg && (
                                <img src={requestInfo.qr_svg} alt="QR كود التفعيل" className="h-32 w-32 rounded-lg bg-white p-1" />
                            )}
                            <div className="space-y-2 text-sm">
                                <p className="font-semibold">امسح الكود بهاتفك لإرسال طلب التفعيل عبر واتساب:</p>
                                <a
                                    href={requestInfo.whatsapp_url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-700"
                                >
                                    <MessageCircle size={16} />
                                    فتح واتساب الدعم الفني
                                </a>
                            </div>
                        </div>
                    </div>
                )}

                <form onSubmit={handleActivateCode} className="mt-6 border-t pt-4 space-y-3">
                    <label htmlFor="activate-page-code" className="block text-sm font-bold text-slate-700 dark:text-slate-200">
                        لصق كود التفعيل (من واتساب)
                    </label>
                    <textarea
                        id="activate-page-code"
                        dir="ltr"
                        rows={3}
                        value={activationCode}
                        onChange={(e) => setActivationCode(e.target.value)}
                        placeholder="DLIC1-..."
                        disabled={uploading}
                        className="w-full rounded-xl border border-slate-300 bg-slate-50 px-3 py-2 font-mono text-xs dark:border-slate-700 dark:bg-slate-900"
                    />
                    <button
                        type="submit"
                        disabled={uploading || !activationCode.trim()}
                        className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-5 py-2.5 text-sm font-bold text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                        {uploading ? 'جاري التفعيل...' : 'تفعيل الآن'}
                    </button>
                </form>

                <div className="mt-5 border-t pt-4">
                    <label className="block text-sm font-bold text-slate-700 dark:text-slate-200 mb-2">
                        أو رفع ملف الترخيص (.dlic)
                    </label>
                    <label className="inline-flex cursor-pointer items-center gap-2 rounded-xl bg-sky-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-sky-700">
                        <Upload size={18} />
                        {uploading ? 'جاري التفعيل...' : 'اختر ملف .dlic'}
                        <input type="file" accept=".dlic,application/json" className="hidden" onChange={handleUpload} disabled={uploading} />
                    </label>
                </div>

                {feedback && (
                    <div className={`mt-4 rounded-xl p-3 text-sm font-bold ${feedback.type === 'success' ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-800'}`}>
                        {feedback.text}
                    </div>
                )}
            </div>
        </div>
    );
}
