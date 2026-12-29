import { useState } from 'react';
import { Lock, ShieldCheck } from 'lucide-react';
import {
    createDoctorPolicy,
    closeCommissionPeriod,
} from '@/api/financials';

const COMPENSATION_MODELS = [
    { value: 'net_production', label: 'Net Production (Completion)' },
    { value: 'net_less_lab', label: 'Net Less Lab (Completion)' },
    { value: 'earned_allocations', label: 'Earned Allocations' },
    { value: 'earned_less_lab', label: 'Earned Less Lab (Cost-First)' },
    { value: 'earned_less_lab_and_materials', label: 'Earned Less Lab & Materials (Cost-First)' },
    { value: 'fixed_salary', label: 'Fixed Salary (Prorated)' },
];

export default function CompensationModelAndPeriodControls({
    doctorId,
    periodLocks = [],
    onPolicyCreated,
    onPeriodClosed,
}) {
    const [model, setModel] = useState('earned_less_lab_and_materials');
    const [rate, setRate] = useState('0.30');
    const [monthlyBase, setMonthlyBase] = useState('0');
    const [effectiveFrom, setEffectiveFrom] = useState('2026-01-01');
    const [policyRef, setPolicyRef] = useState('');
    const [postDeparturePolicyRef, setPostDeparturePolicyRef] = useState('');
    const [periodMonth, setPeriodMonth] = useState('');
    const [savingPolicy, setSavingPolicy] = useState(false);
    const [closingPeriod, setClosingPeriod] = useState(false);
    const [error, setError] = useState(null);

    const handleSavePolicy = async (e) => {
        e.preventDefault();
        setError(null);
        setSavingPolicy(true);
        try {
            const payload = {
                doctor_id: doctorId,
                model,
                rate: Number(rate),
                monthly_base: Number(monthlyBase),
                effective_from: effectiveFrom,
                ...(policyRef.trim() ? { policy_ref: policyRef.trim() } : {}),
                ...(postDeparturePolicyRef.trim()
                    ? { post_departure_policy_ref: postDeparturePolicyRef.trim() }
                    : {}),
            };
            const res = await createDoctorPolicy(payload);
            if (onPolicyCreated) onPolicyCreated(res?.data?.data ?? res?.data ?? res);
        } catch (err) {
            setError(err?.response?.data?.detail?.message || err?.message || 'Failed to save policy');
        } finally {
            setSavingPolicy(false);
        }
    };

    const handleClosePeriod = async () => {
        setError(null);
        setClosingPeriod(true);
        try {
            const res = await closeCommissionPeriod(periodMonth);
            if (onPeriodClosed) onPeriodClosed(res?.data?.data ?? res?.data ?? res);
        } catch (err) {
            setError(err?.response?.data?.detail?.message || err?.message || 'Failed to close period');
        } finally {
            setClosingPeriod(false);
        }
    };

    return (
        <div className="space-y-6 rounded-xl border border-border bg-surface p-4">
            <form onSubmit={handleSavePolicy} className="space-y-3" aria-label="Compensation policy form">
                <div className="flex items-center gap-2 font-semibold text-text-primary">
                    <ShieldCheck className="h-4 w-4 text-primary" />
                    <span>Compensation Policy</span>
                </div>
                <div className="grid gap-3 md:grid-cols-2">
                    <label className="text-sm">
                        <span className="block text-text-secondary">Model</span>
                        <select
                            aria-label="Compensation Model"
                            value={model}
                            onChange={(e) => setModel(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        >
                            {COMPENSATION_MODELS.map((opt) => (
                                <option key={opt.value} value={opt.value}>
                                    {opt.label}
                                </option>
                            ))}
                        </select>
                    </label>
                    <label className="text-sm">
                        <span className="block text-text-secondary">Rate (0-1)</span>
                        <input
                            aria-label="Rate"
                            type="number"
                            step="0.01"
                            min="0"
                            max="1"
                            value={rate}
                            onChange={(e) => setRate(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                    <label className="text-sm">
                        <span className="block text-text-secondary">Monthly Base</span>
                        <input
                            aria-label="Monthly Base"
                            type="number"
                            step="0.01"
                            min="0"
                            value={monthlyBase}
                            onChange={(e) => setMonthlyBase(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                    <label className="text-sm">
                        <span className="block text-text-secondary">Effective From</span>
                        <input
                            aria-label="Effective From"
                            type="date"
                            value={effectiveFrom}
                            onChange={(e) => setEffectiveFrom(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                    <label className="text-sm">
                        <span className="block text-text-secondary">Policy Reference</span>
                        <input
                            aria-label="Policy Reference"
                            type="text"
                            value={policyRef}
                            onChange={(e) => setPolicyRef(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                    <label className="text-sm">
                        <span className="block text-text-secondary">Post-Departure Policy Ref</span>
                        <input
                            aria-label="Post-Departure Policy Ref"
                            type="text"
                            value={postDeparturePolicyRef}
                            onChange={(e) => setPostDeparturePolicyRef(e.target.value)}
                            className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                </div>
                <button
                    type="submit"
                    disabled={savingPolicy}
                    className="rounded-md bg-primary-700 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
                >
                    {savingPolicy ? 'Saving...' : 'Save Policy'}
                </button>
            </form>

            <div className="space-y-3 border-t border-border pt-4">
                <div className="flex items-center gap-2 font-semibold text-text-primary">
                    <Lock className="h-4 w-4 text-primary" />
                    <span>Period Lock Controls</span>
                </div>
                <div className="flex flex-wrap items-end gap-3">
                    <label className="text-sm">
                        <span className="block text-text-secondary">Period Month</span>
                        <input
                            aria-label="Period Month"
                            type="month"
                            value={periodMonth}
                            onChange={(e) => setPeriodMonth(e.target.value)}
                            className="mt-1 rounded-md border border-border bg-background px-2 py-1.5"
                        />
                    </label>
                    <button
                        type="button"
                        onClick={handleClosePeriod}
                        disabled={closingPeriod || !periodMonth || periodLocks.some(lock => lock.is_closed && lock.period_month === periodMonth)}
                        className="rounded-md border border-border bg-surface-muted px-3 py-1.5 text-sm font-medium"
                    >
                        {closingPeriod ? 'Closing...' : 'Close Period'}
                    </button>
                </div>
                {periodLocks.length > 0 && (
                    <ul className="flex flex-wrap gap-2 text-xs">
                        {periodLocks.map((lock) => (
                            <li
                                key={lock.period_month}
                                className="rounded-full border border-border px-2.5 py-1 font-mono"
                            >
                                {lock.period_month}: {lock.is_closed ? 'Closed' : 'Open'}
                            </li>
                        ))}
                    </ul>
                )}
            </div>

            {error && (
                <p role="alert" className="text-sm text-red-600">
                    {error}
                </p>
            )}
        </div>
    );
}
