import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, Check, Copy, RefreshCw, Server, Shield, Wifi } from 'lucide-react';
import { api } from '@/api';

const CHECKLIST_ITEMS = [
    {
        id: 'ethernet',
        title: '1. توصيل جهاز السيرفر بكابل شبكة (Ethernet) وليس Wi-Fi',
        desc: 'وصل جهاز العيادة الرئيسي بالراوتر بكابل LAN مباشر لضمان عدم انقطاع الاتصال أو بطء الاستجابة عن باقي الأجهزة.',
    },
    {
        id: 'sleep',
        title: '2. إيقاف وضع السكون (Sleep / Hibernate) في Windows',
        desc: 'افتح Settings -> System -> Power & battery واجعل "Put my device to sleep" على Never عند التوصيل بالكهرباء حتى لا يتوقف النظام عن العمل.',
    },
    {
        id: 'dhcp',
        title: '3. تثبيت عنوان IP السيرفر من الراوتر (DHCP Reservation)',
        desc: 'افتح صفحة الراوتر (غالباً http://192.168.1.1) -> LAN / DHCP Address Reservation -> اختر جهاز السيرفر واحجز له عنوان IP ثابتاً حتى لا يتغير الرابط بعد إعادة تشغيل الراوتر.',
    },
    {
        id: 'firewall',
        title: '4. جدار حماية Windows Firewall (منفذ TCP 8080 على الشبكة المحلية LocalSubnet)',
        desc: 'يُسمح بالاتصال الوارد على المنفذ TCP 8080 لأجهزة نفس الشبكة المحلية (LocalSubnet) فقط سواء كانت شبكة العيادة مضبوطة كـ Private أو Public، ويقوم المُثبّت بإضافة القاعدة تلقائياً.',
    },
];

