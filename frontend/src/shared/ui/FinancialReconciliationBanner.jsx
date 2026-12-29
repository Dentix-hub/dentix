import { useTranslation } from 'react-i18next';
import { AlertTriangle, Check } from 'lucide-react';
import { acknowledgeFencedOperation } from '@/pwa/operationRecoveryStore';
import { useFencedOperations } from '@/pwa/useFencedOperations';

function shortKeySuffix(key) {
    if (!key) return '';
    return key.length > 8 ? `…${key.slice(-8)}` : key;
}

/**
 * Non-PHI banner surfacing financial operations fenced by a clinic restore.
 * Never displays patient names, phones, amounts, notes, or clinical data.
 */
export default function FinancialReconciliationBanner() {
    const { t } = useTranslation();
    const fencedOps = useFencedOperations();

    if (!fencedOps || fencedOps.length === 0) {
        return null;
    }

    return (
        <div
            role="alert"
            data-testid="fenced-operations-banner"
            className="border-b border-amber-300 bg-amber-50 px-4 py-3 text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/40 dark:text-amber-100"
        >
            <div className="mx-auto flex max-w-7xl flex-col gap-2">
                <div className="flex items-start gap-2 text-xs font-bold sm:text-sm">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
                    <span>
                        {t(
                            'finance.reconciliation.banner_title',
                            'توجد عمليات مالية سابقة موقوفة للمراجعة بعد استعادة بيانات العيادة ({{count}}).',
                            { count: fencedOps.length },
                        )}
                    </span>
                </div>
                <p className="text-xs text-amber-900 dark:text-amber-200">
                    {t(
                        'finance.reconciliation.banner_desc',
                        'لم يتم حذف هذه العمليات ولم تُعَد محاولتها تلقائياً. يرجى مراجعة السجلات قبل تأكيد مراجعتها.',
                    )}
                </p>
                <ul className="space-y-1.5">
                    {fencedOps.map((op) => {
                        const epochLabel = op.restoreEpoch === null
                            ? t('finance.reconciliation.unknown_epoch', 'غير معروف')
                            : String(op.restoreEpoch);
                        const newEpochLabel = op.fencedByEpoch !== undefined && op.fencedByEpoch !== null
                            ? String(op.fencedByEpoch)
                            : t('finance.reconciliation.pending_epoch', 'جارٍ التحديث');
                        return (
                            <li
                                key={op.entryKey}
                                data-testid="fenced-operation-item"
                                className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-amber-300/80 bg-white/80 px-3 py-1.5 text-xs dark:border-amber-800/60 dark:bg-slate-900/60"
                            >
                                <span className="flex flex-wrap items-center gap-2 font-mono tabular-nums" dir="ltr">
                                    <span className="font-semibold text-amber-950 dark:text-amber-100">{op.operation}</span>
                                    {op.fencedReason === 'payload_conflict' && (
                                        <span className="rounded bg-rose-100 px-1.5 py-0.5 font-sans font-semibold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                                            {t('finance.reconciliation.payload_conflict_tag', 'تعارض بيانات')}
                                        </span>
                                    )}
                                    {op.fencedReason === 'reconciliation_required' && (
                                        <span className="rounded bg-rose-100 px-1.5 py-0.5 font-sans font-semibold text-rose-800 dark:bg-rose-950/60 dark:text-rose-200">
                                            {t('finance.reconciliation.reconciliation_required_tag', 'مراجعة مطلوبة')}
                                        </span>
                                    )}
                                    <span className="text-amber-800 dark:text-amber-300">
                                        {`epoch ${epochLabel} → ${newEpochLabel}`}
                                    </span>
                                    <span className="text-text-secondary">
                                        {`key ${shortKeySuffix(op.idempotencyKey)}`}
                                    </span>
                                </span>
                                <button
                                    type="button"
                                    data-testid={`acknowledge-fenced-op-${op.operationId}`}
                                    onClick={() => acknowledgeFencedOperation(op.entryKey)}
                                    className="inline-flex items-center gap-1 rounded-control border border-amber-400 bg-amber-100 px-2.5 py-1 text-xs font-bold text-amber-950 transition-colors hover:bg-amber-200 dark:border-amber-700 dark:bg-amber-900/50 dark:text-amber-100 dark:hover:bg-amber-900/80"
                                >
                                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                                    <span>{t('finance.reconciliation.mark_reviewed', 'تمت المراجعة')}</span>
                                </button>
                            </li>
                        );
                    })}
                </ul>
            </div>
        </div>
    );
}
