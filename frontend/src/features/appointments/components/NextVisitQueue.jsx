import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
    Clock,
    Calendar,
    User,
    Phone,
    CalendarPlus,
    X,
    Inbox,
    ChevronDown,
    ChevronUp,
    Settings2,
} from 'lucide-react';
import { Button, Badge, EmptyState } from '@/shared/ui';
import FollowUpManagementModal from '@/features/care-sessions/FollowUpManagementModal';
import { useAuth } from '@/auth/useAuth';

export default function NextVisitQueue({
    requests = [],
    isLoading = false,
    doctors = [],
    onSchedule,
    onDismiss,
    defaultCollapsed = false,
    className = '',
}) {
    const { i18n } = useTranslation();
    const isAr = i18n.language?.startsWith('ar');
    const [statusFilter, setStatusFilter] = useState('requested');
    const [isCollapsed, setIsCollapsed] = useState(Boolean(defaultCollapsed));
    const [managingRequest, setManagingRequest] = useState(null);

    const { user } = useAuth();
    const role = (user?.role || '').toLowerCase();
    const permissionsList = Array.isArray(user?.permissions)
        ? user.permissions
        : (typeof user?.permissions === 'string' ? JSON.parse(user?.permissions || '[]') : []);

    const canManageClinicalFollowUp =
        ['admin', 'super_admin', 'doctor'].includes(role) ||
        permissionsList.includes('clinical:write') ||
        permissionsList.includes('clinical_write') ||
        permissionsList.includes('CLINICAL_WRITE');

    const filteredRequests = requests.filter(r => {
        if (statusFilter === 'all') return true;
        return r.status === statusFilter;
    });

    const pendingCount = requests.filter(r => r.status === 'requested').length;

    const formatDateTime = (val) => {
        if (!val) return null;
        try {
            return new Date(val).toLocaleString(
                isAr ? 'ar-EG' : 'en-US',
                { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
            );
        } catch {
            return val;
        }
    };

    return (
        <section
            data-testid="reception-next-visit-queue"
            aria-label={isAr ? 'طابور طلبات المتابعة السريرية' : 'Next-Visit Requests Queue'}
            className={`overflow-hidden rounded-card border border-border bg-surface ${className}`}
        >
            <div
                className={`flex flex-wrap items-center justify-between gap-2 ${
                    isCollapsed ? 'px-4 py-2.5' : 'border-b border-border px-4 py-3.5 sm:px-5 gap-3'
                }`}
            >
                <div className="flex items-center gap-2.5">
                    <div
                        className={`flex shrink-0 items-center justify-center rounded-control bg-primary/10 text-primary ${
                            isCollapsed ? 'h-8 w-8' : 'h-9 w-9'
                        }`}
                    >
                        <Inbox size={isCollapsed ? 16 : 18} aria-hidden="true" />
                    </div>
                    <div>
                        <div className="flex items-center gap-2">
                            <h3 className={`${isCollapsed ? 'text-sm' : 'text-base'} font-semibold text-text-primary`}>
                                {isAr ? 'طلبات المتابعة السريرية' : 'Next-Visit Requests'}
                            </h3>
                            {pendingCount > 0 ? (
                                <Badge
                                    variant="warning"
                                    size="xs"
                                    className="font-semibold tabular-nums"
                                    data-testid="nvr-pending-badge"
                                >
                                    {pendingCount} {isAr ? 'بالانتظار' : 'pending'}
                                </Badge>
                            ) : isCollapsed ? (
                                <span className="text-xs font-medium text-text-secondary tabular-nums">
                                    (0)
                                </span>
                            ) : null}
                        </div>
                        {!isCollapsed && (
                            <p className="text-xs text-text-secondary">
                                {isAr
                                    ? 'طلبات المواعيد المحالة من العيادة وبانتظار التنسيق المكتبي'
                                    : 'Chairside requests awaiting front-desk appointment booking'}
                            </p>
                        )}
                    </div>
                </div>

                <div className="flex items-center gap-2">
                    {!isCollapsed && (
                        <div className="inline-flex rounded-control border border-border bg-surface-subtle p-1 text-xs">
                            <button
                                type="button"
                                onClick={() => setStatusFilter('requested')}
                                className={`rounded-md px-2.5 py-1 font-semibold transition-colors ${
                                    statusFilter === 'requested'
                                        ? 'bg-primary text-white'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                                data-testid="nvr-filter-requested"
                            >
                                {isAr ? 'بالانتظار' : 'Pending'}
                            </button>
                            <button
                                type="button"
                                onClick={() => setStatusFilter('all')}
                                className={`rounded-md px-2.5 py-1 font-semibold transition-colors ${
                                    statusFilter === 'all'
                                        ? 'bg-primary text-white'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                                data-testid="nvr-filter-all"
                            >
                                {isAr ? 'الكل' : 'All'}
                            </button>
                        </div>
                    )}

                    <button
                        type="button"
                        onClick={() => setIsCollapsed(!isCollapsed)}
                        data-testid="nvr-collapse-toggle"
                        className="inline-flex h-9 items-center justify-center gap-1 rounded-control px-2.5 text-xs font-semibold text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                        aria-label={isCollapsed ? (isAr ? 'توسيع القائمة' : 'Expand queue') : (isAr ? 'طي القائمة' : 'Collapse queue')}
                        aria-expanded={!isCollapsed}
                    >
                        {isCollapsed && (
                            <span>{isAr ? 'عرض' : 'Show'}</span>
                        )}
                        {isCollapsed ? <ChevronDown size={18} /> : <ChevronUp size={18} />}
                    </button>
                </div>
            </div>

            {!isCollapsed && (
                <div className="p-4 sm:p-5">
                    {isLoading ? (
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            <div className="h-28 rounded-card bg-surface-subtle" />
                            <div className="h-28 rounded-card bg-surface-subtle" />
                        </div>
                    ) : filteredRequests.length === 0 ? (
                        <EmptyState
                            title={isAr ? 'لا توجد طلبات متابعة معلقة' : 'No pending follow-up requests'}
                            description={
                                isAr
                                    ? 'عندما يحدد الطبيب موعد المتابعة أو مدته من كرسي العلاج ستظهر الطلبات هنا.'
                                    : 'When chairside clinicians queue next appointments, they will appear here for front-desk booking.'
                            }
                            icon={Calendar}
                        />
                    ) : (
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            {filteredRequests.map((req) => (
                                <NextVisitCard
                                    key={req.id}
                                    request={req}
                                    isAr={isAr}
                                    formatDateTime={formatDateTime}
                                    onSchedule={onSchedule}
                                    onDismiss={onDismiss}
                                    canManage={canManageClinicalFollowUp}
                                    onManage={(mReq) => setManagingRequest(mReq)}
                                />
                            ))}
                        </div>
                    )}
                </div>
            )}

            {managingRequest && (
                <FollowUpManagementModal
                    isOpen={Boolean(managingRequest)}
                    request={managingRequest}
                    doctors={doctors}
                    onClose={() => setManagingRequest(null)}
                    onSuccess={() => setManagingRequest(null)}
                />
            )}
        </section>
    );
}

function NextVisitCard({ request, isAr, formatDateTime, onSchedule, onDismiss, canManage = false, onManage }) {
    const isPending = request.status === 'requested';
    const isScheduled = request.status === 'scheduled';

    const getStatusBadge = () => {
        switch (request.status) {
            case 'requested':
                return <Badge variant="warning" size="xs">{isAr ? 'مطلوب حجز' : 'Requested'}</Badge>;
            case 'scheduled':
                return <Badge variant="info" size="xs">{isAr ? 'مجدول' : 'Scheduled'}</Badge>;
            case 'completed':
                return <Badge variant="success" size="xs">{isAr ? 'مكتمل' : 'Completed'}</Badge>;
            case 'cancelled':
                return <Badge variant="default" size="xs">{isAr ? 'ملغي' : 'Cancelled'}</Badge>;
            default:
                return <Badge variant="default" size="xs">{request.status}</Badge>;
        }
    };

    return (
        <article
            data-testid={`next-visit-request-card-${request.id}`}
            className="flex flex-col justify-between rounded-card border border-border bg-surface-subtle/40 p-3.5 transition-colors hover:border-border-strong"
        >
            <div className="space-y-2.5">
                <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-control bg-primary/10 text-xs font-semibold text-primary">
                            <User size={15} aria-hidden="true" />
                        </div>
                        <div className="min-w-0">
                            <h4 className="truncate text-sm font-semibold text-text-primary" dir="auto">
                                {request.patient_name || (isAr ? 'مريض غير محدد' : 'Patient')}
                            </h4>
                            {request.patient_phone && (
                                <p className="flex items-center gap-1 text-xs text-text-secondary tabular-nums" dir="ltr">
                                    <Phone size={11} className="shrink-0" aria-hidden="true" />
                                    <span>{request.patient_phone}</span>
                                </p>
                            )}
                        </div>
                    </div>
                    {getStatusBadge()}
                </div>

                <div>
                    <p className="text-xs font-semibold text-text-primary line-clamp-2" dir="auto">
                        {request.reason}
                    </p>
                    {request.notes && (
                        <p className="mt-1 text-xs text-text-secondary line-clamp-2" dir="auto">
                            {request.notes}
                        </p>
                    )}
                </div>

                <div className="flex flex-wrap items-center gap-2.5 text-xs text-text-secondary tabular-nums">
                    <span className="inline-flex items-center gap-1 font-medium text-text-primary">
                        <Clock size={12} className="text-text-muted" aria-hidden="true" />
                        {request.suggested_duration_minutes || 30} {isAr ? 'دقيقة' : 'min'}
                    </span>
                    {request.preferred_time_window_start && (
                        <span className="inline-flex items-center gap-1 text-xs">
                            <Calendar size={12} className="text-text-muted" aria-hidden="true" />
                            {formatDateTime(request.preferred_time_window_start)}
                        </span>
                    )}
                </div>
            </div>

            <div className="mt-3.5 flex items-center justify-end gap-2 border-t border-border pt-3">
                {canManage && (
                    <Button
                        variant="ghost"
                        size="xs"
                        onClick={() => onManage && onManage(request)}
                        className="min-h-9 px-2 text-text-secondary hover:text-text-primary"
                        data-testid={`manage-request-btn-${request.id}`}
                        title={isAr ? 'إدارة المتابعة السريرية' : 'Manage Follow-up'}
                    >
                        <Settings2 size={15} className="me-1" aria-hidden="true" />
                        {isAr ? 'إدارة' : 'Manage'}
                    </Button>
                )}
                {isPending ? (
                    <>
                        <Button
                            variant="ghost"
                            size="xs"
                            onClick={() => onDismiss && onDismiss(request)}
                            className="min-h-9 px-2.5 text-text-secondary hover:text-danger"
                            data-testid={`dismiss-request-btn-${request.id}`}
                            title={isAr ? 'إلغاء الطلب' : 'Dismiss request'}
                        >
                            <X size={15} className="me-1" aria-hidden="true" />
                            {isAr ? 'صرف' : 'Dismiss'}
                        </Button>
                        <Button
                            variant="primary"
                            size="xs"
                            onClick={() => onSchedule && onSchedule(request)}
                            className="min-h-9 px-3"
                            data-testid={`schedule-request-btn-${request.id}`}
                        >
                            <CalendarPlus size={15} className="me-1.5" aria-hidden="true" />
                            {isAr ? 'حجز الموعد' : 'Book Appointment'}
                        </Button>
                    </>
                ) : isScheduled && request.fulfilled_appointment_id ? (
                    <span className="text-xs font-semibold text-primary tabular-nums">
                        {isAr ? `موعد رقم #${request.fulfilled_appointment_id}` : `Appt #${request.fulfilled_appointment_id}`}
                    </span>
                ) : null}
            </div>
        </article>
    );
}
