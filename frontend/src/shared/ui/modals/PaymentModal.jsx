import { useState } from 'react';
import Button from '../Button';
import Input from '../Input';
import Modal from '../Modal';
import DateTimePicker from '../DateTimePicker';
import { PAYMENT_METHODS } from '@/features/finance/utils/paymentMethods';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';

export default function PaymentModal({ isOpen, onClose, onAdd, remainingBalance = null, patientId = null }) {
    const [payment, setPayment] = useState({
        amount: '',
        notes: '',
        date: new Date().toISOString().split('T')[0],
        payment_method: 'cash',
    });
    const [error, setError] = useState('');
    const [overpaymentConfirmed, setOverpaymentConfirmed] = useState(false);
    const [fencedConfirmed, setFencedConfirmed] = useState(false);
    const [isSaving, setIsSaving] = useState(false);

    const fencedOps = useFencedOperations({
        operation: 'payment.create',
        targetId: patientId !== null && patientId !== undefined && patientId !== '' ? patientId : '__none__',
    });

    const numericAmount = Number(payment.amount);
    const balance = remainingBalance === null || remainingBalance === undefined || remainingBalance === ''
        ? null
        : Number(remainingBalance);
    const hasRemainingBalance = balance !== null && Number.isFinite(balance);
    const excessAmount = hasRemainingBalance && balance >= 0 && Number.isFinite(numericAmount)
        ? Number((numericAmount - balance).toFixed(2))
        : 0;
    const isOverpayment = excessAmount > 0;
    const isSubmitBlocked = isOverpayment && !overpaymentConfirmed;

    const handleSave = async () => {
        if (payment.amount === '' || !Number.isFinite(numericAmount) || numericAmount <= 0) {
            setError('يرجى إدخال مبلغ أكبر من صفر');
            return;
        }
        if (isSubmitBlocked || (fencedOps.length > 0 && !fencedConfirmed) || isSaving) {
            return;
        }
        setError('');
        // Preserve the existing backend contract: date-only UI becomes local midnight.
        const submissionData = {
            amount: payment.amount,
            notes: payment.notes,
            date: payment.date ? `${payment.date}T00:00:00` : new Date().toISOString(),
            ...(payment.payment_method && payment.payment_method !== 'cash'
                ? { payment_method: payment.payment_method }
                : {}),
        };
        const opOptions = fencedOps.length > 0 && fencedConfirmed
            ? { confirmNewAfterFenced: true }
            : undefined;
        setIsSaving(true);
        try {
            const result = opOptions ? onAdd(submissionData, opOptions) : onAdd(submissionData);
            if (result && typeof result.then === 'function') {
                await result;
            }
            setPayment({
                amount: '',
                notes: '',
                date: new Date().toISOString().split('T')[0],
                payment_method: 'cash',
            });
            setOverpaymentConfirmed(false);
            setFencedConfirmed(false);
        } catch {
            // Preserve form inputs so the user can fix or retry safely.
        } finally {
            setIsSaving(false);
        }
    };

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            title="إضافة دفعة مالية"
            maxWidth="max-w-md"
        >
            <div className="space-y-4">
                <FencedOperationNotice
                    fencedOperations={fencedOps}
                    confirmed={fencedConfirmed}
                    onConfirmChange={setFencedConfirmed}
                    disabled={isSaving}
                />
                <Input
                    label="المبلغ المدفوع"
                    value={payment.amount}
                    onChange={(event) => {
                        setPayment({ ...payment, amount: event.target.value });
                        setOverpaymentConfirmed(false);
                        if (error) setError('');
                    }}
                    placeholder="المبلغ المدفوع"
                    type="number"
                    inputMode="decimal"
                    min="0.01"
                    step="0.01"
                    className="text-lg font-bold text-emerald-600"
                />
                {hasRemainingBalance && (
                    <div className="flex items-center justify-between rounded-control border border-border bg-surface-subtle/40 px-3 py-2 text-sm">
                        <span className="text-text-secondary">المتبقي على المريض</span>
                        <span className="font-bold tabular-nums text-text-primary" dir="ltr">
                            {balance.toLocaleString('en-US')}
                        </span>
                    </div>
                )}
                {isOverpayment && (
                    <div
                        role="alert"
                        className="space-y-2 rounded-control border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
                    >
                        <p className="font-bold">المبلغ المدخل أكبر من المتبقي على المريض</p>
                        <p className="text-xs leading-5">
                            المتبقي: <span className="font-bold tabular-nums" dir="ltr">{balance.toLocaleString('en-US')}</span>
                            {' · '}
                            الزيادة: <span className="font-bold tabular-nums" dir="ltr">{excessAmount.toLocaleString('en-US')}</span>
                            {' '}ستُسجل كرصيد دائن للمريض (credit_balance).
                        </p>
                        <label className="flex items-start gap-2 text-xs font-semibold">
                            <input
                                type="checkbox"
                                checked={overpaymentConfirmed}
                                onChange={(event) => setOverpaymentConfirmed(event.target.checked)}
                                className="mt-0.5 h-4 w-4"
                            />
                            <span>أؤكد تسجيل المبلغ الزائد كرصيد دائن للمريض</span>
                        </label>
                    </div>
                )}
                {error && (
                    <p role="alert" className="text-sm font-semibold text-red-600 dark:text-red-400">
                        {error}
                    </p>
                )}

                <div className="space-y-1.5">
                    <label htmlFor="payment-method-select" className="block text-type-label text-text-secondary">
                        طريقة الدفع
                    </label>
                    <select
                        id="payment-method-select"
                        aria-label="طريقة الدفع"
                        value={payment.payment_method}
                        onChange={(event) => setPayment({ ...payment, payment_method: event.target.value })}
                        className="w-full rounded-control border border-border bg-input px-3 py-2 text-sm text-text-primary outline-none transition-colors duration-fast focus:border-focus focus:ring-1 focus:ring-focus"
                    >
                        {PAYMENT_METHODS.map((method) => (
                            <option key={method.value} value={method.value}>
                                {method.fallbackAr}
                            </option>
                        ))}
                    </select>
                </div>

                <DateTimePicker
                    value={payment.date}
                    onChange={(event) => setPayment({ ...payment, date: event.target.value })}
                    mode="date"
                />

                <div className="space-y-1.5">
                    <label htmlFor="payment-notes" className="block text-type-label text-text-secondary">
                        ملاحظات
                    </label>
                    <textarea
                        id="payment-notes"
                        value={payment.notes}
                        onChange={(event) => setPayment({ ...payment, notes: event.target.value })}
                        placeholder="ملاحظات"
                        className="min-h-24 w-full rounded-control border border-border bg-input px-3 py-2.5 text-text-primary outline-none transition-colors duration-fast placeholder:text-text-muted focus:border-focus focus:ring-1 focus:ring-focus"
                    />
                </div>

                <div className="flex justify-end gap-3 pt-1">
                    <Button variant="ghost" onClick={onClose} disabled={isSaving}>إلغاء</Button>
                    <Button onClick={handleSave} disabled={isSubmitBlocked || isSaving || (fencedOps.length > 0 && !fencedConfirmed)}>إضافة</Button>
                </div>
            </div>
        </Modal>
    );
}
