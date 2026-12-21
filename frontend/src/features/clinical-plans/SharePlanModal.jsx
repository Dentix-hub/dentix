import { useState } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Copy, Link2, ShieldCheck, Trash2 } from 'lucide-react';
import { createPlanShareLink, getPlanShareLinks, revokePlanShareLink } from '@/api/planShare';
import { Button, Input, Modal, toast } from '@/shared/ui';
import { formatApiError } from '@/utils/formatApiError';

export default function SharePlanModal({ isOpen, onClose, plan }) {
    const { t } = useTranslation();
    const queryClient = useQueryClient();
    const [expiresDays, setExpiresDays] = useState('7');
    const [requireLast4, setRequireLast4] = useState(false);
    const [freshUrl, setFreshUrl] = useState('');

    const { data: resp } = useQuery({
        queryKey: ['plan-share-links', plan?.id],
        queryFn: () => getPlanShareLinks(plan.id),
        enabled: Boolean(isOpen && plan?.id),
        staleTime: 0,
        refetchOnMount: 'always',
    });

    const payload = resp?.data || resp;
    const links = Array.isArray(payload?.links) ? payload.links : [];

    const patchLinksCache = (transformLinks) => {
        if (!plan?.id) return;
        const key = ['plan-share-links', plan.id];
        queryClient.setQueryData(key, (prev) => {
            if (!prev || typeof prev !== 'object') {
                return { enabled: true, links: transformLinks([]) };
            }
            if (prev.data && typeof prev.data === 'object' && Array.isArray(prev.data.links)) {
                return {
                    ...prev,
                    data: {
                        ...prev.data,
                        links: transformLinks(prev.data.links),
                    },
                };
            }
            if (Array.isArray(prev.links)) {
                return {
                    ...prev,
                    links: transformLinks(prev.links),
                };
            }
            return { enabled: true, links: transformLinks([]) };
        });
    };

    const createMutation = useMutation({
        mutationFn: () =>
            createPlanShareLink(plan.id, {
                expires_in_days: Number(expiresDays || 7),
                require_phone_last4: requireLast4,
            }),
        onSuccess: (res) => {
            const created = res?.data || res;
            const url = `${window.location.origin}${created.share_path}`;
            setFreshUrl(url);
            if (created?.id) {
                patchLinksCache((list) => [
                    {
                        id: created.id,
                        plan_id: created.plan_id ?? plan.id,
                        expires_at: created.expires_at ?? null,
                        revoked_at: null,
                        require_phone_last4: Boolean(created.require_phone_last4),
                        approved_at: null,
                        is_approved_current: false,
                        plan_changed_since_approval: false,
                        audit_count: 0,
                    },
                    ...list.filter((lk) => lk?.id !== created.id),
                ]);
            }
            queryClient.invalidateQueries({ queryKey: ['plan-share-links', plan?.id] });
            toast.success(t('plan_share.link_created', 'تم إنشاء رابط المشاركة بنجاح'));
        },
        onError: (err) => toast.error(formatApiError(err, t('plan_share.action_error', 'تعذّر تنفيذ العملية'))),
    });

    const revokeMutation = useMutation({
        mutationFn: revokePlanShareLink,
        onSuccess: (res, linkId) => {
            const revoked = res?.data || res;
            const revokedAt = revoked?.revoked_at || new Date().toISOString();
            patchLinksCache((list) =>
                list.map((lk) => (lk?.id === linkId ? { ...lk, revoked_at: revokedAt } : lk))
            );
            queryClient.invalidateQueries({ queryKey: ['plan-share-links', plan?.id] });
            toast.success(t('plan_share.link_revoked', 'تم إلغاء رابط المشاركة'));
        },
        onError: (err) => toast.error(formatApiError(err, t('plan_share.action_error', 'تعذّر تنفيذ العملية'))),
    });

    const copyFreshUrl = async () => {
        if (!freshUrl) return;
        try {
            await navigator.clipboard.writeText(freshUrl);
            toast.success(t('plan_share.copied', 'تم نسخ الرابط'));
        } catch {
            toast.error(t('plan_share.copy_failed', 'تعذّر نسخ الرابط'));
        }
    };

    if (!plan) return null;

    const totalItems = Array.isArray(plan.phases)
        ? plan.phases.reduce((sum, ph) => sum + (Array.isArray(ph?.items) ? ph.items.length : 0), 0)
        : null;
    const hasZeroEstimate = plan.plan_estimated_total !== undefined && Number(plan.plan_estimated_total || 0) <= 0;
    const showEmptyPlanWarning = (totalItems !== null && totalItems === 0) || hasZeroEstimate;

    return (
        <Modal
            isOpen={isOpen}
            onClose={() => {
                setFreshUrl('');
                onClose();
            }}
            title={t('plan_share.modal_title', 'مشاركة خطة العلاج مع المريض')}
            size="md"
        >
            <div className="space-y-4">
                <p className="text-xs leading-relaxed text-text-secondary">
                    {t(
                        'plan_share.privacy_summary',
                        'يعرض الرابط الاسم الأول، اسم العيادة، أسماء الإجراءات والأسنان والتكلفة وجدول الأقساط فقط — بدون هاتف أو تاريخ مرضي أو أشعة أو ملاحظات داخلية.'
                    )}
                </p>

                {showEmptyPlanWarning && (
                    <div
                        role="note"
                        data-testid="share-plan-zero-warning"
                        className="rounded-card border border-amber-200 bg-amber-50 p-3 text-xs font-medium text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-200"
                    >
                        {t(
                            'plan_share.empty_plan_warning',
                            'تنبيه: هذه الخطة لا تحتوي على إجراءات مسعّرة بعد (التقدير 0 ج.م). يُفضّل إضافة إجراءات قبل مشاركتها مع المريض.'
                        )}
                    </div>
                )}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Input
                        label={t('plan_share.expiry_label', 'مدة الصلاحية (بالأيام)')}
                        type="number"
                        min="1"
                        max="14"
                        value={expiresDays}
                        onChange={(e) => setExpiresDays(e.target.value)}
                    />
                    <label className="flex items-center gap-2 self-end rounded-control border border-border bg-surface-subtle p-2.5 text-xs font-semibold text-text-primary">
                        <input
                            type="checkbox"
                            checked={requireLast4}
                            onChange={(e) => setRequireLast4(e.target.checked)}
                            className="h-4 w-4"
                        />
                        <span>{t('plan_share.require_last4_label', 'حماية بآخر 4 أرقام من الهاتف')}</span>
                    </label>
                </div>

                <Button
                    type="button"
                    variant="primary"
                    icon={Link2}
                    disabled={createMutation.isPending}
                    onClick={() => createMutation.mutate()}
                >
                    {t('plan_share.generate_btn', 'إنشاء رابط مشاركة')}
                </Button>

                {freshUrl && (
                    <div className="space-y-2 rounded-card border border-emerald-200 bg-emerald-50 p-3 dark:border-emerald-800 dark:bg-emerald-950/40">
                        <p className="text-xs font-semibold text-emerald-900 dark:text-emerald-200">
                            {t('plan_share.copy_once_note', 'يظهر هذا الرابط مرة واحدة فقط. انسخه الآن لإرساله للمريض.')}
                        </p>
                        <div className="flex items-center gap-2">
                            <input
                                type="text"
                                readOnly
                                dir="ltr"
                                value={freshUrl}
                                className="min-w-0 flex-1 rounded-control border border-border bg-surface px-2.5 py-2 text-xs text-text-primary"
                            />
                            <Button type="button" size="sm" variant="secondary" icon={Copy} onClick={copyFreshUrl}>
                                {t('plan_share.copy_btn', 'نسخ')}
                            </Button>
                        </div>
                    </div>
                )}

                {links.length > 0 && (
                    <div className="space-y-2 border-t border-border pt-3">
                        <h4 className="text-xs font-semibold text-text-secondary">
                            {t('plan_share.existing_links', 'الروابط السابقة')}
                        </h4>
                        <ul className="space-y-2">
                            {links.map((lk) => (
                                <li
                                    key={lk.id}
                                    className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-border bg-surface-subtle p-2.5 text-xs"
                                >
                                    <div className="space-y-0.5">
                                        <p className="font-semibold text-text-primary tabular-nums">
                                            #{lk.id} · {t('plan_share.views_count', 'عدد الفتحات/الأحداث: {{count}}', { count: lk.audit_count })}
                                        </p>
                                        {lk.is_approved_current && (
                                            <p className="inline-flex items-center gap-1 text-emerald-700 dark:text-emerald-300">
                                                <ShieldCheck size={13} aria-hidden="true" />
                                                <span>{t('plan_share.status_approved', 'تم إبداء الاهتمام / موافقة مبدئية')}</span>
                                            </p>
                                        )}
                                        {lk.plan_changed_since_approval && (
                                            <p className="text-amber-700 dark:text-amber-300">
                                                {t('plan_share.status_changed', 'تغيّرت الخطة بعد الموافقة المبدئية')}
                                            </p>
                                        )}
                                    </div>
                                    {!lk.revoked_at ? (
                                        <Button
                                            type="button"
                                            size="sm"
                                            variant="ghost"
                                            icon={Trash2}
                                            disabled={revokeMutation.isPending}
                                            onClick={() => revokeMutation.mutate(lk.id)}
                                        >
                                            {t('plan_share.revoke_btn', 'إلغاء')}
                                        </Button>
                                    ) : (
                                        <span className="text-text-secondary">{t('plan_share.revoked_label', 'ملغي')}</span>
                                    )}
                                </li>
                            ))}
                        </ul>
                    </div>
                )}
            </div>
        </Modal>
    );
}

SharePlanModal.propTypes = {
    isOpen: PropTypes.bool.isRequired,
    onClose: PropTypes.func.isRequired,
    plan: PropTypes.object,
};
