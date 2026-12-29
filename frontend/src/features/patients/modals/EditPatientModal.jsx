import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { getDoctors } from '@/api';
import { useAuthStore } from '@/store/auth.store';
import { Button, Input, Modal, Select } from '@/shared/ui';
import PriceListSelector from '@/shared/ui/PriceListSelector';
import { formatApiError } from '@/utils/formatApiError';
import {
    buildDirtyPatientPayload,
    buildPatientEditSnapshot,
    normalizePatientVersion,
} from '@/features/patients/utils/patientUpdatePayload';

const NON_CLINICAL_ROLES = new Set([
    'receptionist',
    'assistant',
    'nurse',
    'accountant',
    'manager',
]);

const MEDICAL_CONDITION_KEYS = [
    'none',
    'diabetes',
    'hypertension',
    'heart_disease',
    'allergy',
    'blood_thinners',
    'hepatitis_c',
    'thyroid',
    'pregnancy',
    'smoking',
];

const FIELD_LABEL_KEYS = {
    name: 'patients.form.name_label',
    age: 'patients.form.age_label',
    phone: 'patients.form.phone_label',
    address: 'patients.form.address_label',
    medical_history: 'patients.form.medical_history',
    date_of_birth: 'patients.date_of_birth',
    default_price_list_id: 'patient_details.edit_modal.price_list_label',
    assigned_doctor_id: 'patient_details.edit_modal.doctor_label',
};

