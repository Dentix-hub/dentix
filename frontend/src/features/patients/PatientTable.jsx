import { memo, useRef } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Archive, CalendarPlus, ExternalLink, MoreVertical, Phone, RefreshCw, RotateCcw, SearchX, UserRound, Users, MessageCircle } from 'lucide-react';
import { Button, DentixMenu, DentixMenuItem, DentixMenuSeparator, SkeletonBox } from '@/shared/ui';
import { useAuth } from '@/auth/useAuth';
import MedicalAlertBadge from './components/MedicalAlertBadge';
import { buildWhatsAppHref } from '@/utils/whatsapp';

const whatsappHref = (phone) => buildWhatsAppHref(phone);

function PatientIdentity({ patient }) {
    const { t } = useTranslation();
    const rawFile = Object.prototype.hasOwnProperty.call(patient, 'clinic_file_number')
        ? patient.clinic_file_number
        : patient.file_number;
    const fileLabel = rawFile !== null && rawFile !== undefined && rawFile !== ''
        ? `#${rawFile}`
        : t('patients.unassigned_file', 'غير مخصص');
    return (
        <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-sm font-semibold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200">
                {patient.name?.trim()?.charAt(0)?.toUpperCase() || '?'}
            </div>
            <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 flex-wrap">
                    <Link
                        to={`/patients/${patient.id}`}
                        className="block break-words font-semibold leading-snug text-text-primary hover:text-primary-700 dark:hover:text-primary-400 focus:outline-none focus:underline md:truncate"
                        dir="auto"
                    >
                        {patient.name}
                    </Link>
                    <MedicalAlertBadge alert={patient.medical_alert} />
                </div>
                <span className="text-xs text-text-muted tabular-nums md:hidden" dir="ltr">{fileLabel}</span>
            </div>
        </div>
    );
}

function RowActions({ patient, canArchive, onArchive, canRestore, onRestore, isArchived, align = 'end' }) {
    const { t } = useTranslation();
    const moreBtnRef = useRef(null);
    const waHref = whatsappHref(patient.phone);
    const hasSecondaryActions = Boolean(patient.phone || waHref || canArchive);
    return (
        <div className={`flex flex-wrap items-center gap-2 ${align === 'start' ? 'justify-start' : 'justify-end'}`}>
            {isArchived && canRestore && (
                <button
                    type="button"
                    onClick={() => onRestore?.(patient.id, patient.name)}
                    className="inline-flex min-h-11 items-center gap-1.5 rounded-control border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-sm font-semibold text-emerald-800 transition-colors hover:bg-emerald-100 focus:outline-none focus:ring-2 focus:ring-emerald-600/30 md:min-h-10 dark:border-emerald-800/60 dark:bg-emerald-950/30 dark:text-emerald-300 dark:hover:bg-emerald-950/50"
                >
                    <RotateCcw className="h-4 w-4" aria-hidden="true" />
                    {t('patients.restore_patient')}
                </button>
            )}
            <Link
                to={`/appointments?patient_id=${patient.id}`}
                className="flex h-11 w-11 md:h-10 md:w-10 items-center justify-center rounded-lg text-text-muted hover:bg-surface-hover hover:text-primary-700 dark:hover:text-primary-400 focus:outline-none focus:ring-2 focus:ring-primary-700/30"
                aria-label={t('patients.new_appointment')}
                title={t('patients.new_appointment')}
            >
                <CalendarPlus className="h-4 w-4" aria-hidden="true" />
            </Link>
            <Link
                to={`/patients/${patient.id}`}
                className="flex h-11 w-11 md:h-10 md:w-10 items-center justify-center rounded-lg text-text-muted hover:bg-surface-hover hover:text-primary-700 dark:hover:text-primary-400 focus:outline-none focus:ring-2 focus:ring-primary-700/30"
                aria-label={t('patients.open_patient')}
                title={t('patients.open_patient')}
            >
                <ExternalLink className="h-4 w-4" aria-hidden="true" />
            </Link>
            {hasSecondaryActions && (
                <DentixMenu
                    trigger={
                        <button
                            ref={moreBtnRef}
                            type="button"
                            className="flex h-11 w-11 md:h-10 md:w-10 items-center justify-center rounded-lg text-text-muted hover:bg-surface-hover hover:text-text-primary focus:outline-none focus:ring-2 focus:ring-primary-700/30"
                            aria-label={t('common.more_actions', 'More actions')}
                            title={t('common.more_actions', 'More actions')}
                        >
                            <MoreVertical className="h-4 w-4" aria-hidden="true" />
                        </button>
                    }
                >
                    {patient.phone && (
                        <DentixMenuItem asChild>
                            <a href={`tel:${patient.phone}`} className="w-full">
                                <Phone className="h-4 w-4 text-text-muted" aria-hidden="true" />
                                <span>{t('patients.call_patient')}</span>
                            </a>
                        </DentixMenuItem>
                    )}
                    {waHref && (
                        <DentixMenuItem asChild>
                            <a href={waHref} target="_blank" rel="noopener noreferrer" className="w-full">
                                <MessageCircle className="h-4 w-4 text-emerald-700 dark:text-emerald-400" aria-hidden="true" />
                                <span>{t('patients.whatsapp_patient')}</span>
                            </a>
                        </DentixMenuItem>
                    )}
                    {(patient.phone || waHref) && canArchive && <DentixMenuSeparator />}
                    {canArchive && (
                        <DentixMenuItem
                            onSelect={() => {
                                moreBtnRef.current?.focus();
                                onArchive?.(patient.id, patient.name);
                            }}
                            className="text-amber-800 dark:text-amber-300 data-[highlighted]:bg-amber-50 dark:data-[highlighted]:bg-amber-950/30"
                        >
                            <Archive className="h-4 w-4" aria-hidden="true" />
                            <span>{t('patients.archive_patient')}</span>
                        </DentixMenuItem>
                    )}
                </DentixMenu>
            )}
        </div>
    );
}

