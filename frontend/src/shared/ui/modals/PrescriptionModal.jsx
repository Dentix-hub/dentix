import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Star, Plus, Trash2 } from 'lucide-react';
import logger from '@/utils/logger';
import { getSavedMedications, evaluateMedicalAlerts, confirmMedicalAlert } from '@/api';
import MedicalAlertSafetyBanner from '@/features/patients/components/MedicalAlertSafetyBanner';
import MedicalAlertConfirmModal from '@/features/patients/components/MedicalAlertConfirmModal';
import { toast } from '@/shared/ui';
import Modal from '../Modal';
import Button from '../Button';

export default function PrescriptionModal({ isOpen, onClose, onPrint, patient = null }) {
    const { t } = useTranslation();
    const [drugs, setDrugs] = useState([{ name: '', dose: '' }]);
    const [notes, setNotes] = useState('');
    const [savedMeds, setSavedMeds] = useState([]);
    const [showSavedList, setShowSavedList] = useState(false);
    const [validationError, setValidationError] = useState('');
    const [medicalAlerts, setMedicalAlerts] = useState([]);
    const [confirmModalAlerts, setConfirmModalAlerts] = useState([]);
    const [pendingPrintPayload, setPendingPrintPayload] = useState(null);
    const [isConfirmingAlert, setIsConfirmingAlert] = useState(false);
    const evalSeqRef = useRef(0);
    const isConfirmingRef = useRef(false);

    const drugNamesKey = JSON.stringify(
        drugs.map((d) => (d?.name || '').trim()).filter(Boolean)
    );

    useEffect(() => {
        if (!isOpen) {
            evalSeqRef.current += 1;
            isConfirmingRef.current = false;
            setDrugs([{ name: '', dose: '' }]);
            setNotes('');
            setShowSavedList(false);
            setValidationError('');
            setMedicalAlerts([]);
            setConfirmModalAlerts([]);
            setPendingPrintPayload(null);
            return;
        }
        setValidationError('');
        setConfirmModalAlerts([]);
        setPendingPrintPayload(null);
        loadSavedMeds();
    }, [isOpen]);

    useEffect(() => {
        if (!isOpen || !patient?.id || !patient?.medical_alert?.has_alert) {
            evalSeqRef.current += 1;
            setMedicalAlerts([]);
            return undefined;
        }
        const drugNames = JSON.parse(drugNamesKey);
        const seq = ++evalSeqRef.current;
        let cancelled = false;

        const runEvaluate = () => {
            evaluateMedicalAlerts({
                patient_id: Number(patient.id),
                context: 'prescription',
                drug_names: drugNames,
            })
                .then((res) => {
                    if (cancelled || seq !== evalSeqRef.current) return;
                    const payload = res?.data || res;
                    setMedicalAlerts(payload?.enabled && Array.isArray(payload.alerts) ? payload.alerts : []);
                })
                .catch(() => {
                    if (cancelled || seq !== evalSeqRef.current) return;
                    if (drugNames.length === 0) setMedicalAlerts([]);
                });
        };

        if (drugNames.length === 0) {
            runEvaluate();
            return () => {
                cancelled = true;
            };
        }

        const timer = setTimeout(runEvaluate, 300);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }, [isOpen, patient?.id, patient?.medical_alert?.has_alert, patient?.medical_history, drugNamesKey]);

    const loadSavedMeds = async () => {
        try {
            const res = await getSavedMedications();
            setSavedMeds(Array.isArray(res.data) ? res.data : []);
        } catch (err) {
            logger.error('Failed to load saved medications', err);
        }
    };

    const handleAddDrug = () => {
        setDrugs((prev) => [...prev, { name: '', dose: '' }]);
    };

    const handleSelectSavedMed = (med) => {
        const lastDrug = drugs[drugs.length - 1];
        if (!lastDrug.name && !lastDrug.dose) {
            const newDrugs = [...drugs];
            newDrugs[drugs.length - 1] = { name: med.name, dose: med.default_dose };
            setDrugs(newDrugs);
        } else {
            setDrugs([...drugs, { name: med.name, dose: med.default_dose }]);
        }
        setShowSavedList(false);
    };

    const handlePrint = async () => {
        const validDrugs = drugs
            .map((d) => ({
                name: (d.name || '').trim(),
                dose: (d.dose || '').trim(),
            }))
            .filter((d) => d.name.length > 0);

        if (validDrugs.length === 0) {
            setValidationError(t('rx.validation_empty', 'يرجى إضافة دواء واحد على الأقل قبل الحفظ والطباعة'));
            return;
        }
        setValidationError('');
        const printPayload = { drugs: validDrugs, notes: notes.trim() };

        if (patient?.id && patient?.medical_alert?.has_alert) {
            try {
                const res = await evaluateMedicalAlerts({
                    patient_id: Number(patient.id),
                    context: 'prescription',
                    drug_names: validDrugs.map((d) => d.name),
                });
                const evalData = res?.data || res;
                const alerts = evalData?.enabled && Array.isArray(evalData.alerts) ? evalData.alerts : [];
                setMedicalAlerts(alerts);
                const requiresConfirm = alerts.filter((a) => a?.severity === 'CONFIRM');
                if (requiresConfirm.length > 0) {
                    setConfirmModalAlerts(requiresConfirm);
                    setPendingPrintPayload(printPayload);
                    return;
                }
            } catch {
                // Fail open gracefully when flag/endpoint is unavailable.
            }
        }

        onPrint(printPayload);
    };

    return (
        <>
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            title={t('rx.modal_title', 'كتابة روشتة طبية')}
            size="2xl"
        >
            <div className="space-y-4">
                <MedicalAlertSafetyBanner alerts={medicalAlerts} />
                {savedMeds.length > 0 && (
                    <div>
                        <button
                            type="button"
                            onClick={() => setShowSavedList((prev) => !prev)}
                            className="inline-flex min-h-10 items-center gap-2 rounded-control border border-amber-200 bg-amber-50 px-3 py-2 text-sm font-semibold text-amber-900 transition-colors hover:bg-amber-100 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-200 dark:hover:bg-amber-950/60"
                        >
                            <Star size={16} className="fill-amber-500 text-amber-600 dark:text-amber-400" aria-hidden="true" />
                            <span>
                                {showSavedList
                                    ? t('rx.saved_meds_hide', 'إخفاء الأدوية المحفوظة')
                                    : t('rx.saved_meds_show', 'اختر من الأدوية المحفوظة')}
                            </span>
                        </button>
                        {showSavedList && (
                            <div className="mt-2 grid max-h-44 grid-cols-1 gap-2 overflow-y-auto rounded-card border border-border bg-surface-subtle p-3 sm:grid-cols-2">
                                {savedMeds.map((med) => (
                                    <button
                                        type="button"
                                        key={med.id}
                                        onClick={() => handleSelectSavedMed(med)}
                                        className="flex flex-col items-start gap-1 rounded-control border border-transparent p-2 text-start transition-colors hover:border-border hover:bg-surface"
                                    >
                                        <span className="text-sm font-bold text-text-primary" dir="ltr">{med.name}</span>
                                        <span className="text-xs text-text-secondary">{med.default_dose}</span>
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>
                )}

                <div className="space-y-3">
                    {drugs.map((d, i) => (
                        <div key={i} className="flex flex-col gap-2 rounded-card border border-border bg-surface-subtle p-3 sm:flex-row sm:items-end">
                            <div className="min-w-0 flex-1 space-y-1">
                                <label htmlFor={`rx-drug-name-${i}`} className="block text-xs font-semibold text-text-secondary">
                                    {t('rx.drug_label', 'الدواء')}
                                </label>
                                <input
                                    id={`rx-drug-name-${i}`}
                                    value={d.name}
                                    onChange={(e) => {
                                        const next = [...drugs];
                                        next[i] = { ...next[i], name: e.target.value };
                                        setDrugs(next);
                                        if (validationError) setValidationError('');
                                    }}
                                    placeholder={t('rx.drug_placeholder', 'الدواء')}
                                    className="w-full rounded-control border border-border bg-input px-3 py-2.5 text-sm text-text-primary outline-none transition-colors focus:border-focus focus:ring-1 focus:ring-focus"
                                    dir="ltr"
                                />
                            </div>
                            <div className="w-full space-y-1 sm:w-1/3">
                                <label htmlFor={`rx-drug-dose-${i}`} className="block text-xs font-semibold text-text-secondary">
                                    {t('rx.dose_label', 'الجرعة')}
                                </label>
                                <input
                                    id={`rx-drug-dose-${i}`}
                                    value={d.dose}
                                    onChange={(e) => {
                                        const next = [...drugs];
                                        next[i] = { ...next[i], dose: e.target.value };
                                        setDrugs(next);
                                    }}
                                    placeholder={t('rx.dose_placeholder', 'الجرعة')}
                                    className="w-full rounded-control border border-border bg-input px-3 py-2.5 text-sm text-text-primary outline-none transition-colors focus:border-focus focus:ring-1 focus:ring-focus"
                                />
                            </div>
                            {drugs.length > 1 && (
                                <button
                                    type="button"
                                    onClick={() => setDrugs((prev) => prev.filter((_, idx) => idx !== i))}
                                    aria-label={t('rx.remove_drug', 'حذف الدواء')}
                                    title={t('rx.remove_drug', 'حذف الدواء')}
                                    className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center self-end rounded-control border border-red-200 bg-red-50 text-red-700 transition-colors hover:bg-red-100 dark:border-red-800/60 dark:bg-red-950/40 dark:text-red-300 dark:hover:bg-red-950/60"
                                >
                                    <Trash2 size={16} aria-hidden="true" />
                                </button>
                            )}
                        </div>
                    ))}
                </div>

                {validationError && (
                    <p role="alert" data-testid="rx-validation-error" className="text-sm font-semibold text-danger">
                        {validationError}
                    </p>
                )}

                <div>
                    <Button type="button" variant="ghost" size="sm" icon={Plus} onClick={handleAddDrug}>
                        {t('rx.add_drug', 'إضافة دواء آخر')}
                    </Button>
                </div>

                <div className="space-y-1.5">
                    <label htmlFor="rx-notes" className="block text-type-label text-text-secondary">
                        {t('rx.notes_label', 'تعليمات إضافية')}
                    </label>
                    <textarea
                        id="rx-notes"
                        value={notes}
                        onChange={(e) => setNotes(e.target.value)}
                        placeholder={t('rx.notes_placeholder', 'تعليمات إضافية')}
                        className="h-28 w-full resize-y rounded-control border border-border bg-input p-3 text-sm text-text-primary outline-none transition-colors focus:border-focus focus:ring-1 focus:ring-focus"
                    />
                </div>

                <div className="flex flex-wrap items-center justify-end gap-3 border-t border-border pt-4">
                    <Button type="button" variant="secondary" onClick={onClose}>
                        {t('common.cancel', 'إلغاء')}
                    </Button>
                    <Button type="button" variant="primary" onClick={handlePrint}>
                        {t('rx.print_save', 'طباعة وحفظ')}
                    </Button>
                </div>
            </div>
        </Modal>
        <MedicalAlertConfirmModal
            isOpen={confirmModalAlerts.length > 0}
            alerts={confirmModalAlerts}
            isSubmitting={isConfirmingAlert}
            onCancel={() => {
                setConfirmModalAlerts([]);
                setPendingPrintPayload(null);
            }}
            onConfirm={async (alertsToConfirm) => {
                if (!patient?.id) {
                    setConfirmModalAlerts([]);
                    return;
                }
                if (isConfirmingRef.current) return;
                isConfirmingRef.current = true;
                setIsConfirmingAlert(true);
                try {
                    for (const alertItem of alertsToConfirm) {
                        await confirmMedicalAlert({
                            patient_id: Number(patient.id),
                            alert_key: alertItem.alert_key,
                            procedure_ref: alertItem.procedure_ref,
                        });
                    }
                    const nextPayload = pendingPrintPayload;
                    setConfirmModalAlerts([]);
                    setPendingPrintPayload(null);
                    if (nextPayload) {
                        onPrint(nextPayload);
                    }
                } catch {
                    toast.error(t('medical_alerts.confirm_error', 'تعذّر تسجيل تأكيد التنبيه الطبي. يرجى المحاولة مرة أخرى.'));
                } finally {
                    isConfirmingRef.current = false;
                    setIsConfirmingAlert(false);
                }
            }}
        />
    </>
    );
}