export default function EditPatientModal({ isOpen, onClose, onSave, initialData, onReloadLatest }) {
    const { t } = useTranslation();
    const userRole = useAuthStore((s) => s.user?.role);
    const canEditClinical = !userRole || !NON_CLINICAL_ROLES.has(String(userRole).toLowerCase());
    const [formData, setFormData] = useState({});
    const [hasExactDob, setHasExactDob] = useState(false);
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [isReloading, setIsReloading] = useState(false);
    const [formError, setFormError] = useState('');
    const [conflictState, setConflictState] = useState(null);
    const [unsavedDraftReview, setUnsavedDraftReview] = useState(null);
    const initSnapshotRef = useRef({ open: false, patientId: null });
    const baselineRef = useRef(null);
    const sessionGenRef = useRef(0);
    const editGenRef = useRef(0);
    const reloadGenRef = useRef(0);
    const submitGenRef = useRef(0);
    const inFlightReloadRef = useRef(false);
    const inFlightSubmitRef = useRef(false);
    const isFormLocked = isReloading || isSubmitting;
    const todayIso = new Date().toISOString().split('T')[0];

    const doctorsQuery = useQuery({
        queryKey: ['doctors', 'patient-edit-form'],
        queryFn: async () => {
            const res = await getDoctors();
            return res.data || [];
        },
        enabled: isOpen,
        staleTime: 5 * 60 * 1000,
    });

    // Invalidate any in-flight reload/submit completions on unmount.
    useEffect(() => () => {
        sessionGenRef.current += 1;
        reloadGenRef.current += 1;
        submitGenRef.current += 1;
        inFlightReloadRef.current = false;
        inFlightSubmitRef.current = false;
    }, []);

    useEffect(() => {
        if (!isOpen) {
            if (initSnapshotRef.current.open || inFlightReloadRef.current || inFlightSubmitRef.current) {
                sessionGenRef.current += 1;
                reloadGenRef.current += 1;
                submitGenRef.current += 1;
            }
            initSnapshotRef.current = { open: false, patientId: null };
            baselineRef.current = null;
            inFlightReloadRef.current = false;
            inFlightSubmitRef.current = false;
            setIsReloading(false);
            setIsSubmitting(false);
            setFormError('');
            setConflictState(null);
            setUnsavedDraftReview(null);
            return;
        }
        if (initialData) {
            const patientId = initialData.id ?? null;
            const prev = initSnapshotRef.current;
            // Only hydrate form state & original version snapshot when the modal opens or
            // switches patients. Never rebind stale dirty fields to a background-refetched version.
            if (prev.open && prev.patientId === patientId) {
                return;
            }
            sessionGenRef.current += 1;
            reloadGenRef.current += 1;
            submitGenRef.current += 1;
            inFlightReloadRef.current = false;
            inFlightSubmitRef.current = false;
            initSnapshotRef.current = { open: true, patientId };
            const snapshot = buildPatientEditSnapshot(initialData);
            baselineRef.current = snapshot;
            setIsReloading(false);
            setIsSubmitting(false);
            setHasExactDob(snapshot.hasExactDob);
            setFormData(snapshot.formData);
            setFormError('');
            setConflictState(null);
            setUnsavedDraftReview(null);
        }
    }, [isOpen, initialData]);

    const updateFormField = (field, value) => {
        editGenRef.current += 1;
        setFormData((prev) => ({ ...prev, [field]: value }));
    };

    const toggleMedicalCondition = (conditionKey) => {
        const condition = t(`patients.medical_conditions.${conditionKey}`);
        const none = t('patients.medical_conditions.none');
        const separator = t('common.separator', '، ');
        editGenRef.current += 1;

        if (conditionKey === 'none') {
            setFormData((prev) => ({ ...prev, medical_history: none }));
            return;
        }

        let current = formData.medical_history
            ? String(formData.medical_history).split(separator).map((item) => item.trim()).filter(Boolean)
            : [];
        current = current.filter((item) => item !== none);
        current = current.includes(condition)
            ? current.filter((item) => item !== condition)
            : [...current, condition];
        setFormData((prev) => ({ ...prev, medical_history: current.join(separator) }));
    };

    const handleReloadLatest = async () => {
        if (!initialData?.id || inFlightReloadRef.current || inFlightSubmitRef.current) return;
        const expectedPatientId = initialData.id;
        const capturedSessionGen = sessionGenRef.current;
        const capturedEditGen = editGenRef.current;
        reloadGenRef.current += 1;
        const capturedReloadGen = reloadGenRef.current;
        inFlightReloadRef.current = true;

        const isStaleSessionOrReload = () => (
            sessionGenRef.current !== capturedSessionGen
            || reloadGenRef.current !== capturedReloadGen
        );

        const { dirtyFields } = buildDirtyPatientPayload({
            formData,
            hasExactDob,
            baseline: baselineRef.current,
            canEditClinical,
        });
        setIsReloading(true);
        setFormError('');
        try {
            let latestPatient = null;
            if (typeof onReloadLatest === 'function') {
                const res = await Promise.resolve(onReloadLatest());
                if (isStaleSessionOrReload()) return;
                if (res?.isError) {
                    throw res.error || new Error(t('common.error_occurred', 'Something went wrong while loading'));
                }
                latestPatient = res?.data?.data ?? res?.data ?? null;
            } else {
                const { getPatient } = await import('@/api');
                if (isStaleSessionOrReload()) return;
                const res = await getPatient(expectedPatientId);
                if (isStaleSessionOrReload()) return;
                latestPatient = res?.data?.data ?? res?.data ?? null;
            }

            if (isStaleSessionOrReload()) return;
            // Hard guard: if user edited while reload was in flight, never overwrite newer edits or auto-merge.
            if (editGenRef.current !== capturedEditGen) return;

            const isValidPayload = (
                latestPatient
                && typeof latestPatient === 'object'
                && latestPatient.id !== null
                && latestPatient.id !== undefined
                && String(latestPatient.id) === String(expectedPatientId)
                && normalizePatientVersion(latestPatient.version) !== null
            );
            if (!isValidPayload) {
                setFormError(
                    t(
                        'patient_details.edit_modal.reload_invalid_error',
                        'Could not verify the reloaded patient record. Your draft and original version were kept unchanged.',
                    ),
                );
                return;
            }

            const freshSnapshot = buildPatientEditSnapshot(latestPatient);
            baselineRef.current = freshSnapshot;
            setHasExactDob(freshSnapshot.hasExactDob);
            setFormData(freshSnapshot.formData);
            setConflictState(null);
            setUnsavedDraftReview((prev) => {
                if (Object.keys(dirtyFields).length === 0) return prev;
                return prev ? { ...prev, ...dirtyFields } : dirtyFields;
            });
        } catch (error) {
            if (isStaleSessionOrReload()) return;
            setFormError(
                formatApiError(
                    error,
                    error?.message || t('common.error_occurred', 'Something went wrong while loading'),
                ),
            );
        } finally {
            if (!isStaleSessionOrReload()) {
                inFlightReloadRef.current = false;
                setIsReloading(false);
            }
        }
    };

    const handleSubmit = async (event) => {
        event.preventDefault();
        if (inFlightSubmitRef.current || inFlightReloadRef.current) return;
        setFormError('');
        const trimmedName = formData.name?.trim() || '';
        if (!trimmedName) {
            setFormError(t('patients.form.name_required', 'Patient name is required'));
            return;
        }
        if (hasExactDob && formData.date_of_birth && formData.date_of_birth > todayIso) {
            setFormError(t('patients.form.future_dob_error'));
            return;
        }

        const { payload, dirtyFields } = buildDirtyPatientPayload({
            formData,
            hasExactDob,
            baseline: baselineRef.current,
            canEditClinical,
        });

        if (Object.keys(dirtyFields).length === 0) {
            if (!conflictState) {
                onClose?.();
            }
            return;
        }

        const capturedSessionGen = sessionGenRef.current;
        submitGenRef.current += 1;
        const capturedSubmitGen = submitGenRef.current;
        inFlightSubmitRef.current = true;
        const isStaleSubmit = () => (
            sessionGenRef.current !== capturedSessionGen
            || submitGenRef.current !== capturedSubmitGen
        );

        setIsSubmitting(true);
        try {
            await Promise.resolve(onSave(payload));
            if (isStaleSubmit()) return;
            setConflictState(null);
            setUnsavedDraftReview(null);
        } catch (error) {
            if (isStaleSubmit()) return;
            const status = error?.response?.status;
            const detail = error?.response?.data?.detail;
            const code = detail && typeof detail === 'object' ? detail.code : null;
            if (status === 409 && (code === 'patient_version_conflict' || detail?.current_version != null)) {
                setConflictState({
                    kind: 'conflict',
                    currentVersion: detail?.current_version ?? null,
                });
            } else if (status === 428 && code === 'patient_version_required') {
                setConflictState({
                    kind: 'version_required',
                    currentVersion: null,
                });
            } else {
                setFormError(
                    formatApiError(
                        error,
                        error?.message || t('common.error_occurred', 'Something went wrong while saving'),
                    ),
                );
            }
        } finally {
            if (!isStaleSubmit()) {
                inFlightSubmitRef.current = false;
                setIsSubmitting(false);
            }
        }
    };

    const doctorOptions = (doctorsQuery.data || []).map((doctor) => ({
        value: String(doctor.id),
        label: `${t('common.doctor_prefix', 'د.')} ${doctor.full_name || doctor.username}`,
    }));

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            title={t('patient_details.edit_modal.title')}
            size="lg"
        >
            <form onSubmit={handleSubmit} noValidate aria-busy={isFormLocked} className="space-y-4">
                {conflictState && (
                    <div
                        role="alert"
                        aria-live="assertive"
                        data-testid="patient-version-conflict-banner"
                        className="space-y-2 rounded-control border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-900 dark:text-amber-200"
                    >
                        <p className="font-bold">
                            {t('patient_details.edit_modal.conflict_title', 'Record updated elsewhere')}
                        </p>
                        <p>
                            {conflictState.kind === 'version_required'
                                ? t(
                                    'patient_details.edit_modal.version_required_error',
                                    'A current record version is required before saving. Reload the latest record to review changes.',
                                )
                                : (conflictState.currentVersion != null
                                    ? t(
                                        'patient_details.edit_modal.conflict_message',
                                        {
                                            version: conflictState.currentVersion,
                                            defaultValue: 'This patient record was updated to version {{version}} by another user. Your unsaved changes were kept and were not saved. Reload to review the latest record before saving again.',
                                        },
                                    )
                                    : t(
                                        'patient_details.edit_modal.conflict_message_generic',
                                        'This patient record was updated by another user. Your unsaved changes were kept and were not saved. Reload to review the latest record before saving again.',
                                    ))}
                        </p>
                        <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            isLoading={isReloading}
                            disabled={isFormLocked}
                            onClick={handleReloadLatest}
                            data-testid="patient-conflict-reload-btn"
                        >
                            {isReloading
                                ? t('patient_details.edit_modal.reloading_latest', 'Reloading latest record...')
                                : t('patient_details.edit_modal.reload_latest', 'Reload and review latest record')}
                        </Button>
                    </div>
                )}
                {unsavedDraftReview && (
                    <div
                        role="status"
                        aria-live="polite"
                        data-testid="patient-conflict-draft-review"
                        className="space-y-2 rounded-control border border-sky-500/30 bg-sky-500/10 p-3 text-sm text-sky-900 dark:text-sky-100"
                    >
                        <div className="flex items-start justify-between gap-2">
                            <div>
                                <p className="font-bold">
                                    {t('patient_details.edit_modal.unsaved_draft_title', 'Your previous unsaved edits')}
                                </p>
                                <p className="text-xs opacity-90">
                                    {t(
                                        'patient_details.edit_modal.unsaved_draft_hint',
                                        'The latest record has been loaded without overwriting your changes. Review carefully and re-enter only what you still want to update.',
                                    )}
                                </p>
                            </div>
                            <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                onClick={() => setUnsavedDraftReview(null)}
                            >
                                {t('patient_details.edit_modal.dismiss_draft_review', 'Dismiss')}
                            </Button>
                        </div>
                        <dl className="space-y-1 text-xs">
                            {Object.entries(unsavedDraftReview).map(([field, val]) => (
                                <div key={field} className="flex flex-wrap gap-1">
                                    <dt className="font-semibold">
                                        {t(FIELD_LABEL_KEYS[field] || field, field)}:
                                    </dt>
                                    <dd dir="auto" className="break-words">
                                        {val === null || val === undefined || val === ''
                                            ? t('patient_details.edit_modal.empty_value', '(empty)')
                                            : String(val)}
                                    </dd>
                                </div>
                            ))}
                        </dl>
                    </div>
                )}
                {formError && (
                    <p role="alert" className="rounded-control border border-rose-500/20 bg-rose-500/10 p-3 text-sm font-semibold text-rose-600 dark:text-rose-400">
                        {formError}
                    </p>
                )}
                <Input
                    label={t('patients.form.name_label')}
                    value={formData.name || ''}
                    disabled={isFormLocked}
                    onChange={(e) => {
                        updateFormField('name', e.target.value);
                        if (formError) setFormError('');
                    }}
                    required
                    dir="auto"
                />

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <Input
                        label={t('patients.form.age_label')}
                        type="number"
                        inputMode="numeric"
                        min="0"
                        max="120"
                        value={formData.age ?? ''}
                        onChange={(e) => updateFormField('age', e.target.value)}
                        disabled={hasExactDob || isFormLocked}
                    />
                    <Input
                        label={t('patients.form.phone_label')}
                        type="tel"
                        inputMode="tel"
                        value={formData.phone || ''}
                        disabled={isFormLocked}
                        onChange={(e) => updateFormField('phone', e.target.value)}
                        dir="ltr"
                    />
                </div>

                <div className="rounded-control border border-border bg-surface-subtle p-3">
                    <label className="flex cursor-pointer items-center gap-3 text-sm font-semibold text-text-secondary">
                        <input
                            type="checkbox"
                            checked={hasExactDob}
                            disabled={isFormLocked}
                            onChange={(e) => {
                                editGenRef.current += 1;
                                setHasExactDob(e.target.checked);
                            }}
                            className="h-4 w-4 rounded border-border text-primary-700 focus:ring-focus"
                        />
                        {t('patients.exact_dob_known')}
                    </label>
                    {hasExactDob && (
                        <div className="mt-3">
                            <Input
                                label={t('patients.date_of_birth')}
                                type="date"
                                max={todayIso}
                                value={formData.date_of_birth || ''}
                                disabled={isFormLocked}
                                onChange={(e) => updateFormField('date_of_birth', e.target.value)}
                                required
                            />
                        </div>
                    )}
                    <p className="mt-2 text-xs text-text-muted">{t('patients.dob_hint')}</p>
                </div>

                <Input
                    label={t('patients.form.address_label')}
                    value={formData.address || ''}
                    disabled={isFormLocked}
                    onChange={(e) => updateFormField('address', e.target.value)}
                    dir="auto"
                />

                {canEditClinical && (
                <div className="space-y-2 rounded-control border border-border bg-surface-subtle p-3">
                    <label className="block text-type-label text-text-secondary" htmlFor="edit-patient-medical-history">
                        {t('patients.form.medical_history')}
                    </label>
                    <div className="flex flex-wrap gap-2">
                        {MEDICAL_CONDITION_KEYS.map((conditionKey) => {
                            const condition = t(`patients.medical_conditions.${conditionKey}`);
                            const currentHistory = String(formData.medical_history || '');
                            const isSelected = conditionKey === 'none'
                                ? currentHistory === condition
                                : currentHistory.includes(condition);
                            return (
                                <button
                                    key={conditionKey}
                                    type="button"
                                    disabled={isFormLocked}
                                    onClick={() => toggleMedicalCondition(conditionKey)}
                                    aria-pressed={isSelected}
                                    className={`rounded-control border px-3 py-1.5 text-xs font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${isSelected ? 'border-red-700 bg-red-700 text-white' : 'border-border bg-surface text-text-secondary hover:border-red-300'}`}
                                >
                                    {condition}
                                </button>
                            );
                        })}
                    </div>
                    <textarea
                        id="edit-patient-medical-history"
                        value={formData.medical_history || ''}
                        disabled={isFormLocked}
                        onChange={(e) => updateFormField('medical_history', e.target.value)}
                        placeholder={t('patients.form.other_notes')}
                        className="min-h-20 w-full resize-y rounded-control border border-border bg-input p-3 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus disabled:cursor-not-allowed disabled:opacity-60"
                        dir="auto"
                    />
                </div>
                )}

                <div className="rounded-control border border-border bg-surface-subtle p-3">
                    <label className="mb-2 block text-type-label text-text-secondary">
                        {t('patient_details.edit_modal.price_list_label')}
                    </label>
                    <PriceListSelector
                        value={formData.default_price_list_id ?? ''}
                        disabled={isFormLocked}
                        onChange={(val) => updateFormField('default_price_list_id', val)}
                    />
                    <p className="mt-1 text-xs text-text-muted">{t('patient_details.edit_modal.price_list_hint')}</p>
                </div>

                <div className="rounded-control border border-border bg-surface-subtle p-3">
                    <Select
                        id="edit-patient-doctor"
                        label={t('patient_details.edit_modal.doctor_label')}
                        help={t('patient_details.edit_modal.doctor_hint')}
                        value={formData.assigned_doctor_id ?? ''}
                        disabled={isFormLocked}
                        onChange={(e) => updateFormField('assigned_doctor_id', e.target.value)}
                        placeholder={t('patient_details.edit_modal.doctor_select')}
                        options={doctorOptions}
                    />
                </div>

                <div className="flex justify-end gap-3 border-t border-border pt-4">
                    <Button type="button" variant="secondary" onClick={onClose}>
                        {t('common.cancel')}
                    </Button>
                    <Button type="submit" variant="primary" isLoading={isSubmitting} disabled={isFormLocked}>
                        {t('patient_details.edit_modal.save_changes')}
                    </Button>
                </div>
            </form>
        </Modal>
    );
}
