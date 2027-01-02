import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getPrescriptionPrint } from '../api';
import { ContactLine, Letterhead, PrintDocument } from '../features/print/PrintDocument';

// PrescriptionCreate also accepts free text, strings in lists and a single
// medication object. Never infer a dose or silently skip an unreadable item.
function readMedications(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    let parsed;
    try {
        parsed = JSON.parse(value);
    } catch {
        const start = value.trimStart()[0];
        if (start === '[' || start === '{') return null;
        parsed = value;
    }
    const items = Array.isArray(parsed) ? parsed : [parsed];
    const medications = items.map(item => typeof item === 'string'
        ? { name: item }
        : { name: item?.name || item?.drug, dose: item?.dose });
    if (!medications.length || medications.some(({ name, dose }) =>
        typeof name !== 'string' || !name.trim() || (dose != null && typeof dose !== 'string')
    )) return null;
    return medications;
}

export default function PrintRx() {
    // `id` is the REAL prescription id — data comes from a tenant-scoped
    // server DTO, never from stale sessionStorage PHI.
    const { id } = useParams();
    return <DocumentForId key={id} id={id} />;
}

function DocumentForId({ id }) {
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
    const medications = readMedications(prescription.medications);
    const date = new Date(prescription.date);
    if (!medications || !patient.name?.trim() || !prescription.date || Number.isNaN(date.getTime())) {
        return <div role="alert" className="p-10 text-center text-red-600" dir={isRtl ? 'rtl' : 'ltr'}>{t('print_rx.error_load')}</div>;
    }
    const missingDose = medications.flatMap((med, index) => med.dose?.trim() ? [] : [index + 1]);
    const needsReview = !clinic.doctor_name?.trim() || missingDose.length > 0;
    const reviewNotice = needsReview && (
        <>
            <strong>{t('print_rx.review')}</strong>
            {!clinic.doctor_name?.trim() && <p>{t('print_rx.missing_doctor')}</p>}
            {missingDose.length > 0 && <p>{t('print_rx.missing_dose')} {missingDose.join(isRtl ? '، ' : ', ')}</p>}
        </>
    );

    return (
        <PrintDocument kind="rx" isRtl={isRtl} reviewNotice={reviewNotice}>
            <Letterhead
                name={clinic.doctor_name}
                subtitle={clinic.doctor_title}
                title={t('print_rx.title')}
                reference={<span className="rx-mark" aria-hidden="true">℞</span>}
            >
                <div>
                    <dt>{t('print_rx.patient_name')}</dt>
                    <dd><bdi>{patient.name}</bdi></dd>
                </div>
                <div>
                    <dt>{t('print_rx.date')}</dt>
                    <dd><bdi>{date.toLocaleDateString(dateLocale, { day: 'numeric', month: 'long', year: 'numeric' })}</bdi></dd>
                </div>
            </Letterhead>
            <ol className="rx-items">
                {medications.map((med, index) => (
                    <li key={index}>
                        <span className="rx-index" aria-hidden="true">{index + 1}</span>
                        <div className="rx-drug">
                            <h3><bdi>{med.name}</bdi></h3>
                            {med.dose?.trim() && (
                                <p><span>{t('print_rx.directions')}</span> <bdi>{med.dose}</bdi></p>
                            )}
                        </div>
                    </li>
                ))}
            </ol>
            <div className="doc-end">
                {prescription.notes && (
                    <section className="rx-notes">
                        <h3>{t('print_rx.notes_title')}</h3>
                        <p><bdi>{prescription.notes}</bdi></p>
                    </section>
                )}
                <div className="rx-signoff">
                    <div className="rx-signature">{t('print_rx.signature')}</div>
                    <ContactLine phone={clinic.clinic_phone} address={clinic.clinic_address} />
                </div>
            </div>
        </PrintDocument>
    );
}