export default function ConnectDevicesPage({ compact = false }) {
    const [info, setInfo] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [copiedUrl, setCopiedUrl] = useState('');
    const [acknowledging, setAcknowledging] = useState(false);

    const loadDevices = useCallback(async () => {
        setLoading(true);
        setError('');
        try {
            const res = await api.get('/api/v1/local/network/devices');
            setInfo(res.data?.data ?? res.data);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر قراءة عناوين الشبكة المحلية');
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        loadDevices();
    }, [loadDevices]);

    const handleCopy = async (url) => {
        await navigator.clipboard?.writeText(url);
        setCopiedUrl(url);
        setTimeout(() => setCopiedUrl(''), 2000);
    };

    const handleAcknowledge = async () => {
        setAcknowledging(true);
        try {
            const res = await api.post('/api/v1/local/network/acknowledge-ip', {
                ip: info?.current_ip,
            });
            setInfo(res.data?.data ?? res.data);
        } catch (err) {
            setError(err?.response?.data?.detail || 'تعذر تأكيد عنوان الشبكة الجديد');
        } finally {
            setAcknowledging(false);
        }
    };

    if (loading) {
        return <div dir="rtl" className="p-4 text-sm font-bold text-slate-500">جاري فحص عناوين الشبكة المحلية...</div>;
    }

    return (
        <div dir="rtl" className="space-y-6 text-right">
            {error && (
                <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-bold text-red-700">
                    {error}
                </div>
            )}

            {info?.ip_changed && (
                <div
                    role="alert"
                    className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-300 bg-amber-50 p-4 text-amber-900"
                >
                    <div className="flex items-start gap-2">
                        <AlertTriangle size={20} className="shrink-0 mt-0.5 text-amber-700" />
                        <div className="text-sm">
                            <div className="font-extrabold">تنبّه: تغيّر عنوان الشبكة المحلية (LAN IP) لجهاز السيرفر</div>
                            <div className="text-xs mt-1">
                                العنوان السابق <code dir="ltr">{info.previous_ip}</code> تغيّر إلى <code dir="ltr">{info.current_ip}</code>. يرجى تحديث الرابط المحفوظ على أجهزة الاستقبال والأطباء وتثبيت الـ IP من الراوتر.
                            </div>
                        </div>
                    </div>
                    <button
                        type="button"
                        disabled={acknowledging}
                        onClick={handleAcknowledge}
                        className="rounded-xl bg-amber-700 px-4 py-2 text-xs font-extrabold text-white hover:bg-amber-800 disabled:opacity-50"
                    >
                        {acknowledging ? 'جاري التحديث...' : 'تأكيد العنوان الجديد'}
                    </button>
                </div>
            )}

            {info && (
                <>
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-700 dark:bg-slate-900">
                        <div className="flex items-center gap-3 text-sm">
                            <div className="rounded-xl bg-sky-100 p-2 text-sky-700">
                                <Server size={20} />
                            </div>
                            <div>
                                <div className="font-bold text-slate-900 dark:text-white">
                                    اسم جهاز السيرفر: <code dir="ltr">{info.hostname}</code>
                                </div>
                                <div className="text-xs text-slate-500">
                                    المنفذ المحلي (Port): <code dir="ltr">{info.port}</code>
                                    {info.hostname_url && (
                                        <> | رابط الاسم: <code dir="ltr">{info.hostname_url}</code></>
                                    )}
                                </div>
                            </div>
                        </div>
                        <button
                            type="button"
                            onClick={loadDevices}
                            className="inline-flex items-center gap-1 rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-100"
                        >
                            <RefreshCw size={14} />
                            تحديث العناوين
                        </button>
                    </div>

                    {info.urls?.length === 0 ? (
                        <div className="rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm font-bold text-amber-800">
                            لم يتم العثور على عنوان IPv4 على الشبكة المحلية. تأكد من توصيل كابل الشبكة أو Wi-Fi بالراوتر.
                        </div>
                    ) : (
                        <div className={`grid grid-cols-1 ${compact ? '' : 'md:grid-cols-2'} gap-4`}>
                            {info.urls.map((item) => (
                                <div
                                    key={item.url}
                                    className="flex flex-col sm:flex-row items-center gap-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-800"
                                >
                                    {item.qr_svg && (
                                        <img
                                            src={item.qr_svg}
                                            alt={`QR ${item.url}`}
                                            className="h-32 w-32 shrink-0 rounded-xl border bg-white p-1"
                                        />
                                    )}
                                    <div className="flex-1 space-y-2 text-center sm:text-right">
                                        <div className="inline-flex items-center gap-1 text-xs font-bold text-sky-700">
                                            <Wifi size={14} />
                                            <span>{item.interface}</span>
                                        </div>
                                        <div dir="ltr" className="rounded-xl bg-slate-100 px-3 py-2 font-mono text-sm font-extrabold text-slate-900 break-all">
                                            {item.url}
                                        </div>
                                        <button
                                            type="button"
                                            onClick={() => handleCopy(item.url)}
                                            className="inline-flex items-center gap-1 rounded-xl bg-slate-900 px-3 py-1.5 text-xs font-bold text-white hover:bg-slate-800"
                                        >
                                            {copiedUrl === item.url ? <Check size={14} /> : <Copy size={14} />}
                                            {copiedUrl === item.url ? 'تم نسخ الرابط' : 'نسخ الرابط'}
                                        </button>
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </>
            )}

            {!compact && (
                <div className="rounded-2xl border border-slate-200 bg-white p-5 space-y-3 dark:border-slate-700 dark:bg-slate-800">
                    <div className="flex items-center gap-2 font-extrabold text-slate-900 dark:text-white">
                        <Shield size={18} className="text-sky-600" />
                        <span>قائمة تجهيز شبكة العيادة (موصى بها لاستقرار العمل)</span>
                    </div>
                    <div className="space-y-3">
                        {CHECKLIST_ITEMS.map((item) => (
                            <div key={item.id} className="rounded-xl border border-slate-100 bg-slate-50 p-3 dark:border-slate-700 dark:bg-slate-900/60">
                                <div className="text-sm font-bold text-slate-800 dark:text-slate-100">{item.title}</div>
                                <p className="mt-1 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">{item.desc}</p>
                            </div>
                        ))}
                    </div>
                </div>
            )}
        </div>
    );
}
