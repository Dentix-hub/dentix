import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Clock, HardDrive, KeyRound, Wifi } from 'lucide-react';
import { api } from '@/api';
import { isLocalEdition } from './edition';

export default function LocalStatusBanners() {
    const [licenseStatus, setLicenseStatus] = useState(null);
    const [offdiskOverdue, setOffdiskOverdue] = useState(false);
    const [networkAlert, setNetworkAlert] = useState(null);

    useEffect(() => {
        if (!isLocalEdition()) return undefined;
        let cancelled = false;
        const load = async () => {
            try {
                const res = await api.get('/api/v1/local/license/status');
                if (!cancelled) {
                    setLicenseStatus(res.data?.data ?? res.data);
                }
            } catch {
                // Keep UI resilient if status check fails transiently
            }
            try {
                const bakRes = await api.get('/api/v1/local/backups/status');
                const bakData = bakRes.data?.data ?? bakRes.data;
                if (!cancelled) {
                    setOffdiskOverdue(Boolean(bakData?.offdisk?.overdue));
                }
            } catch {
                // Non-admin users receive 403 silently
            }
            try {
                const netRes = await api.get('/api/v1/local/network/devices');
                const netData = netRes.data?.data ?? netRes.data;
                if (!cancelled && netData?.ip_changed) {
                    setNetworkAlert(netData);
                }
            } catch {
                // Keep UI resilient
            }
        };
        load();
        return () => {
            cancelled = true;
        };
    }, []);

    if (!isLocalEdition()) return null;

    const showHardwareGrace = licenseStatus?.state === 'hw_mismatch_grace';
    const showReadonly = ['unlicensed', 'invalid', 'hw_mismatch_readonly', 'trial_expired_readonly'].includes(licenseStatus?.state);
    const showClockWarning = Boolean(licenseStatus?.clock_rollback_detected);

    if (!showHardwareGrace && !showReadonly && !showClockWarning && !offdiskOverdue && !networkAlert) {
        return null;
    }

    return (
        <div className="space-y-1">
            {(showHardwareGrace || showReadonly) && (
                <div
                    role="alert"
                    dir="rtl"
                    className={`flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm font-bold text-white ${
                        showReadonly ? 'bg-red-600' : 'bg-amber-600'
                    }`}
                >
                    <div className="flex items-center gap-2">
                        <AlertTriangle size={18} className="shrink-0" />
                        <span>{licenseStatus.message_ar}</span>
                    </div>
                    <Link
                        to="/activate"
                        className="inline-flex items-center gap-1 rounded-lg bg-white/20 px-3 py-1 text-xs font-extrabold hover:bg-white/30"
                    >
                        <KeyRound size={14} />
                        تفعيل الترخيص
                    </Link>
                </div>
            )}
            {showClockWarning && (
                <div
                    role="status"
                    dir="rtl"
                    className="flex items-center gap-2 bg-slate-800 px-4 py-1.5 text-xs font-semibold text-amber-300"
                >
                    <Clock size={15} className="shrink-0" />
                    <span>تنبيه: تم رصد إرجاع في ساعة الجهاز. يرجى التأكد من صحة التاريخ والوقت.</span>
                </div>
            )}
            {offdiskOverdue && (
                <div
                    role="status"
                    dir="rtl"
                    className="flex flex-wrap items-center justify-between gap-2 bg-amber-700 px-4 py-1.5 text-xs font-bold text-white"
                >
                    <div className="flex items-center gap-2">
                        <HardDrive size={15} className="shrink-0" />
                        <span>تنبيه: لم يتم حفظ نسخة احتياطية على وسيط خارجي (قرص إضافي / USB) منذ أكثر من 7 أيام.</span>
                    </div>
                    <Link
                        to="/settings?tab=backup"
                        className="rounded-lg bg-white/20 px-3 py-0.5 font-extrabold hover:bg-white/30"
                    >
                        إعدادات النسخ
                    </Link>
                </div>
            )}
            {networkAlert && (
                <div
                    role="status"
                    dir="rtl"
                    className="flex flex-wrap items-center justify-between gap-2 bg-sky-700 px-4 py-1.5 text-xs font-bold text-white"
                >
                    <div className="flex items-center gap-2">
                        <Wifi size={15} className="shrink-0" />
                        <span>
                            تغيّر عنوان IP للشبكة المحلية من {networkAlert.previous_ip} إلى {networkAlert.current_ip} — راجع صفحة ربط الأجهزة.
                        </span>
                    </div>
                    <Link
                        to="/settings?tab=devices"
                        className="rounded-lg bg-white/20 px-3 py-0.5 font-extrabold hover:bg-white/30"
                    >
                        صفحة ربط الأجهزة
                    </Link>
                </div>
            )}
        </div>
    );
}
