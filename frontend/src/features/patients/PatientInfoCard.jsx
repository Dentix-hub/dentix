import { useEffect, useMemo, useState } from 'react';
import { Edit2, FileText, Hash, Plus, User as UserIcon, Phone, MapPin, Stethoscope } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { getPriceList } from '@/api';
import { Button } from '@/shared/ui';
import MedicalAlertBadge from './components/MedicalAlertBadge';

const PriceListBadge = ({ priceListId, t }) => {
    const [name, setName] = useState(null);
    const [isInsurance, setIsInsurance] = useState(false);

    useEffect(() => {
        if (!priceListId) return;
        getPriceList(priceListId)
            .then((res) => {
                setName(res.data.name);
                setIsInsurance(res.data.type === 'insurance');
            })
            .catch(() => setName(t('patientDetails.info_card.not_found')));
    }, [priceListId, t]);

    if (!priceListId) {
        return (
            <span className="inline-flex min-h-6 max-w-full items-center rounded-control border border-border bg-surface-subtle px-2.5 py-0.5 text-xs font-medium text-text-secondary">
                {t('patientDetails.info_card.basic_plan')}
            </span>
        );
    }

    return (
        <span className={`inline-flex min-h-6 max-w-full items-center gap-1 rounded-control border px-2.5 py-0.5 text-xs font-medium ${isInsurance
            ? 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-300'
            : 'border-primary-200 bg-primary-50 text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300'}`}>
            <span className="min-w-0 truncate">{name || t('common.loading', 'Loading...')}</span>
        </span>
    );
};

function calculateExactAge(dateOfBirth) {
    if (!dateOfBirth) return null;
    const dob = new Date(`${dateOfBirth}T00:00:00`);
    if (Number.isNaN(dob.getTime())) return null;
    const today = new Date();
    let age = today.getFullYear() - dob.getFullYear();
    const hasHadBirthday = today.getMonth() > dob.getMonth()
        || (today.getMonth() === dob.getMonth() && today.getDate() >= dob.getDate());
    if (!hasHadBirthday) age -= 1;
    return Math.max(0, age);
}

function getPatientInitials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (parts.length === 0) return '?';
    if (parts.length === 1) return parts[0].charAt(0).toUpperCase();
    return `${parts[0].charAt(0)}${parts[1].charAt(0)}`.toUpperCase();
}

const PatientInfoCard = ({ patient, onEdit, onPrescription, onNewAppointment }) => {
    const { t } = useTranslation();
    const computedAge = useMemo(() => {
        if (patient?.date_of_birth && patient?.date_of_birth_precision === 'exact') {
            return calculateExactAge(patient.date_of_birth);
        }
        return patient?.age || null;
    }, [patient?.date_of_birth, patient?.date_of_birth_precision, patient?.age]);

    if (!patient) return null;

    const hasMedicalAlert = Boolean(patient.medical_alert?.has_alert);
    const assignedDoctorName = patient.assigned_doctor_name || patient.assigned_doctor?.full_name;

    return (
        <section
            className={`flex min-w-0 flex-col gap-4 rounded-card border border-border bg-surface p-4 shadow-low sm:p-5 lg:flex-row lg:items-center lg:justify-between lg:gap-6 ${
                hasMedicalAlert ? 'border-s-4 border-s-amber-500' : ''
            }`}
        >
            <div className="flex min-w-0 items-start gap-3.5 sm:gap-4">
                <div
                    aria-hidden="true"
                    className="flex h-12 w-12 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-base font-bold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200"
                >
                    {getPatientInitials(patient.name)}
                </div>
                <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex min-w-0 flex-col items-start gap-2 min-[360px]:flex-row min-[360px]:flex-wrap min-[360px]:items-center min-[360px]:gap-2.5">
                        <h2 className="min-w-0 break-words text-xl font-bold tracking-tight text-text-primary sm:text-2xl" dir="auto">
                            {patient.name}
                        </h2>
                        <MedicalAlertBadge alert={patient.medical_alert} />
                        <PriceListBadge priceListId={patient.default_price_list_id} t={t} />
                    </div>

                    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5 text-xs font-medium text-text-secondary sm:gap-x-4 sm:text-sm">
                        <span dir="ltr" className="inline-flex min-h-6 items-center gap-1.5 tabular-nums">
                            <Hash size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                            <span className="break-all">{(() => {
                                const rawFile = Object.prototype.hasOwnProperty.call(patient, 'clinic_file_number')
                                    ? patient.clinic_file_number
                                    : patient.file_number;
                                return rawFile !== null && rawFile !== undefined && rawFile !== ''
                                    ? rawFile
                                    : t('patients.unassigned_file', 'غير مخصص');
                            })()}</span>
                        </span>
                        <span className="hidden text-border-strong md:block" aria-hidden="true">•</span>
                        <span className="inline-flex min-h-6 items-center gap-1.5 tabular-nums">
                            <UserIcon size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                            <span>{computedAge !== null ? t('patientDetails.info_card.age_years', { age: computedAge }) : t('patientDetails.info_card.age_unknown')}</span>
                        </span>
                        <span className="hidden text-border-strong md:block" aria-hidden="true">•</span>
                        <span dir="ltr" className="inline-flex min-h-6 max-w-full items-center gap-1.5 tabular-nums">
                            <Phone size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                            <span className="break-all">{patient.phone || t('patientDetails.info_card.no_phone')}</span>
                        </span>
                        {assignedDoctorName && (
                            <>
                                <span className="hidden text-border-strong md:block" aria-hidden="true">•</span>
                                <span className="inline-flex min-h-6 max-w-full items-center gap-1.5" dir="auto">
                                    <Stethoscope size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                                    <span className="min-w-0 break-words">
                                        {t('patients.assigned_doctor')}: <strong className="font-semibold text-text-primary">{assignedDoctorName}</strong>
                                    </span>
                                </span>
                            </>
                        )}
                        {patient.address && (
                            <>
                                <span className="hidden text-border-strong md:block" aria-hidden="true">•</span>
                                <span className="inline-flex min-w-0 max-w-full items-center gap-1.5" dir="auto">
                                    <MapPin size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                                    <span className="min-w-0 break-words">{patient.address}</span>
                                </span>
                            </>
                        )}
                    </div>
                </div>
            </div>

            <div className="grid w-full min-w-0 grid-cols-2 gap-2 sm:flex sm:w-auto sm:flex-wrap sm:items-center lg:min-w-fit">
                {onPrescription && (
                    <Button type="button" variant="secondary" size="sm" icon={FileText} onClick={onPrescription} className="min-h-10">
                        {t('patientDetails.info_card.prescription')}
                    </Button>
                )}
                {onEdit && (
                    <Button type="button" variant="secondary" size="sm" icon={Edit2} onClick={onEdit} className="min-h-10">
                        {t('patientDetails.info_card.edit_data')}
                    </Button>
                )}
                {onNewAppointment && (
                    <Button type="button" variant="primary" size="sm" icon={Plus} onClick={onNewAppointment} className="col-span-2 min-h-10 sm:col-span-1">
                        {t('patientDetails.info_card.new_appointment')}
                    </Button>
                )}
            </div>
        </section>
    );
};

export default PatientInfoCard;
