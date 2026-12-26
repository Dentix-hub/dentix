import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { getDoctors } from '@/api';
import { useAuthStore } from '@/store/auth.store';
import { Button, Input, Modal, Select } from '@/shared/ui';
import PriceListSelector from '@/shared/ui/PriceListSelector';
import { formatApiError } from '@/utils/formatApiError';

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

export default function EditPatientModal({ isOpen, onClose, onSave, initialData }) {
    const { t } = useTranslation();
    const userRole = useAuthStore((s) => s.user?.role);
    const canEditClinical = !userRole || !NON_CLINICAL_ROLES.has(String(userRole).toLowerCase());
    const [formData, setFormData] = useState({});
    const [hasExactDob, setHasExactDob] = useState(false);
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [formError, setFormError] = useState('');
    const initSnapshotRef = useRef({ open: false, patientId: null });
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

    useEffect(() => {
        if (!isOpen) {
            initSnapshotRef.current = { open: false, patientId: null };
            return;
        }
        if (initialData) {
            const patientId = initialData.id ?? null;
            const prev = initSnapshotRef.current;
            // Only hydrate form state when the modal opens or switches patients,
            // preserving unsaved edits across 409 version-conflict responses.
            if (prev.open && prev.patientId === patientId) {
                return;
            }
            initSnapshotRef.current = { open: true, patientId };
            const exactDobKnown = Boolean(
                initialData.date_of_birth
                && initialData.date_of_birth_precision === 'exact',
            );
            setHasExactDob(exactDobKnown);
            setFormData({
                name: initialData.name || '',
                age: initialData.age ?? '',
                phone: initialData.phone || '',
                address: initialData.address || '',
                medical_history: initialData.medical_history || '',
                date_of_birth: exactDobKnown ? initialData.date_of_birth : '',
                default_price_list_id: initialData.default_price_list_id ?? '',
                assigned_doctor_id: initialData.assigned_doctor_id ?? '',
            });
        }
    }, [isOpen, initialData]);

    const toggleMedicalCondition = (conditionKey) => {
        const condition = t(`patients.medical_conditions.${conditionKey}`);
        const none = t('patients.medical_conditions.none');
        const separator = t('common.separator', '، ');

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

    const parseOptionalInt = (val) => {
        if (val === '' || val === null || val === undefined) return null;
        const parsed = Number.parseInt(val, 10);
        return Number.isNaN(parsed) ? null : parsed;
    };

    const handleSubmit = async (event) => {
        event.preventDefault();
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
        const payload = {
            ...formData,
            name: trimmedName,
            phone: formData.phone?.trim() || '',
            address: formData.address?.trim() || '',
            age: parseOptionalInt(formData.age),
            assigned_doctor_id: parseOptionalInt(formData.assigned_doctor_id),
            default_price_list_id: parseOptionalInt(formData.default_price_list_id),
        };

        if (initialData?.version !== undefined && initialData?.version !== null) {
            payload.version = initialData.version;
        }

        if (canEditClinical) {
            payload.medical_history = formData.medical_history?.trim() || '';
        } else {
            delete payload.medical_history;
        }

        if (hasExactDob) {
            payload.date_of_birth = formData.date_of_birth?.trim() || null;
        } else if (initialData?.date_of_birth_precision === 'exact') {
            // Clearing an existing exact DOB is explicit: the user switched back to age-only mode.
            payload.date_of_birth = null;
        } else {
            delete payload.date_of_birth;
        }

        setIsSubmitting(true);
        try {
            await Promise.resolve(onSave(payload));
        } catch (error) {
            setFormError(
                formatApiError(
                    error,
                    error?.message || t('common.error_occurred', 'Something went wrong while saving'),
                ),
            );
        } finally {
            setIsSubmitting(false);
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
            <form onSubmit={handleSubmit} noValidate className="space-y-4">
                {formError && (
                    <p role="alert" className="rounded-control border border-rose-500/20 bg-rose-500/10 p-3 text-sm font-semibold text-rose-600 dark:text-rose-400">
                        {formError}
                    </p>
                )}
                <Input
                    label={t('patients.form.name_label')}
                    value={formData.name || ''}
                    onChange={(e) => {
                        setFormData({ ...formData, name: e.target.value });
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
                        onChange={(e) => setFormData({ ...formData, age: e.target.value })}
                        disabled={hasExactDob}
                    />
                    <Input
                        label={t('patients.form.phone_label')}
                        type="tel"
                        inputMode="tel"
                        value={formData.phone || ''}
                        onChange={(e) => setFormData({ ...formData, phone: e.target.value })}
                        dir="ltr"
                    />
                </div>

                <div className="rounded-control border border-border bg-surface-subtle p-3">
                    <label className="flex cursor-pointer items-center gap-3 text-sm font-semibold text-text-secondary">
                        <input
                            type="checkbox"
                            checked={hasExactDob}
                            onChange={(e) => setHasExactDob(e.target.checked)}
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
                                onChange={(e) => setFormData({ ...formData, date_of_birth: e.target.value })}
                                required
                            />
                        </div>
                    )}
                    <p className="mt-2 text-xs text-text-muted">{t('patients.dob_hint')}</p>
                </div>

                <Input
                    label={t('patients.form.address_label')}
                    value={formData.address || ''}
                    onChange={(e) => setFormData({ ...formData, address: e.target.value })}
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
                                    onClick={() => toggleMedicalCondition(conditionKey)}
                                    aria-pressed={isSelected}
                                    className={`rounded-control border px-3 py-1.5 text-xs font-semibold transition-colors ${isSelected ? 'border-red-700 bg-red-700 text-white' : 'border-border bg-surface text-text-secondary hover:border-red-300'}`}
                                >
                                    {condition}
                                </button>
                            );
                        })}
                    </div>
                    <textarea
                        id="edit-patient-medical-history"
                        value={formData.medical_history || ''}
                        onChange={(e) => setFormData({ ...formData, medical_history: e.target.value })}
                        placeholder={t('patients.form.other_notes')}
                        className="min-h-20 w-full resize-y rounded-control border border-border bg-input p-3 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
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
                        onChange={(val) => setFormData((prev) => ({ ...prev, default_price_list_id: val }))}
                    />
                    <p className="mt-1 text-xs text-text-muted">{t('patient_details.edit_modal.price_list_hint')}</p>
                </div>

                <div className="rounded-control border border-border bg-surface-subtle p-3">
                    <Select
                        id="edit-patient-doctor"
                        label={t('patient_details.edit_modal.doctor_label')}
                        help={t('patient_details.edit_modal.doctor_hint')}
                        value={formData.assigned_doctor_id ?? ''}
                        onChange={(e) => setFormData({ ...formData, assigned_doctor_id: e.target.value })}
                        placeholder={t('patient_details.edit_modal.doctor_select')}
                        options={doctorOptions}
                    />
                </div>

                <div className="flex justify-end gap-3 border-t border-border pt-4">
                    <Button type="button" variant="secondary" onClick={onClose}>
                        {t('common.cancel')}
                    </Button>
                    <Button type="submit" variant="primary" isLoading={isSubmitting}>
                        {t('patient_details.edit_modal.save_changes')}
                    </Button>
                </div>
            </form>
        </Modal>
    );
}
