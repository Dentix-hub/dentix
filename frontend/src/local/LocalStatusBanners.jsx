import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Clock, KeyRound } from 'lucide-react';
import { api } from '@/api';
import { isLocalEdition } from './edition';

export default function LocalStatusBanners() {
    const [licenseStatus, setLicenseStatus] = useState(null);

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
        };
        load();
        return () => {
            cancelled = true;
        };
    }, []);

    if (!isLocalEdition() || !licenseStatus) return null;

    const showHardwareGrace = licenseStatus.state === 'hw_mismatch_grace';
    const showReadonly = ['unlicensed', 'invalid', 'hw_mismatch_readonly', 'trial_expired_readonly'].includes(licenseStatus.state);
    const showClockWarning = Boolean(licenseStatus.clock_rollback_detected);

    if (!showHardwareGrace && !showReadonly && !showClockWarning) {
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
        </div>
    );
}
