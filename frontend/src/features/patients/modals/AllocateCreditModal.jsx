import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { allocateCredit, getCreditOptions } from '@/api/billing';
import { financeKeys } from '@/features/finance/queryKeys';
import { Button, Input, Modal, toast } from '@/shared/ui';
import { formatClinicDate } from '@/utils/dateTime';
import { formatApiError } from '@/utils/formatApiError';

export default function AllocateCreditModal({ payment, patientId, fileNumber, history, timeZone, onClose }) {
    const { t } = useTranslation();
    const cache = useQueryClient();
    const [target, setTarget] = useState('');
    const [amount, setAmount] = useState('');
    const options = useQuery({
        queryKey: [...financeKeys.all, 'credit-options', patientId, payment.id],
        queryFn: async () => (await getCreditOptions(payment.id, patientId)).data,
        gcTime: 0,
        retry: false,
    });
    const eligible = history.filter((item) => options.data?.[item.id]);
    const limit = options.data?.[target];
    const allocation = useMutation({
        networkMode: 'always',
        mutationFn: () => allocateCredit(payment.id, {
            patient_id: Number(patientId),
            expected_clinic_file_number: fileNumber,
            treatment_id: Number(target),
            amount,
        }),
        retry: false,
        onSuccess: () => {
            toast.success(t('allocateCredit.saved'));
            onClose();
            cache.invalidateQueries({ queryKey: financeKeys.all });
            if (patientId !== undefined && patientId !== null && patientId !== '') {
                const strId = String(patientId);
                const numId = Number(patientId);
                const normalizedIds = !Number.isNaN(numId) && numId !== strId ? [strId, numId] : [strId];
                for (const keyId of normalizedIds) {
                    cache.invalidateQueries({ queryKey: ['patient', keyId, 'adjustments'] });
                    cache.invalidateQueries({ queryKey: ['patient', keyId, 'payments'] });
                    cache.invalidateQueries({ queryKey: ['patient', keyId] });
                }
                cache.invalidateQueries({ queryKey: ['patient-installments', strId] });
            }
        },
    });
    return (
        <Modal isOpen title={t('allocateCredit.title')} onClose={() => !allocation.isPending && onClose()} size="sm">
            <p className="mb-3 text-sm text-text-secondary">
                {t('allocateCredit.explain', { receipt: payment.receipt_number ?? payment.id })}
            </p>
            {options.isPending ? <p>{t('common.loading')}</p> : options.isError ? (
                <p role="alert">{formatApiError(options.error)}</p>
            ) : !eligible.length ? <p>{t('allocateCredit.empty')}</p> : (
                <form className="space-y-4" onSubmit={(event) => {
                    event.preventDefault();
                    if (limit && !allocation.isPending) allocation.mutate();
                }}>
                    <label className="block text-sm">
                        {t('allocateCredit.treatment')}
                        <select required disabled={allocation.isPending} value={target}
                            className="mt-1 w-full rounded-control border border-border bg-surface p-2"
                            onChange={(event) => { setTarget(event.target.value); setAmount(''); }}>
                            <option value="">{t('allocateCredit.choose')}</option>
                            {eligible.map((item) => (
                                <option key={item.id} value={item.id}>
                                    #{item.id} · {item.procedure} · {formatClinicDate(item.date, { timeZone })}
                                </option>
                            ))}
                        </select>
                    </label>
                    {limit && <Input label={t('allocateCredit.amount', { limit })} required type="number"
                        min="0.01" step="0.01" max={limit} value={amount} disabled={allocation.isPending}
                        onChange={(event) => setAmount(event.target.value)} />}
                    {allocation.isError && <p role="alert">{formatApiError(allocation.error)}</p>}
                    <Button type="submit" disabled={!limit || !amount || allocation.isPending}>
                        {t('allocateCredit.confirm')}
                    </Button>
                </form>
            )}
        </Modal>
    );
}
