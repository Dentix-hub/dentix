import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

/**
 * Inline warning requiring explicit user confirmation before creating a new
 * financial operation when a prior operation for the same scope was fenced.
 */
export default function FencedOperationNotice({
    fencedOperations = [],
    confirmed = false,
    onConfirmChange,
    disabled = false,
}) {
    const { t } = useTranslation();

    if (!Array.isArray(fencedOperations) || fencedOperations.length === 0) {
        return null;
    }

    return (
        <div
            role="alert"
            data-testid="fenced-operation-notice"
            className="space-y-2 rounded-control border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
        >
            <p className="flex items-center gap-1.5 font-bold">
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
                <span>
                    {t(
                        'finance.reconciliation.modal_warning_title',
                        'عملية سابقة موقوفة للمراجعة بعد استعادة بيانات العيادة',
                    )}
                </span>
            </p>
            <p className="leading-5 text-amber-900 dark:text-amber-200">
                {t(
                    'finance.reconciliation.modal_warning_desc',
                    'تم حفظ المحاولة السابقة دون إعادة إرسالها تلقائياً. لن تُحذف عند المتابعة.',
                )}
            </p>
            <label className="flex cursor-pointer items-start gap-2 font-semibold">
                <input
                    type="checkbox"
                    data-testid="fenced-op-confirm-checkbox"
                    checked={Boolean(confirmed)}
                    onChange={(e) => onConfirmChange?.(e.target.checked)}
                    disabled={disabled}
                    className="mt-0.5 h-4 w-4"
                />
                <span>
                    {t(
                        'finance.reconciliation.modal_confirm_label',
                        'راجعت السجلات وأؤكد إرسال عملية مالية جديدة مستقلة',
                    )}
                </span>
            </label>
        </div>
    );
}
