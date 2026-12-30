import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeftRight, Percent, RotateCcw } from 'lucide-react';
import { Button, DateTimePicker, Input, Modal, PatientSelect, toast } from '@/shared/ui';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import { attachFinancialOpOptions } from '@/api/billing';
import { resolveExpectedClinicFileNumber } from '@/utils/patientIdentity';
import { getDoctors } from '@/api';
import { usePatients } from '@/hooks/usePatients';
import {
    useCreatePatientCreditTransfer,
    useCreatePatientGeneralDiscount,
    useCreatePatientRefund,
} from '@/hooks/usePatientDetails';
import { formatApiError } from '@/utils/formatApiError';

export default function PatientAccountAdjustmentModal({
    isOpen,
    mode,
    patientId,
    patient = undefined,
    summary,
    onClose,
}) {
    const { t } = useTranslation();
    const [amount, setAmount] = useState('');
    const [doctorId, setDoctorId] = useState('');
    const [destinationPatientId, setDestinationPatientId] = useState('');
    const [destinationPatient, setDestinationPatient] = useState(null);
    const [destinationExpectedFile, setDestinationExpectedFile] = useState(undefined);
    const [isDestResolving, setIsDestResolving] = useState(false);
    const [destinationDoctorId, setDestinationDoctorId] = useState('');
    const [date, setDate] = useState('');
    const [notes, setNotes] = useState('');
    const [fencedConfirmed, setFencedConfirmed] = useState(false);

    const activeOperation = mode === 'general_discount'
        ? 'adjustment.discount'
        : mode === 'refund'
            ? 'adjustment.refund'
            : 'adjustment.transfer';
    const activeTargetId = mode === 'transfer'
        ? `${patientId ?? ''}:${destinationPatientId ?? ''}`
        : (patientId ?? '__none__');
    const fencedOps = useFencedOperations({
        operation: activeOperation,
        targetId: activeTargetId,
    });

    const discountMutation = useCreatePatientGeneralDiscount();
    const refundMutation = useCreatePatientRefund();
    const transferMutation = useCreatePatientCreditTransfer();

    const { data: doctors = [] } = useQuery({
        queryKey: ['clinic-doctors'],
        queryFn: async () => {
            const res = await getDoctors();
            const payload = res?.data;
            if (Array.isArray(payload)) return payload;
            return payload?.doctors || payload?.data || [];
        },
        enabled: Boolean(isOpen),
        staleTime: 60 * 1000,
    });

    const { data: patients = [] } = usePatients({
        enabled: Boolean(isOpen && mode === 'transfer'),
    });

    const destinationOptions = useMemo(
        () =>
            (Array.isArray(patients) ? patients : []).filter(
                (p) => Number(p.id) !== Number(patientId),
            ),
        [patients, patientId],
    );

    useEffect(() => {
        if (!isOpen) return;
        setAmount('');
        setDoctorId(
            summary?.suggested_doctor_id ? String(summary.suggested_doctor_id) : '',
        );
        setDestinationPatientId('');
        setDestinationPatient(null);
        setDestinationExpectedFile(undefined);
        setDestinationDoctorId('');
        setDate('');
        setNotes('');
        setFencedConfirmed(false);
    }, [isOpen, mode, patientId, summary?.suggested_doctor_id]);

    useEffect(() => {
        setFencedConfirmed(false);
    }, [destinationPatientId]);

    const maxAmount = useMemo(() => {
        if (!summary || typeof summary !== 'object') return null;
        const raw = mode === 'general_discount' ? summary.net_invoiced : summary.net_paid;
        if (raw === null || raw === undefined || raw === '') return null;
        const parsed = Number(raw);
        return Number.isFinite(parsed) ? Math.max(0, parsed) : null;
    }, [mode, summary]);

    const isSubmitting =
        discountMutation.isPending ||
        refundMutation.isPending ||
        transferMutation.isPending;

    const titleMap = {
        general_discount: t(
            'patientDetails.billing.adjustments.modal.discount_title',
            'Apply General Account Discount',
        ),
        refund: t(
            'patientDetails.billing.adjustments.modal.refund_title',
            'Record Patient Cash Refund',
        ),
        transfer: t(
            'patientDetails.billing.adjustments.modal.transfer_title',
            'Transfer Credit to Another Patient',
        ),
    };

    const IconComponent =
        mode === 'general_discount'
            ? Percent
            : mode === 'refund'
              ? RotateCcw
              : ArrowLeftRight;

    const handleSubmit = async (event) => {
        event.preventDefault();
        if (maxAmount === null) {
            toast.error(
                t(
                    'patientDetails.billing.summary_error_title',
                    'تعذّر تحميل ملخص حساب المريض',
                ),
            );
            return;
        }
        const parsedAmount = Number(amount);
        if (!Number.isFinite(parsedAmount) || parsedAmount <= 0) {
            toast.error(
                t(
                    'patientDetails.billing.adjustments.errors.invalid_amount',
                    'Please enter an amount greater than zero',
                ),
            );
            return;
        }
        if (maxAmount !== null && parsedAmount > maxAmount + 0.001) {
            toast.error(
                t(
                    'patientDetails.billing.adjustments.errors.exceeds_cap',
                    'Amount exceeds the allowed limit for this patient account',
                ),
            );
            return;
        }

        const parsedDate = date ? String(date) : undefined;
        const trimmedNotes = notes.trim() || undefined;
        const sourceExpectedFile = resolveExpectedClinicFileNumber(patient);
        const identityEnforced = patient !== undefined;

        if (identityEnforced && sourceExpectedFile === undefined) {
            toast.error(
                t(
                    'patientDetails.billing.adjustments.errors.identity_unloaded',
                    'Unable to verify the patient clinic file number — please reload or re-select the patient',
                ),
            );
            return;
        }
        if (fencedOps.length > 0 && !fencedConfirmed) {
            return;
        }
        const opOptions = fencedOps.length > 0 && fencedConfirmed
            ? { confirmNewAfterFenced: true }
            : null;

        try {
            if (mode === 'general_discount') {
                const payload = {
                    patient_id: Number(patientId),
                    ...(sourceExpectedFile !== undefined
                        ? { expected_clinic_file_number: sourceExpectedFile }
                        : {}),
                    amount: parsedAmount,
                    doctor_id: doctorId ? Number(doctorId) : null,
                    date: parsedDate,
                    notes: trimmedNotes,
                };
                if (opOptions) attachFinancialOpOptions(payload, opOptions);
                await discountMutation.mutateAsync(payload);
            } else if (mode === 'refund') {
                const payload = {
                    patient_id: Number(patientId),
                    ...(sourceExpectedFile !== undefined
                        ? { expected_clinic_file_number: sourceExpectedFile }
                        : {}),
                    amount: parsedAmount,
                    doctor_id: doctorId ? Number(doctorId) : null,
                    date: parsedDate,
                    notes: trimmedNotes,
                };
                if (opOptions) attachFinancialOpOptions(payload, opOptions);
                await refundMutation.mutateAsync(payload);
            } else if (mode === 'transfer') {
                const destId = Number(destinationPatientId);
                if (!destId) {
                    toast.error(
                        t(
                            'patientDetails.billing.adjustments.errors.destination_required',
                            'Please select the destination patient',
                        ),
                    );
                    return;
                }
                if (destId === Number(patientId)) {
                    toast.error(
                        t(
                            'patientDetails.billing.adjustments.errors.same_patient',
                            'Cannot transfer credit to the same patient',
                        ),
                    );
                    return;
                }
                const matchedDest = destinationPatient
                    || destinationOptions.find((p) => Number(p.id) === destId)
                    || null;
                const resolvedDestExpectedFile = destinationExpectedFile !== undefined
                    ? destinationExpectedFile
                    : resolveExpectedClinicFileNumber(matchedDest);
                if (identityEnforced && resolvedDestExpectedFile === undefined) {
                    toast.error(
                        t(
                            'patientDetails.billing.adjustments.errors.identity_unloaded',
                            'Unable to verify the patient clinic file number — please reload or re-select the patient',
                        ),
                    );
                    return;
                }
                const payload = {
                    source_patient_id: Number(patientId),
                    ...(sourceExpectedFile !== undefined
                        ? { source_expected_clinic_file_number: sourceExpectedFile }
                        : {}),
                    destination_patient_id: destId,
                    ...(resolvedDestExpectedFile !== undefined
                        ? { destination_expected_clinic_file_number: resolvedDestExpectedFile }
                        : {}),
                    amount: parsedAmount,
                    source_doctor_id: doctorId ? Number(doctorId) : null,
                    destination_doctor_id: destinationDoctorId
                        ? Number(destinationDoctorId)
                        : null,
                    date: parsedDate,
                    notes: trimmedNotes,
                };
                if (opOptions) attachFinancialOpOptions(payload, opOptions);
                await transferMutation.mutateAsync(payload);
            }

            toast.success(
                t(
                    'patientDetails.billing.adjustments.success_saved',
                    'Account adjustment saved successfully',
                ),
            );
            onClose?.();
        } catch (err) {
            toast.error(
                formatApiError(
                    err,
                    t(
                        'patientDetails.billing.adjustments.errors.save_failed',
                        'Failed to save account adjustment',
                    ),
                ),
            );
        }
    };

    return (
        <Modal
            isOpen={Boolean(isOpen)}
            onClose={onClose}
            title={titleMap[mode] || titleMap.general_discount}
            size="md"
        >
            <form onSubmit={handleSubmit} className="space-y-4">
                <FencedOperationNotice
                    fencedOperations={fencedOps}
                    confirmed={fencedConfirmed}
                    onConfirmChange={setFencedConfirmed}
                    disabled={isSubmitting}
                />
                <div className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-700 dark:bg-slate-800/60">
                    <div className="flex items-center gap-2 text-xs font-bold text-slate-600 dark:text-slate-300">
                        <IconComponent className="h-4 w-4 text-primary" />
                        <span>
                            {mode === 'general_discount'
                                ? t(
                                      'patientDetails.billing.adjustments.max_invoiced_label',
                                      'Maximum Discountable Invoiced Balance',
                                  )
                                : t(
                                      'patientDetails.billing.adjustments.max_paid_label',
                                      'Available Net Paid Balance',
                                  )}
                        </span>
                    </div>
                    <span className="font-mono text-sm font-bold text-slate-800 dark:text-slate-100">
                        {maxAmount !== null ? maxAmount.toFixed(2) : '—'}
                    </span>
                </div>

                {mode === 'transfer' && (
                    <PatientSelect
                        mode="finance"
                        patients={destinationOptions}
                        value={destinationPatientId}
                        onChange={(e) => {
                            setDestinationPatientId(e?.target?.value || '');
                            setDestinationPatient(e?.target?.patient || null);
                            setDestinationExpectedFile(e?.target?.expected_clinic_file_number);
                        }}
                        onLoadingChange={setIsDestResolving}
                        label={t(
                            'patientDetails.billing.adjustments.destination_patient',
                            'Destination Patient (Recipient)',
                        )}
                        required
                    />
                )}

                <Input
                    type="number"
                    step="0.01"
                    min="0.01"
                    max={maxAmount !== null ? String(maxAmount) : undefined}
                    label={t('patientDetails.billing.adjustments.amount', 'Amount')}
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                    placeholder="0.00"
                    required
                />

                <div className="space-y-1.5">
                    <label
                        htmlFor="adjustment-doctor-select"
                        className="block text-sm font-bold text-text-primary"
                    >
                        {mode === 'transfer'
                            ? t(
                                  'patientDetails.billing.adjustments.source_doctor',
                                  'Source Doctor (Optional)',
                              )
                            : t(
                                  'patientDetails.billing.adjustments.doctor',
                                  'Doctor Commission Attribution (Optional)',
                              )}
                    </label>
                    <select
                        id="adjustment-doctor-select"
                        value={doctorId}
                        onChange={(e) => setDoctorId(e.target.value)}
                        className="w-full rounded-xl border border-border bg-surface px-3 py-2.5 text-sm font-semibold text-text-primary outline-none focus:ring-2 focus:ring-primary/20"
                    >
                        <option value="">
                            {t(
                                'patientDetails.billing.adjustments.no_doctor',
                                'None / Proportional',
                            )}
                        </option>
                        {doctors.map((doc) => (
                            <option key={doc.id} value={String(doc.id)}>
                                {doc.full_name || doc.username}
                            </option>
                        ))}
                    </select>
                </div>

                {mode === 'transfer' && (
                    <div className="space-y-1.5">
                        <label
                            htmlFor="adjustment-dest-doctor-select"
                            className="block text-sm font-bold text-text-primary"
                        >
                            {t(
                                'patientDetails.billing.adjustments.destination_doctor',
                                'Destination Doctor (Optional)',
                            )}
                        </label>
                        <select
                            id="adjustment-dest-doctor-select"
                            value={destinationDoctorId}
                            onChange={(e) => setDestinationDoctorId(e.target.value)}
                            className="w-full rounded-xl border border-border bg-surface px-3 py-2.5 text-sm font-semibold text-text-primary outline-none focus:ring-2 focus:ring-primary/20"
                        >
                            <option value="">
                                {t(
                                    'patientDetails.billing.adjustments.no_doctor',
                                    'None / Proportional',
                                )}
                            </option>
                            {doctors.map((doc) => (
                                <option key={doc.id} value={String(doc.id)}>
                                    {doc.full_name || doc.username}
                                </option>
                            ))}
                        </select>
                    </div>
                )}

                <DateTimePicker
                    label={t('patientDetails.billing.adjustments.date', 'Date & Time')}
                    value={date}
                    onChange={(val) =>
                        setDate(val?.target ? val.target.value : val || '')
                    }
                    mode="datetime"
                />

                <Input
                    label={t('patientDetails.billing.adjustments.notes', 'Reason / Notes')}
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    placeholder={t(
                        'patientDetails.billing.adjustments.notes_placeholder',
                        'Optional explanation for audit log...',
                    )}
                />

                <div className="flex justify-end gap-2 pt-2">
                    <Button type="button" variant="secondary" onClick={onClose}>
                        {t('common.cancel', 'Cancel')}
                    </Button>
                    <Button type="submit" disabled={isSubmitting || maxAmount === null || (mode === 'transfer' && (!destinationPatientId || isDestResolving)) || (fencedOps.length > 0 && !fencedConfirmed)}>
                        {isSubmitting
                            ? t('common.saving', 'Saving...')
                            : t('common.save', 'Save')}
                    </Button>
                </div>
            </form>
        </Modal>
    );
}
