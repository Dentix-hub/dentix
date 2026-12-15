import { useState, memo } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    CheckCircle2,
    Circle,
    ChevronDown,
    ChevronUp,
    X,
    ListChecks,
    ArrowLeft,
    ArrowRight,
    Palette,
    RotateCcw,
} from 'lucide-react';
import { useOnboarding } from '../hooks/useOnboarding';

const OnboardingChecklistWidget = memo(function OnboardingChecklistWidget() {
    const { t, i18n } = useTranslation();
    const navigate = useNavigate();
    const isRtl = i18n?.language?.startsWith('ar');
    const ArrowIcon = isRtl ? ArrowLeft : ArrowRight;
    const localize = (item, field) => {
        if (!item) return '';
        if (isRtl) return item[field] || item[`${field}_en`] || '';
        return item[`${field}_en`] || item[field] || '';
    };

    const { status, isLoading, dismiss, restore } = useOnboarding();
    const [collapsed, setCollapsed] = useState(false);

    if (isLoading || !status?.enabled || !status?.steps || status.steps.length === 0) {
        return null;
    }

    const { progress, sections, dismissed } = status;
    const isCompleted = progress.percentage === 100;

    if (dismissed) {
        return (
            <div className="mb-6 flex items-center justify-between gap-3 rounded-card border border-border bg-surface px-4 py-3 text-xs text-text-secondary">
                <div className="flex items-center gap-2 font-medium">
                    <ListChecks className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                    <span>{t('onboarding.dismissed_notice', 'قائمة البداية السريعة مخفية')}</span>
                    <span className="font-semibold text-text-primary tabular-nums">
                        ({progress.completed}/{progress.total} · {progress.percentage}%)
                    </span>
                </div>
                <button
                    type="button"
                    onClick={() => restore()}
                    className="inline-flex items-center gap-1.5 rounded-control border border-border bg-surface-subtle px-3 py-1.5 font-medium text-text-primary transition-colors duration-fast hover:bg-surface-hover"
                >
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t('onboarding.restore', 'إظهار الدليل')}</span>
                </button>
            </div>
        );
    }

    return (
        <section
            aria-label={t('onboarding.widget_title', 'دليل البداية السريعة')}
            className="mb-6 overflow-hidden rounded-card border border-border bg-surface"
            dir={isRtl ? 'rtl' : 'ltr'}
        >
            {/* Header */}
            <div className="border-b border-border p-4 sm:p-5">
                <div className="flex items-start justify-between gap-3 sm:items-center">
                    <div className="min-w-0 flex-1">
                        <div className="mb-1 flex items-center gap-2">
                            <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-control bg-primary/10 text-primary">
                                <ListChecks className="h-4 w-4" aria-hidden="true" />
                            </span>
                            <h3 className="truncate text-base font-semibold text-text-primary">
                                {isCompleted
                                    ? t('onboarding.all_completed_title', 'اكتملت خطوات إعداد العيادة')
                                    : t('onboarding.widget_title', 'إعداد العيادة')}
                            </h3>
                        </div>
                        <p className="text-xs text-text-secondary sm:text-sm">
                            {isCompleted
                                ? t('onboarding.all_completed_desc', 'عيادتك جاهزة للعمل اليومي')
                                : t('onboarding.widget_subtitle', 'أكمل هذه الخطوات لتجهيز عيادتك')}
                        </p>
                    </div>

                    <div className="flex items-center gap-1">
                        <button
                            type="button"
                            onClick={() => setCollapsed(!collapsed)}
                            className="rounded-control p-2 text-text-muted transition-colors duration-fast hover:bg-surface-hover hover:text-text-primary"
                            aria-label={collapsed ? t('onboarding.expand', 'توسيع') : t('onboarding.collapse', 'طي')}
                        >
                            {collapsed ? <ChevronDown className="h-4 w-4" /> : <ChevronUp className="h-4 w-4" />}
                        </button>
                        <button
                            type="button"
                            onClick={() => dismiss(true)}
                            className="rounded-control p-2 text-text-muted transition-colors duration-fast hover:bg-surface-hover hover:text-rose-600"
                            aria-label={t('onboarding.dismiss', 'إخفاء القائمة')}
                            title={t('onboarding.dismiss', 'إخفاء القائمة')}
                        >
                            <X className="h-4 w-4" />
                        </button>
                    </div>
                </div>

                {/* Progress bar */}
                <div className="mt-3.5">
                    <div className="mb-1.5 flex items-center justify-between text-xs text-text-secondary">
                        <span>
                            {t('onboarding.progress_label', 'مستوى الإنجاز')}:{' '}
                            <strong className="font-semibold text-text-primary tabular-nums">
                                {progress.completed} {t('onboarding.of', 'من')} {progress.total} {t('onboarding.steps', 'خطوات')}
                            </strong>
                        </span>
                        <span className="font-semibold text-primary tabular-nums">{progress.percentage}%</span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-subtle">
                        <div
                            className="h-full rounded-full bg-primary transition-[width] duration-emphasized"
                            style={{ width: `${progress.percentage}%` }}
                        />
                    </div>
                </div>
            </div>

            {/* Steps Body */}
            {!collapsed && (
                <div className="divide-y divide-border">
                    {sections.map((section) => (
                        <div key={section.id} className="p-4 sm:p-5">
                            <h4 className="mb-3 flex items-center gap-2 text-xs font-semibold text-text-secondary">
                                <span className="h-1.5 w-1.5 rounded-full bg-primary" aria-hidden="true" />
                                <span dir="auto">{localize(section, 'title')}</span>
                            </h4>

                            <div className="divide-y divide-border rounded-card border border-border bg-surface-subtle/40">
                                {section.steps.map((step) => {
                                    const isDone = step.done;
                                    const isHighlighted = step.highlight && !isDone;

                                    return (
                                        <div
                                            key={step.id}
                                            className={`px-3.5 py-3 transition-colors ${
                                                isHighlighted ? 'bg-amber-50/60 dark:bg-amber-950/20' : ''
                                            }`}
                                        >
                                            <div className="flex items-start gap-3">
                                                <div className="mt-0.5 shrink-0">
                                                    {isDone ? (
                                                        <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                                                    ) : (
                                                        <Circle className="h-4 w-4 text-text-muted" aria-hidden="true" />
                                                    )}
                                                </div>

                                                <div className="min-w-0 flex-1">
                                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                                                            <span className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] font-medium text-text-muted border border-border tabular-nums">
                                                                {step.key}
                                                            </span>
                                                            <span
                                                                dir="auto"
                                                                className={`text-sm font-medium ${
                                                                    isDone
                                                                        ? 'text-text-muted line-through'
                                                                        : 'text-text-primary'
                                                                }`}
                                                            >
                                                                {localize(step, 'title')}
                                                            </span>
                                                            {isHighlighted && (
                                                                <span className="inline-flex items-center gap-1 rounded-control bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:bg-amber-950/50 dark:text-amber-300">
                                                                    <Palette className="h-3 w-3" aria-hidden="true" />
                                                                    {t('onboarding.highlight_badge', 'مهم للمخطط')}
                                                                </span>
                                                            )}
                                                        </div>

                                                        {!isDone && (
                                                            <button
                                                                type="button"
                                                                onClick={() => navigate(step.link)}
                                                                className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-primary hover:underline"
                                                            >
                                                                <span>{t('onboarding.go_to_step', 'الانتقال للخطوة')}</span>
                                                                <ArrowIcon className="h-3.5 w-3.5" aria-hidden="true" />
                                                            </button>
                                                        )}
                                                    </div>

                                                    <p dir="auto" className="mt-1 text-xs leading-relaxed text-text-secondary">
                                                        {localize(step, 'description')}
                                                    </p>

                                                    {/* Sub-steps */}
                                                    {step.sub_steps && step.sub_steps.length > 0 && (
                                                        <div className="mt-2 space-y-1 border-s-2 border-border ps-3">
                                                            {step.sub_steps.map((sub, idx) => (
                                                                <div
                                                                    key={sub.key}
                                                                    className="flex items-center gap-2 text-xs"
                                                                >
                                                                    {sub.done ? (
                                                                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                                                                    ) : (
                                                                        <Circle className="h-3.5 w-3.5 shrink-0 text-text-muted" aria-hidden="true" />
                                                                    )}
                                                                    <span
                                                                        dir="auto"
                                                                        className={
                                                                            sub.done
                                                                                ? 'tabular-nums text-text-muted line-through'
                                                                                : 'tabular-nums text-text-primary'
                                                                        }
                                                                    >
                                                                        {idx + 1}. {localize(sub, 'title')}
                                                                    </span>
                                                                </div>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </section>
    );
});

export default OnboardingChecklistWidget;
