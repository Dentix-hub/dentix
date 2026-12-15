import { memo } from 'react';
import { useNavigate } from 'react-router-dom';
import { 
    Clock, 
    PlusCircle, 
    CreditCard, 
    AlertCircle, 
    ShieldAlert,
    ChevronLeft,
    ChevronRight
} from 'lucide-react';
import { formatDistanceToNow } from 'date-fns';
import { ar, enUS } from 'date-fns/locale';
import { useTranslation } from 'react-i18next';

const iconMap = {
    tenant: { icon: PlusCircle, color: 'text-emerald-600 dark:text-emerald-400', bg: 'bg-emerald-50 dark:bg-emerald-950/30' },
    payment: { icon: CreditCard, color: 'text-blue-600 dark:text-blue-400', bg: 'bg-blue-50 dark:bg-blue-950/30' },
    error: { icon: AlertCircle, color: 'text-rose-600 dark:text-rose-400', bg: 'bg-rose-50 dark:bg-rose-950/30' },
    audit: { icon: ShieldAlert, color: 'text-amber-600 dark:text-amber-400', bg: 'bg-amber-50 dark:bg-amber-950/30' }
};

const ActivityFeed = memo(function ActivityFeed({ activities = [] }) {
    const { t, i18n } = useTranslation();
    const navigate = useNavigate();
    const isRtl = i18n?.language?.startsWith('ar');

    if (!activities?.length) {
        return (
            <div className="rounded-card border border-border bg-surface p-8 text-center" dir={isRtl ? 'rtl' : 'ltr'}>
                <p className="text-text-secondary">{t('super_admin.activity.no_activity')}</p>
            </div>
        );
    }

    return (
        <div className="overflow-hidden rounded-card border border-border bg-surface" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="flex items-center justify-between border-b border-border p-5">
                <h3 className="flex items-center gap-2 text-lg font-bold text-text-primary">
                    <Clock size={20} className="text-primary" aria-hidden="true" />
                    {t('super_admin.activity.title')}
                </h3>
            </div>
            
            <div className="custom-scrollbar max-h-[500px] divide-y divide-border overflow-y-auto">
                {activities.map((activity, idx) => {
                    const Config = iconMap[activity.type] || iconMap.audit;
                    const hasLink = Boolean(activity.link && typeof activity.link === 'string');
                    return (
                        <div 
                            key={`${activity.type}-${activity.id}-${idx}`}
                            className={`group p-4 transition-colors hover:bg-surface-hover/50 ${hasLink ? 'cursor-pointer' : ''}`}
                            onClick={() => {
                                if (hasLink) {
                                    navigate(activity.link);
                                }
                            }}
                            role={hasLink ? 'button' : undefined}
                            tabIndex={hasLink ? 0 : undefined}
                            onKeyDown={(e) => {
                                if (hasLink && (e.key === 'Enter' || e.key === ' ')) {
                                    e.preventDefault();
                                    navigate(activity.link);
                                }
                            }}
                        >
                            <div className="flex gap-3.5">
                                <div className={`${Config.bg} self-start rounded-control p-2.5`}>
                                    <Config.icon size={20} className={Config.color} aria-hidden="true" />
                                </div>
                                <div className="min-w-0 flex-1">
                                    <div className="mb-0.5 flex items-start justify-between">
                                        <h4 className="truncate font-bold text-text-primary">
                                            {activity.title}
                                        </h4>
                                        <span className="ms-2 whitespace-nowrap rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] tabular-nums text-text-muted">
                                            {formatDistanceToNow(new Date(activity.timestamp), { 
                                                addSuffix: true, 
                                                locale: isRtl ? ar : enUS 
                                            })}
                                        </span>
                                    </div>
                                    <p className="line-clamp-2 text-sm text-text-secondary">
                                        {activity.description}
                                    </p>
                                </div>
                                {hasLink && (
                                    <div className="self-center opacity-0 transition-opacity group-hover:opacity-100">
                                        {isRtl ? <ChevronLeft size={16} className="text-text-muted" aria-hidden="true" /> : <ChevronRight size={16} className="text-text-muted" aria-hidden="true" />}
                                    </div>
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
});

export default ActivityFeed;