function LoadingRows() {
    return (
        <div className="space-y-2 p-4">
            {Array.from({ length: 7 }).map((_, index) => (
                <SkeletonBox key={index} height="4rem" className="rounded-xl" />
            ))}
        </div>
    );
}

export default memo(function PatientTable({ patients, isLoading, isError, searchQuery, scope, onRetry, onArchive, canRestore, onRestore, onAdd, hasNextPage, isFetchingNextPage, onLoadMore }) {
    const { t } = useTranslation();
    const { user } = useAuth();
    const canArchive = ['admin', 'super_admin'].includes(user?.role);
    const isArchived = scope === 'archived';

    if (isLoading) return <LoadingRows />;

    if (isError) {
        return (
            <div className="flex min-h-64 flex-col items-center justify-center gap-3 p-8 text-center">
                <RefreshCw className="h-8 w-8 text-red-500" />
                <h3 className="font-bold text-text-primary">{t('patients.load_error')}</h3>
                <p className="max-w-md text-sm text-text-muted">{t('patients.load_error_hint')}</p>
                <Button variant="secondary" onClick={onRetry}>{t('common.retry')}</Button>
            </div>
        );
    }

    if (!patients?.length) {
        const searching = Boolean(searchQuery);
        return (
            <div className="flex min-h-72 flex-col items-center justify-center gap-3 p-8 text-center">
                <div className="rounded-card bg-surface-subtle p-3.5 text-text-muted">
                    {searching ? <SearchX className="h-7 w-7" /> : <Users className="h-7 w-7" />}
                </div>
                <h3 className="text-lg font-bold text-text-primary">
                    {searching ? t('patients.no_search_results') : t('patients.empty_state.title')}
                </h3>
                <p className="max-w-lg text-sm text-text-muted">
                    {searching ? t('patients.no_search_results_hint') : t('patients.empty_state.desc')}
                </p>
                <Button onClick={onAdd}>{t('patients.add_new')}</Button>
            </div>
        );
    }

    return (
        <>
            <div className="hidden overflow-x-auto md:block">
                <table className="w-full border-collapse text-start">
                    <thead className="bg-surface-subtle text-xs font-medium text-text-muted">
                        <tr>
                            <th scope="col" className="px-5 py-3 text-start">{t('patients.patient')}</th>
                            <th scope="col" className="px-5 py-3 text-start">{t('patients.file_number')}</th>
                            <th scope="col" className="px-5 py-3 text-start">{t('patients.form.age_label')}</th>
                            <th scope="col" className="px-5 py-3 text-start">{t('patients.form.phone_label')}</th>
                            <th scope="col" className="px-5 py-3 text-start">{t('patients.assigned_doctor')}</th>
                            <th scope="col" className="px-5 py-3 text-end">{t('common.actions')}</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                        {patients.map((patient) => (
                            <tr key={patient.id} className="transition-colors hover:bg-surface-hover/50">
                                <td className="px-5 py-3"><PatientIdentity patient={patient} /></td>
                                <td className="px-5 py-3 text-sm font-medium text-text-secondary tabular-nums"><span dir="ltr">{(() => {
                                    const rawFile = Object.prototype.hasOwnProperty.call(patient, 'clinic_file_number')
                                        ? patient.clinic_file_number
                                        : patient.file_number;
                                    return rawFile !== null && rawFile !== undefined && rawFile !== ''
                                        ? `#${rawFile}`
                                        : t('patients.unassigned_file', 'غير مخصص');
                                })()}</span></td>
                                <td className="px-5 py-3 text-sm text-text-secondary tabular-nums">{patient.age ? t('patientDetails.info_card.age_years', { age: patient.age }) : '—'}</td>
                                <td className="px-5 py-3 text-sm text-text-secondary tabular-nums"><span dir="ltr">{patient.phone || '—'}</span></td>
                                <td className="px-5 py-3 text-sm text-text-secondary">{patient.assigned_doctor_name || '—'}</td>
                                <td className="px-5 py-3"><RowActions patient={patient} canArchive={canArchive && !isArchived} onArchive={onArchive} canRestore={canRestore} onRestore={onRestore} isArchived={isArchived} /></td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>

            <div className="divide-y divide-border md:hidden">
                {patients.map((patient) => (
                    <article
                        key={patient.id}
                        className={`p-4 transition-colors ${patient.medical_alert?.has_alert ? (patient.medical_alert?.kinds?.includes('pregnancy') && patient.medical_alert?.kinds?.length === 1 ? 'border-s-4 border-s-rose-400 bg-rose-50/10' : 'border-s-4 border-s-amber-400 bg-amber-50/10') : ''}`}
                    >
                        <PatientIdentity patient={patient} />
                        <div className="mt-3 ms-[3rem] flex flex-wrap gap-x-4 gap-y-1 text-xs text-text-muted tabular-nums">
                            {patient.age ? <span>{t('patientDetails.info_card.age_years', { age: patient.age })}</span> : null}
                            {patient.phone ? <span dir="ltr">{patient.phone}</span> : null}
                            {patient.assigned_doctor_name ? <span className="inline-flex items-center gap-1"><UserRound className="h-3 w-3" />{patient.assigned_doctor_name}</span> : null}
                        </div>
                        <div className="mt-2 ms-[3rem] border-t border-border/60 pt-2">
                            <RowActions patient={patient} canArchive={canArchive && !isArchived} onArchive={onArchive} canRestore={canRestore} onRestore={onRestore} isArchived={isArchived} align="start" />
                        </div>
                    </article>
                ))}
            </div>

            {hasNextPage && (
                <div className="border-t border-border p-4 text-center">
                    <Button variant="secondary" onClick={onLoadMore} isLoading={isFetchingNextPage}>
                        {t('patients.load_more')}
                    </Button>
                </div>
            )}
        </>
    );
});
