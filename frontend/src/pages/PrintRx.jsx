import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import { useParams, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getPrescriptionPrint } from '../api';
import { Stethoscope, MapPin, Phone } from 'lucide-react';

export default function PrintRx() {
    // `id` is the REAL prescription id — data comes from a tenant-scoped
    // server DTO, never from stale sessionStorage PHI.
    const { id } = useParams();
    const navigate = useNavigate();
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const dateLocale = isRtl ? 'ar-EG' : 'en-US';
    const [data, setData] = useState(null);
    const [error, setError] = useState(null);

    useEffect(() => {
        let cancelled = false;
        getPrescriptionPrint(id)
            .then((res) => {
                if (cancelled) return;
                setData(res.data);
                setTimeout(() => window.print(), 1000);
            })
            .catch((err) => {
                if (!cancelled) {
                    logger.error('Failed to fetch prescription print data', err);
                    setError(t('print_rx.error_load'));
                }
            });
        return () => { cancelled = true; };
    }, [id, t]);

    if (error) return <div className="p-10 text-center text-red-600" dir={isRtl ? 'rtl' : 'ltr'}>{error}</div>;
    if (!data) return <div className="p-10 text-center text-slate-500" dir={isRtl ? 'rtl' : 'ltr'}>{t('print_rx.loading')}</div>;

    const { prescription, patient, clinic } = data;
    const medications = JSON.parse(prescription.medications || '[]');
    return (
        <div className="print-light-surface min-h-screen bg-white p-4 font-['Cairo'] text-slate-900 dark:text-slate-900 sm:p-10" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="relative mx-auto flex min-h-[90vh] max-w-2xl flex-col overflow-hidden border-2 border-slate-900 p-8">
                {/* Header */}
                <div className="mb-8 flex items-start justify-between border-b-2 border-slate-900 pb-6">
                    <div>
                        <h1 className="mb-1 text-3xl font-extrabold text-slate-900">{clinic.doctor_name || t('print_rx.default_doctor')}</h1>
                        <p className="text-lg font-bold text-primary">{clinic.doctor_title || t('print_rx.default_specialty')}</p>
                    </div>
                    <div className="flex h-14 w-14 items-center justify-center rounded-card bg-primary/10 text-primary">
                        <Stethoscope size={32} aria-hidden="true" />
                    </div>
                </div>
                {/* Patient Info Bar */}
                <div className="mb-10 flex items-center justify-between rounded-card border border-slate-200 bg-slate-50 p-4">
                    <div className="flex gap-4">
                        <span className="font-bold text-slate-500">{t('print_rx.patient_name')}</span>
                        <span className="font-bold text-slate-900">{patient.name}</span>
                    </div>
                    <div className="flex gap-4">
                        <span className="font-bold text-slate-500">{t('print_rx.date')}</span>
                        <span className="font-bold tabular-nums text-slate-900">{new Date(prescription.date).toLocaleDateString(dateLocale)}</span>
                    </div>
                </div>
                {/* RX Symbol Area */}
                <div className="mb-6">
                    <span className="font-serif text-6xl text-slate-900 opacity-20">℞</span>
                </div>
                {/* Medications List */}
                <div className="flex-1 space-y-8 px-6">
                    {medications.map((med, index) => (
                        <div key={index} className="border-b border-slate-100 pb-4 last:border-0">
                            <h3 className="mb-2 text-start text-xl font-bold text-slate-900" dir="auto">{med.name}</h3>
                            <p className="me-4 flex items-center gap-2 text-slate-600">
                                <span>-</span>
                                <span>{med.dose}</span>
                            </p>
                        </div>
                    ))}
                </div>
                {/* Doctor's Notes */}
                {prescription.notes && (
                    <div className="mt-10 rounded-lg border-e-4 border-yellow-400 bg-yellow-50/50 p-4">
                        <h4 className="mb-1 text-sm font-bold text-slate-700">{t('print_rx.notes_title')}</h4>
                        <p className="text-slate-600">{prescription.notes}</p>
                    </div>
                )}
                {/* Footer Signature */}
                <div className="mt-auto flex justify-end pt-10">
                    <div className="w-48 text-center">
                        <div className="mb-2 h-px bg-slate-300"></div>
                        <p className="text-sm font-bold text-slate-500">{t('print_rx.signature')}</p>
                    </div>
                </div>
                {/* Contact Info Footer */}
                {(clinic.clinic_address || clinic.clinic_phone) && (
                    <div className="mt-10 flex flex-wrap justify-center gap-x-10 gap-y-2 border-t border-slate-200 pt-6 text-sm text-slate-500">
                        {clinic.clinic_phone && (
                            <div className="flex items-center gap-2">
                                <Phone size={14} className="text-primary" aria-hidden="true" />
                                <span dir="ltr" className="tabular-nums">{clinic.clinic_phone}</span>
                            </div>
                        )}
                        {clinic.clinic_address && (
                            <div className="flex items-center gap-2">
                                <MapPin size={14} className="text-primary" aria-hidden="true" />
                                <span>{clinic.clinic_address}</span>
                            </div>
                        )}
                    </div>
                )}
            </div>
            {/* Print Instructions Hide on Print */}
            <div className="mt-8 flex flex-col items-center gap-4 text-center print:hidden">
                <p className="text-slate-500">{t('print_rx.preview_notice')}</p>
                <div className="flex gap-4">
                    <button
                        type="button"
                        onClick={() => window.print()}
                        className="rounded-control bg-primary-700 px-8 py-3 font-bold text-white transition-colors hover:bg-primary-800"
                    >
                        {t('print_rx.reprint')}
                    </button>
                    <button
                        type="button"
                        onClick={() => {
                            if (window.opener) {
                                window.close();
                            } else {
                                navigate(-1);
                            }
                        }}
                        className="rounded-control bg-slate-100 px-8 py-3 font-bold text-slate-700 transition-colors hover:bg-slate-200"
                    >
                        {window.opener ? t('print_rx.close_window') : t('print_rx.back_to_patient')}
                    </button>
                </div>
            </div>
        </div>
    );
}
