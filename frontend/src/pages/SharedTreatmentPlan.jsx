import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Lock, ShieldCheck } from 'lucide-react';
import { approvePublicSharedPlan, getPublicSharedPlan } from '@/api/planShare';
import MinimalToothChartSvg from '@/features/clinical-plans/MinimalToothChartSvg';
import { Button, Input, LoadingSpinner } from '@/shared/ui';

export default function SharedTreatmentPlan() {
    const { token } = useParams();
    const { t } = useTranslation();
    const tRef = useRef(t);
    tRef.current = t;

    const [loading, setLoading] = useState(true);
    const [errorMsg, setErrorMsg] = useState('');
    const [data, setData] = useState(null);
    const [phoneLast4, setPhoneLast4] = useState('');
    const [gateError, setGateError] = useState('');
    const [approving, setApproving] = useState(false);

    const loadPlan = useCallback(async (last4 = '') => {
        if (!token) return;
        setLoading(true);
        setErrorMsg('');
        setGateError('');
        try {
            const res = await getPublicSharedPlan(token, last4);
            setData(res?.data || res);
        } catch (err) {
            const status = err?.response?.status;
            if (status === 403) {
                setGateError(tRef.current('plan_share.gate_invalid', 'آخر 4 أرقام غير صحيحة.'));
            } else if (status === 429) {
                setErrorMsg(tRef.current('plan_share.gate_locked', 'تم إيقاف التحقق مؤقتاً لكثرة المحاولات الخاطئة.'));
            } else {
                setErrorMsg(tRef.current('plan_share.not_found', 'رابط خطة العلاج غير صالح أو منتهي الصلاحية.'));
            }
        } finally {
            setLoading(false);
        }
    }, [token]);

    useEffect(() => {
        loadPlan('');
    }, [loadPlan]);

    const handleApprove = async () => {
        setApproving(true);
        setErrorMsg('');
        try {
            const res = await approvePublicSharedPlan(token, phoneLast4);
            setData(res?.data || res);
        } catch (err) {
            const status = err?.response?.status;
            if (status === 429) {
                setErrorMsg(t('plan_share.gate_locked', 'تم إيقاف التحقق مؤقتاً لكثرة المحاولات الخاطئة.'));
            } else {
                setErrorMsg(t('plan_share.action_error', 'تعذّر تنفيذ العملية'));
            }
        } finally {
            setApproving(false);
        }
    };

    if (loading) {
        return (
            <main className="flex min-h-screen items-center justify-center bg-canvas p-6">
                <LoadingSpinner />
            </main>
        );
    }

    if (errorMsg || !data) {
        return (
            <main className="flex min-h-screen items-center justify-center bg-canvas p-6">
                <div className="w-full max-w-md space-y-3 rounded-card border border-border bg-surface p-6 text-center">
                    <AlertTriangle className="mx-auto text-amber-700 dark:text-amber-300" size={28} aria-hidden="true" />
                    <p className="text-sm font-semibold text-text-primary">{errorMsg || t('plan_share.not_found', 'رابط خطة العلاج غير صالح أو منتهي الصلاحية.')}</p>
                </div>
            </main>
        );
    }

    if (data.gate_required) {
        return (
            <main className="flex min-h-screen items-center justify-center bg-canvas p-6">
                <form
                    onSubmit={(e) => {
                        e.preventDefault();
                        loadPlan(phoneLast4);
                    }}
                    className="w-full max-w-sm space-y-4 rounded-card border border-border bg-surface p-6"
                    data-testid="plan-share-gate-form"
                >
                    <div className="space-y-1 text-center">
                        <Lock className="mx-auto text-primary-700 dark:text-primary-300" size={24} aria-hidden="true" />
                        <h1 className="text-lg font-bold text-text-primary">{data.clinic?.name}</h1>
                        <p className="text-xs text-text-secondary">
                            {t('plan_share.gate_prompt', 'أدخل آخر 4 أرقام من رقم هاتفك المسجل لعرض خطة العلاج.')}
                        </p>
                    </div>
                    <Input
                        label={t('plan_share.gate_input_label', 'آخر 4 أرقام من الهاتف')}
                        inputMode="numeric"
                        maxLength={4}
                        required
                        value={phoneLast4}
                        onChange={(e) => setPhoneLast4(e.target.value)}
                    />
                    {gateError && (
                        <p role="alert" className="text-xs font-semibold text-danger">{gateError}</p>
                    )}
                    <Button type="submit" variant="primary" className="w-full">
                        {t('plan_share.gate_submit', 'عرض الخطة')}
                    </Button>
                </form>
            </main>
        );
    }

    const plan = data.plan || {};
    const schedule = plan.installment_schedule;

    return (
        <main className="min-h-screen bg-canvas px-4 py-8">
            <div className="mx-auto max-w-3xl space-y-6" data-testid="shared-treatment-plan">
                <header className="flex flex-wrap items-center justify-between gap-4 rounded-card border border-border bg-surface p-5">
                    <div className="flex items-center gap-3">
                        {data.clinic?.logo && (
                            <img src={data.clinic.logo} alt={data.clinic.name} className="h-12 w-12 rounded-control object-contain" />
                        )}
                        <div>
                            <h1 className="text-lg font-bold text-text-primary">{data.clinic?.name}</h1>
                            {data.clinic?.doctor_name && (
                                <p className="text-xs text-text-secondary">
                                    {data.clinic.doctor_name}
                                    {data.clinic.doctor_title ? ` — ${data.clinic.doctor_title}` : ''}
                                </p>
                            )}
                        </div>
                    </div>
                    {data.patient_first_name && (
                        <p className="text-sm text-text-secondary">
                            {t('plan_share.greeting', 'مرحباً {{name}}', { name: data.patient_first_name })}
                        </p>
                    )}
                </header>

                {data.plan_changed_since_approval && (
                    <div
                        role="alert"
                        data-testid="plan-share-changed-banner"
                        className="flex items-center gap-2.5 rounded-card border border-amber-300 bg-amber-50 p-3 text-xs font-semibold text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100"
                    >
                        <AlertTriangle size={16} aria-hidden="true" />
                        <span>{t('plan_share.status_changed', 'تغيّرت الخطة بعد الموافقة المبدئية — يرجى مراجعة النسخة المحدّثة.')}</span>
                    </div>
                )}

                <section className="space-y-3 rounded-card border border-border bg-surface p-5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <h2 className="text-base font-bold text-text-primary">{plan.title}</h2>
                        <span className="text-lg font-bold text-primary-700 dark:text-primary-300 tabular-nums" dir="ltr">
                            {plan.estimated_total} {plan.currency || 'EGP'}
                        </span>
                    </div>

                    <MinimalToothChartSvg
                        items={data.teeth_chart || []}
                        label={t('plan_share.chart_label', 'مخطط الأسنان للخطة العلاجية')}
                    />

                    <div className="space-y-3">
                        {(plan.phases || []).map((phase, pIdx) => (
                            <div key={pIdx} className="rounded-control border border-border bg-surface-subtle p-3">
                                <h3 className="mb-2 text-sm font-semibold text-text-primary">{phase.name}</h3>
                                <ul className="divide-y divide-border text-sm">
                                    {(phase.items || []).map((it, iIdx) => (
                                        <li key={iIdx} className="flex flex-wrap items-center justify-between gap-2 py-2">
                                            <div>
                                                <p className="font-medium text-text-primary">{it.procedure_name}</p>
                                                {Array.isArray(it.tooth_keys) && it.tooth_keys.length > 0 && (
                                                    <p className="text-xs text-text-secondary tabular-nums" dir="ltr">
                                                        {it.tooth_keys.join(', ')}
                                                    </p>
                                                )}
                                            </div>
                                            <span className="font-semibold tabular-nums text-text-primary" dir="ltr">
                                                {it.estimated_price} {plan.currency || 'EGP'}
                                            </span>
                                        </li>
                                    ))}
                                </ul>
                            </div>
                        ))}
                    </div>
                </section>

                {schedule && Array.isArray(schedule.items) && schedule.items.length > 0 && (
                    <section
                        data-testid="plan-share-installments"
                        className="space-y-3 rounded-card border border-border bg-surface p-5"
                    >
                        <h2 className="text-sm font-bold text-text-primary">
                            {t('plan_share.installments_title', 'جدول الأقساط المقترح')}
                        </h2>
                        <ul className="divide-y divide-border text-sm">
                            {schedule.items.map((it) => (
                                <li key={it.sequence_no} className="flex items-center justify-between py-2 tabular-nums">
                                    <span className="text-text-secondary">
                                        #{it.sequence_no} · <span dir="ltr">{it.due_date}</span>
                                    </span>
                                    <span className="font-semibold text-text-primary" dir="ltr">
                                        {it.amount} {plan.currency || 'EGP'}
                                    </span>
                                </li>
                            ))}
                        </ul>
                    </section>
                )}

                <section className="space-y-3 rounded-card border border-border bg-surface p-5">
                    {data.is_approved_current ? (
                        <div
                            data-testid="plan-share-approved-badge"
                            className="flex items-center gap-2 text-sm font-semibold text-emerald-700 dark:text-emerald-300"
                        >
                            <CheckCircle2 size={18} aria-hidden="true" />
                            <span>{t('plan_share.approved_thanks', 'تم تسجيل اهتمامك وموافقتك المبدئية بنجاح.')}</span>
                        </div>
                    ) : (
                        <Button
                            type="button"
                            variant="primary"
                            icon={ShieldCheck}
                            disabled={approving}
                            data-testid="btn-preliminary-approve"
                            onClick={handleApprove}
                            className="w-full sm:w-auto"
                        >
                            {t('plan_share.approve_btn', 'مهتم / موافقة مبدئية')}
                        </Button>
                    )}
                    <p
                        data-testid="plan-share-consent-disclaimer"
                        className="text-xs leading-relaxed text-text-secondary"
                    >
                        {t(
                            'plan_share.consent_disclaimer',
                            'هذا الزر يسجل اهتمامك وموافقتك المبدئية فقط لمراجعة العيادة، ولا يُعد إقراراً طبياً أو موافقة سريرية على العلاج.'
                        )}
                    </p>
                </section>
            </div>
        </main>
    );
}
