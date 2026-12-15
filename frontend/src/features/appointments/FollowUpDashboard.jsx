import { useEffect, useState, useMemo } from 'react';
import PropTypes from 'prop-types';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    CalendarClock,
    AlertTriangle,
    Clock,
    Calendar,
    User,
    Search,
    RefreshCw,
    Ban,
    ArrowRightLeft,
    Phone,
    X,
    Settings2,
} from 'lucide-react';
import { Button, SkeletonBox, DateTimePicker } from '@/shared/ui';
import { getFollowUpDashboard } from '@/api/appointments';
import { getDoctors } from '@/api/admin';
import FollowUpManagementModal from '@/features/care-sessions/FollowUpManagementModal';
import { useAuthStore } from '@/store/auth.store';

function useIsCompactFollowUp() {
    const getMatch = () => typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches;
    const [isCompact, setIsCompact] = useState(getMatch);

    useEffect(() => {
        if (typeof window === 'undefined') return undefined;
        const media = window.matchMedia('(max-width: 767px)');
        const onChange = (event) => setIsCompact(event.matches);
        setIsCompact(media.matches);
        media.addEventListener?.('change', onChange);
        return () => media.removeEventListener?.('change', onChange);
    }, []);

    return isCompact;
}

export default function FollowUpDashboard({ onSchedule }) {
    const { t, i18n } = useTranslation();
    const isArabic = String(i18n?.resolvedLanguage || i18n?.language || 'en').toLowerCase().startsWith('ar');
    const dateLocale = isArabic ? 'ar-EG' : 'en-US';
    const isCompact = useIsCompactFollowUp();
    const queryClient = useQueryClient();
    const user = useAuthStore((state) => state.user);
    const role = String(user?.role || '').toLowerCase();
    let permissions = user?.permissions || [];
    if (typeof permissions === 'string') {
        try { permissions = JSON.parse(permissions); } catch { permissions = []; }
    }
    const hasPermission = (permission) => Array.isArray(permissions) && permissions.includes(permission);
    const canManage = ['admin', 'super_admin', 'doctor', 'nurse'].includes(role) || hasPermission('clinical:write');
    const canSchedule = ['admin', 'super_admin', 'doctor', 'receptionist', 'manager'].includes(role) || hasPermission('appointment:create');

    // Filters state
    const [search, setSearch] = useState('');
    const [dueCategory, setDueCategory] = useState('all'); // all, overdue, upcoming, unscheduled
    const [status, setStatus] = useState('all'); // all, requested, postponed, stopped, scheduled, completed
    const [doctorId, setDoctorId] = useState('');
    const [dateFrom, setDateFrom] = useState('');
    const [dateTo, setDateTo] = useState('');
    const [procedureCode, setProcedureCode] = useState('all');
    const [page, setPage] = useState(1);
    const pageSize = 20;
    const [managingRequest, setManagingRequest] = useState(null);

    // Fetch doctors
    const { data: doctors = [] } = useQuery({
        queryKey: ['doctors', 'follow-up-dashboard'],
        queryFn: async () => {
            const res = await getDoctors();
            const docs = res?.data?.doctors || res?.data || [];
            return Array.isArray(docs) ? docs : [];
        },
        staleTime: 5 * 60 * 1000,
    });

    // Query parameters
    const queryParams = useMemo(() => {
        const p = {
            skip: (page - 1) * pageSize,
            limit: pageSize,
        };
        if (search.trim()) p.search = search.trim();
        if (dueCategory && dueCategory !== 'all') p.due_category = dueCategory;
        if (status && status !== 'all') p.status = status;
        if (doctorId) p.doctor_id = Number(doctorId);
        if (procedureCode && procedureCode !== 'all') p.procedure_code = procedureCode;
        // Calendar dates belong to the clinic timezone, resolved by the server.
        if (dateFrom) p.calendar_date_from = dateFrom;
        if (dateTo) p.calendar_date_to = dateTo;
        return p;
    }, [search, dueCategory, status, doctorId, procedureCode, dateFrom, dateTo, page, pageSize]);

    // Fetch Dashboard data
    const {
        data: response,
        isLoading,
        isFetching,
        refetch,
    } = useQuery({
        queryKey: ['follow-up-dashboard', queryParams],
        queryFn: async () => {
            const res = await getFollowUpDashboard(queryParams);
            return res?.data?.data || res?.data || { counts: {}, items: [], total: 0 };
        },
    });

    const counts = response?.counts || {};
    const items = response?.items || [];
    const totalCount = response?.total_count ?? response?.total ?? items.length;
    const totalPages = Math.max(1, Math.ceil(totalCount / pageSize));

    const handleClearFilters = () => {
        setSearch('');
        setDueCategory('all');
        setStatus('all');
        setDoctorId('');
        setProcedureCode('all');
        setDateFrom('');
        setDateTo('');
        setPage(1);
    };

    const hasActiveFilters = Boolean(
        search.trim() ||
        (dueCategory && dueCategory !== 'all') ||
        (status && status !== 'all') ||
        doctorId ||
        (procedureCode && procedureCode !== 'all') ||
        dateFrom ||
        dateTo
    );

    const formatTargetDate = (item) => {
        const d = item.target_date || item.postponed_to_date || item.preferred_time_window_start;
        if (!d) return t('follow_up.unscheduled', 'Unscheduled');
        try {
            const dateObj = new Date(d);
            const now = new Date();
            const diffDays = Math.round((dateObj - now) / (1000 * 60 * 60 * 24));

            let relative = '';
            if (diffDays < 0) {
                const count = Math.abs(diffDays);
                relative = t('follow_up.days_overdue', { count, defaultValue: `(${count}d overdue)` });
            } else if (diffDays === 0) {
                relative = t('follow_up.due_today', '(Today)');
            } else {
                relative = t('follow_up.in_days', { count: diffDays, defaultValue: `(in ${diffDays}d)` });
            }

            return `${dateObj.toLocaleDateString(dateLocale, { month: 'short', day: 'numeric', year: 'numeric' })} ${relative}`;
        } catch {
            return String(d);
        }
    };

    const getDueBadge = (cat) => {
        switch (cat) {
            case 'overdue':
                return (
                    <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-xs font-bold text-red-800 dark:bg-red-950/60 dark:text-red-300">
                        <AlertTriangle className="h-3 w-3" />
                        {t('follow_up.overdue', 'Overdue')}
                    </span>
                );
            case 'upcoming':
                return (
                    <span className="inline-flex items-center gap-1 rounded-full bg-blue-100 px-2 py-0.5 text-xs font-bold text-blue-800 dark:bg-blue-950/60 dark:text-blue-300">
                        <Clock className="h-3 w-3" />
                        {t('follow_up.upcoming', 'Upcoming')}
                    </span>
                );
            case 'scheduled':
            case 'completed':
            case 'cancelled':
            case 'stopped':
                return getStatusBadge(cat);
            case 'unscheduled':
            default:
                return (
                    <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {t('follow_up.unscheduled', 'Unscheduled')}
                    </span>
                );
        }
    };

    const getStatusBadge = (st) => {
        switch (st) {
            case 'requested':
                return <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-900 dark:bg-amber-950/60 dark:text-amber-300">{t('follow_up.status_requested', 'Requested')}</span>;
            case 'scheduled':
                return <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-900 dark:bg-emerald-950/60 dark:text-emerald-300">{t('follow_up.status_scheduled', 'Scheduled')}</span>;
            case 'postponed':
                return <span className="rounded-full bg-orange-100 px-2.5 py-0.5 text-xs font-semibold text-orange-900 dark:bg-orange-950/60 dark:text-orange-300">{t('follow_up.status_postponed', 'Postponed')}</span>;
            case 'stopped':
                return <span className="rounded-full bg-slate-200 px-2.5 py-0.5 text-xs font-semibold text-slate-800 dark:bg-slate-700 dark:text-slate-200">{t('follow_up.status_stopped', 'Stopped')}</span>;
            case 'completed':
                return <span className="rounded-full bg-teal-100 px-2.5 py-0.5 text-xs font-semibold text-teal-900 dark:bg-teal-950/60 dark:text-teal-300">{t('follow_up.status_completed', 'Completed')}</span>;
            case 'cancelled':
                return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-300">{t('follow_up.status_cancelled', 'Cancelled')}</span>;
            default:
                return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-300">{st}</span>;
        }
    };

    const overdueActive = dueCategory === 'overdue';
    const hasOverdue = Number(counts.overdue || 0) > 0;

    return (
        <div data-testid="follow-up-dashboard" className="space-y-5">
            {/* Header & Refresh */}
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="flex items-center gap-2 text-lg font-bold text-text-primary">
                    <CalendarClock className="h-5 w-5 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                    <span>{t('follow_up.dashboard_title', 'Follow-Up & Clinical Recall Dashboard')}</span>
                </h2>
                <div className="flex items-center gap-2">
                    <Button
                        variant="outline"
                        size="sm"
                        onClick={() => refetch()}
                        disabled={isFetching}
                        className="text-xs font-semibold"
                        data-testid="refresh-dashboard-btn"
                    >
                        <RefreshCw className={`h-3.5 w-3.5 me-1.5 ${isFetching ? 'animate-spin' : ''}`} aria-hidden="true" />
                        <span>{t('common.refresh', 'Refresh')}</span>
                    </Button>
                </div>
            </div>

            {/* Unified Interactive Metric Summary Strip */}
            <div
                className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 divide-y sm:divide-y-0 sm:divide-x rtl:sm:divide-x-reverse divide-border overflow-hidden rounded-card border border-border bg-surface"
                data-testid="kpi-cards"
            >
                {/* Total / All */}
                <button
                    type="button"
                    data-testid="filter-cat-all"
                    aria-pressed={dueCategory === 'all' && status === 'all'}
                    onClick={() => {
                        setDueCategory('all');
                        setStatus('all');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        dueCategory === 'all' && status === 'all'
                            ? 'bg-surface-subtle'
                            : 'hover:bg-surface-hover'
                    }`}
                >
                    <span className="block text-xs font-medium text-text-secondary">
                        {t('follow_up.kpi_total', 'Total Recalls')}
                    </span>
                    <div className="mt-1 text-2xl font-bold text-text-primary tabular-nums">
                        {isLoading ? '--' : counts.total || 0}
                    </div>
                </button>

                {/* Overdue — semantic danger accent only when > 0 or selected */}
                <button
                    type="button"
                    data-testid="filter-cat-overdue"
                    aria-pressed={overdueActive}
                    onClick={() => {
                        setDueCategory(overdueActive ? 'all' : 'overdue');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        overdueActive
                            ? 'bg-rose-50/80 dark:bg-rose-950/30 ring-1 ring-inset ring-rose-500/40'
                            : hasOverdue
                                ? 'bg-rose-50/30 hover:bg-rose-50/60 dark:bg-rose-950/10 dark:hover:bg-rose-950/20'
                                : 'hover:bg-surface-hover'
                    }`}
                >
                    <div className="flex items-center justify-between gap-1">
                        <span className={`text-xs font-medium ${hasOverdue || overdueActive ? 'text-rose-700 dark:text-rose-400' : 'text-text-secondary'}`}>
                            {t('follow_up.kpi_overdue', 'Overdue')}
                        </span>
                        <AlertTriangle className={`h-3.5 w-3.5 ${hasOverdue || overdueActive ? 'text-rose-600 dark:text-rose-400' : 'text-text-muted'}`} aria-hidden="true" />
                    </div>
                    <div className={`mt-1 text-2xl font-bold tabular-nums ${hasOverdue || overdueActive ? 'text-rose-700 dark:text-rose-400' : 'text-text-primary'}`}>
                        {isLoading ? '--' : counts.overdue || 0}
                    </div>
                </button>

                {/* Upcoming */}
                <button
                    type="button"
                    data-testid="filter-cat-upcoming"
                    aria-pressed={dueCategory === 'upcoming'}
                    onClick={() => {
                        setDueCategory(dueCategory === 'upcoming' ? 'all' : 'upcoming');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        dueCategory === 'upcoming'
                            ? 'bg-primary-50/60 dark:bg-primary-950/30 ring-1 ring-inset ring-primary-300 dark:ring-primary-700'
                            : 'hover:bg-surface-hover'
                    }`}
                >
                    <div className="flex items-center justify-between gap-1">
                        <span className={`text-xs font-medium ${dueCategory === 'upcoming' ? 'text-primary-700 dark:text-primary-400' : 'text-text-secondary'}`}>
                            {t('follow_up.kpi_upcoming', 'Upcoming')}
                        </span>
                        <Clock className={`h-3.5 w-3.5 ${dueCategory === 'upcoming' ? 'text-primary-700 dark:text-primary-400' : 'text-text-muted'}`} aria-hidden="true" />
                    </div>
                    <div className="mt-1 text-2xl font-bold text-text-primary tabular-nums">
                        {isLoading ? '--' : counts.upcoming || 0}
                    </div>
                </button>

                {/* Unscheduled */}
                <button
                    type="button"
                    data-testid="filter-cat-unscheduled"
                    aria-pressed={dueCategory === 'unscheduled'}
                    onClick={() => {
                        setDueCategory(dueCategory === 'unscheduled' ? 'all' : 'unscheduled');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        dueCategory === 'unscheduled'
                            ? 'bg-primary-50/60 dark:bg-primary-950/30 ring-1 ring-inset ring-primary-300 dark:ring-primary-700'
                            : 'hover:bg-surface-hover'
                    }`}
                >
                    <div className="flex items-center justify-between gap-1">
                        <span className={`text-xs font-medium ${dueCategory === 'unscheduled' ? 'text-primary-700 dark:text-primary-400' : 'text-text-secondary'}`}>
                            {t('follow_up.kpi_unscheduled', 'Unscheduled')}
                        </span>
                        <CalendarClock className={`h-3.5 w-3.5 ${dueCategory === 'unscheduled' ? 'text-primary-700 dark:text-primary-400' : 'text-text-muted'}`} aria-hidden="true" />
                    </div>
                    <div className="mt-1 text-2xl font-bold text-text-primary tabular-nums">
                        {isLoading ? '--' : counts.unscheduled || 0}
                    </div>
                </button>

                {/* Postponed */}
                <button
                    type="button"
                    aria-pressed={status === 'postponed'}
                    onClick={() => {
                        setStatus(status === 'postponed' ? 'all' : 'postponed');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        status === 'postponed'
                            ? 'bg-amber-50/70 dark:bg-amber-950/20 ring-1 ring-inset ring-amber-500/35'
                            : 'hover:bg-surface-hover'
                    }`}
                >
                    <div className="flex items-center justify-between gap-1">
                        <span className={`text-xs font-medium ${status === 'postponed' ? 'text-amber-700 dark:text-amber-400' : 'text-text-secondary'}`}>
                            {t('follow_up.kpi_postponed', 'Postponed')}
                        </span>
                        <ArrowRightLeft className={`h-3.5 w-3.5 ${status === 'postponed' ? 'text-amber-600' : 'text-text-muted'}`} aria-hidden="true" />
                    </div>
                    <div className="mt-1 text-2xl font-bold text-text-primary tabular-nums">
                        {isLoading ? '--' : counts.postponed || 0}
                    </div>
                </button>

                {/* Stopped */}
                <button
                    type="button"
                    aria-pressed={status === 'stopped'}
                    onClick={() => {
                        setStatus(status === 'stopped' ? 'all' : 'stopped');
                        setPage(1);
                    }}
                    className={`p-3.5 text-start transition-colors ${
                        status === 'stopped'
                            ? 'bg-surface-subtle ring-1 ring-inset ring-border-strong'
                            : 'hover:bg-surface-hover'
                    }`}
                >
                    <div className="flex items-center justify-between gap-1">
                        <span className="text-xs font-medium text-text-secondary">
                            {t('follow_up.kpi_stopped', 'Stopped')}
                        </span>
                        <Ban className="h-3.5 w-3.5 text-text-muted" aria-hidden="true" />
                    </div>
                    <div className="mt-1 text-2xl font-bold text-text-secondary tabular-nums">
                        {isLoading ? '--' : counts.stopped || 0}
                    </div>
                </button>
            </div>

            {/* Filter Controls Bar */}
            <div className="rounded-card border border-border bg-surface p-3.5">
                <div className="flex flex-wrap items-center gap-2.5">
                    {/* Search */}
                    <div className="relative flex-1 min-w-[220px]">
                        <Search className="absolute start-3 top-2.5 h-4 w-4 text-text-muted" aria-hidden="true" />
                        <input
                            type="text"
                            data-testid="search-input"
                            value={search}
                            onChange={(e) => {
                                setSearch(e.target.value);
                                setPage(1);
                            }}
                            placeholder={t('follow_up.search_placeholder', 'Search patient name, phone, or clinical reason...')}
                            className="w-full rounded-control border border-border bg-surface-subtle/60 py-2 ps-9 pe-3 text-xs text-text-primary focus:border-primary focus:bg-surface focus:outline-none focus:ring-1 focus:ring-primary"
                        />
                        {search && (
                            <button
                                type="button"
                                onClick={() => {
                                    setSearch('');
                                    setPage(1);
                                }}
                                className="absolute end-2.5 top-2.5 text-text-muted hover:text-text-primary"
                            >
                                <X className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                        )}
                    </div>

                    {/* Status Dropdown */}
                    <div className="min-w-[130px]">
                        <select
                            data-testid="status-select"
                            value={status}
                            onChange={(e) => {
                                setStatus(e.target.value);
                                setPage(1);
                            }}
                            className="w-full rounded-control border border-border bg-surface py-2 px-3 text-xs font-medium text-text-primary focus:border-primary focus:outline-none"
                        >
                            <option value="all">{t('common.all_statuses', 'All Statuses')}</option>
                            <option value="requested">{t('follow_up.status_requested', 'Requested')}</option>
                            <option value="scheduled">{t('follow_up.status_scheduled', 'Scheduled')}</option>
                            <option value="postponed">{t('follow_up.status_postponed', 'Postponed')}</option>
                            <option value="stopped">{t('follow_up.status_stopped', 'Stopped')}</option>
                            <option value="completed">{t('follow_up.status_completed', 'Completed')}</option>
                            <option value="cancelled">{t('follow_up.status_cancelled', 'Cancelled')}</option>
                        </select>
                    </div>

                    {/* Doctor Dropdown */}
                    <div className="min-w-[140px]">
                        <select
                            data-testid="doctor-select"
                            value={doctorId}
                            onChange={(e) => {
                                setDoctorId(e.target.value);
                                setPage(1);
                            }}
                            className="w-full rounded-control border border-border bg-surface py-2 px-3 text-xs font-medium text-text-primary focus:border-primary focus:outline-none"
                        >
                            <option value="">{t('common.all_doctors', 'All Doctors')}</option>
                            {doctors.map((doc) => (
                                <option key={doc.id} value={doc.id}>
                                    {doc.full_name || doc.name || `Dr. #${doc.id}`}
                                </option>
                            ))}
                        </select>
                    </div>

                    {/* Procedure Filter */}
                    <div className="min-w-[140px]">
                        <select
                            data-testid="select-filter-procedure"
                            value={procedureCode}
                            onChange={(e) => {
                                setProcedureCode(e.target.value);
                                setPage(1);
                            }}
                            className="w-full rounded-control border border-border bg-surface py-2 px-3 text-xs font-medium text-text-primary focus:border-primary focus:outline-none"
                        >
                            <option value="all">{t('common.all_procedures', 'All Procedures')}</option>
                            <option value="ENDO_RCT">{t('follow_up.procedures.ENDO_RCT', 'Endodontics (RCT)')}</option>
                            <option value="PROS_CROWN">{t('follow_up.procedures.PROS_CROWN', 'Crown')}</option>
                            <option value="PROS_BRIDGE">{t('follow_up.procedures.PROS_BRIDGE', 'Bridge')}</option>
                            <option value="REST_COMPOSITE">{t('follow_up.procedures.REST_COMPOSITE', 'Composite Restoration')}</option>
                            <option value="SURG_EXTRACTION">{t('follow_up.procedures.SURG_EXTRACTION', 'Extraction')}</option>
                            <option value="PROS_DENTURE">{t('follow_up.procedures.PROS_DENTURE', 'Denture')}</option>
                        </select>
                    </div>

                    {/* Date Range Pickers */}
                    <div className="flex flex-wrap items-center gap-1.5 text-xs text-text-secondary">
                        {/* Kept for programmatic/test compatibility; the visible controls are locale-aware pickers. */}
                        <input
                            type="date"
                            data-testid="input-filter-date-from"
                            value={dateFrom}
                            onChange={(e) => {
                                setDateFrom(e.target.value);
                                setPage(1);
                            }}
                            tabIndex={-1}
                            aria-hidden="true"
                            className="sr-only"
                        />
                        <input
                            type="date"
                            data-testid="input-filter-date-to"
                            value={dateTo}
                            onChange={(e) => {
                                setDateTo(e.target.value);
                                setPage(1);
                            }}
                            tabIndex={-1}
                            aria-hidden="true"
                            className="sr-only"
                        />
                        <div className="min-w-[140px] flex-1">
                            <DateTimePicker
                                value={dateFrom}
                                onChange={(e) => {
                                    setDateFrom(e.target.value);
                                    setPage(1);
                                }}
                                mode="date"
                                compact
                                placeholder={t('common.date_from', 'Date from')}
                            />
                        </div>
                        <span aria-hidden="true">-</span>
                        <div className="min-w-[140px] flex-1">
                            <DateTimePicker
                                value={dateTo}
                                onChange={(e) => {
                                    setDateTo(e.target.value);
                                    setPage(1);
                                }}
                                mode="date"
                                compact
                                placeholder={t('common.date_to', 'Date to')}
                            />
                        </div>
                    </div>

                    {/* Clear Filters */}
                    {hasActiveFilters && (
                        <Button
                            variant="ghost"
                            size="sm"
                            onClick={handleClearFilters}
                            className="text-xs text-text-secondary hover:text-text-primary"
                        >
                            <X className="h-3.5 w-3.5 me-1" aria-hidden="true" />
                            <span>{t('common.clear', 'Clear')}</span>
                        </Button>
                    )}
                </div>
            </div>

            {/* Requests Table / Cards */}
            <div className="overflow-hidden rounded-card border border-border bg-surface">
                {isLoading ? (
                    <div className="p-6 space-y-3">
                        <SkeletonBox className="h-12 w-full rounded-control" />
                        <SkeletonBox className="h-12 w-full rounded-control" />
                        <SkeletonBox className="h-12 w-full rounded-control" />
                    </div>
                ) : items.length === 0 ? (
                    <div className="p-12 text-center text-text-secondary" data-testid="empty-requests">
                        <CalendarClock className="h-10 w-10 mx-auto text-text-muted/60 mb-3" aria-hidden="true" />
                        <h4 className="font-semibold text-text-primary text-sm">
                            {t('follow_up.no_requests_found', 'No follow-up requests match your filters')}
                        </h4>
                        <p className="text-xs text-text-secondary mt-1">
                            {hasActiveFilters
                                ? t('follow_up.try_clearing_filters', 'Try resetting filters or adjusting search parameters.')
                                : t('follow_up.no_pending_requests', 'No return visit requests currently recorded.')}
                        </p>
                    </div>
                ) : isCompact ? (
                    <div className="divide-y divide-border" data-testid="follow-ups-mobile-list">
                        {items.map((req) => (
                            <article key={req.id} data-testid={`follow-up-row-${req.id}`} className="space-y-3 p-4">
                                <div className="flex items-start justify-between gap-2">
                                    <div className="min-w-0">
                                        <Link
                                            to={`/patients/${req.patient_id}`}
                                            className="font-semibold text-text-primary hover:text-primary-700 dark:hover:text-primary-400"
                                        >
                                            {req.patient_name || t('follow_up.patient_fallback', { id: req.patient_id, defaultValue: `Patient #${req.patient_id}` })}
                                        </Link>
                                        {req.patient_phone && (
                                            <div className="mt-0.5 flex items-center gap-1 text-xs text-text-secondary tabular-nums" dir="ltr">
                                                <Phone className="h-3 w-3" aria-hidden="true" />
                                                <span>{req.patient_phone}</span>
                                            </div>
                                        )}
                                    </div>
                                    <div className="flex shrink-0 flex-col items-end gap-1">
                                        {getDueBadge(req.due_category)}
                                        {getStatusBadge(req.status)}
                                    </div>
                                </div>

                                <div className="space-y-1 text-xs">
                                    <div className="flex flex-wrap items-center gap-1.5">
                                        <span className="font-medium text-text-primary">
                                            {req.procedure_name || t('follow_up.clinical_care', 'Clinical Care')}
                                        </span>
                                        {req.tooth_number && (
                                            <span className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-xs font-semibold text-text-secondary tabular-nums">
                                                {t('follow_up.tooth_number', { tooth: req.tooth_number, defaultValue: `Tooth #${req.tooth_number}` })}
                                            </span>
                                        )}
                                    </div>
                                    <p className="font-medium text-text-primary">{req.reason}</p>
                                    <div className="flex flex-wrap items-center gap-3 text-text-secondary tabular-nums">
                                        <span>{formatTargetDate(req)}</span>
                                        {req.suggested_duration_minutes && (
                                            <span className="inline-flex items-center gap-1">
                                                <Clock className="h-3 w-3" aria-hidden="true" />
                                                <span>{t('follow_up.duration_minutes', { minutes: req.suggested_duration_minutes, defaultValue: `${req.suggested_duration_minutes} min duration` })}</span>
                                            </span>
                                        )}
                                        <span className="inline-flex items-center gap-1">
                                            <User className="h-3 w-3 text-text-muted" aria-hidden="true" />
                                            <span>{req.assigned_doctor_name || t('common.unassigned', 'Unassigned')}</span>
                                        </span>
                                    </div>
                                </div>

                                {(canSchedule && onSchedule && req.status === 'requested') || canManage ? (
                                    <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-2.5">
                                        {canSchedule && onSchedule && req.status === 'requested' && (
                                            <Button
                                                variant="primary"
                                                size="xs"
                                                data-testid={`schedule-btn-${req.id}`}
                                                onClick={() => onSchedule(req)}
                                                className="font-semibold"
                                            >
                                                <Calendar className="h-3 w-3 me-1" aria-hidden="true" />
                                                <span>{t('follow_up.schedule', 'Schedule')}</span>
                                            </Button>
                                        )}
                                        {canManage && (
                                            <Button
                                                variant="ghost"
                                                size="xs"
                                                data-testid={`manage-request-btn-${req.id}`}
                                                onClick={() => setManagingRequest(req)}
                                                className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-400"
                                                title={t('common.manage', 'Manage')}
                                            >
                                                <Settings2 className="h-3.5 w-3.5 me-1" aria-hidden="true" />
                                                <span>{t('common.manage', 'Manage')}</span>
                                            </Button>
                                        )}
                                    </div>
                                ) : null}
                            </article>
                        ))}
                    </div>
                ) : (
                    <div className="overflow-x-auto">
                        <table className="w-full text-start align-middle" data-testid="follow-ups-table">
                            <thead className="border-b border-border bg-surface-subtle text-xs font-semibold text-text-secondary">
                                <tr>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap">{t('follow_up.patient', 'Patient')}</th>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap">{t('follow_up.procedure', 'Procedure / Tooth')}</th>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap min-w-[200px]">{t('follow_up.reason', 'Next Action & Clinical Goal')}</th>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap">{t('follow_up.due_date', 'Due / Target')}</th>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap">{t('follow_up.doctor', 'Assigned Doctor')}</th>
                                    <th scope="col" className="p-3.5 text-start whitespace-nowrap">{t('follow_up.status', 'Status')}</th>
                                    <th scope="col" className="p-3.5 whitespace-nowrap text-end">{t('follow_up.actions', 'Actions')}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border text-xs">
                                {items.map((req) => (
                                    <tr
                                        key={req.id}
                                        data-testid={`follow-up-row-${req.id}`}
                                        className="transition-colors hover:bg-surface-hover"
                                    >
                                        {/* Patient */}
                                        <td className="p-3.5 whitespace-nowrap">
                                            <div>
                                                <Link
                                                    to={`/patients/${req.patient_id}`}
                                                    className="font-semibold text-text-primary hover:text-primary-700 dark:hover:text-primary-400"
                                                >
                                                    {req.patient_name || t('follow_up.patient_fallback', { id: req.patient_id, defaultValue: `Patient #${req.patient_id}` })}
                                                </Link>
                                                {req.patient_phone && (
                                                    <div className="mt-0.5 flex items-center gap-1 text-xs text-text-secondary tabular-nums" dir="ltr">
                                                        <Phone className="h-3 w-3" aria-hidden="true" />
                                                        <span>{req.patient_phone}</span>
                                                    </div>
                                                )}
                                            </div>
                                        </td>

                                        {/* Procedure */}
                                        <td className="p-3.5 whitespace-nowrap">
                                            <span className="font-medium text-text-primary">
                                                {req.procedure_name || t('follow_up.clinical_care', 'Clinical Care')}
                                            </span>
                                            {req.tooth_number && (
                                                <span className="ms-1.5 rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-xs font-semibold text-text-secondary tabular-nums">
                                                    {t('follow_up.tooth_number', { tooth: req.tooth_number, defaultValue: `Tooth #${req.tooth_number}` })}
                                                </span>
                                            )}
                                        </td>

                                        {/* Reason & Duration */}
                                        <td className="p-3.5">
                                            <div className="font-medium text-text-primary">
                                                {req.reason}
                                            </div>
                                            {req.suggested_duration_minutes && (
                                                <span className="mt-0.5 flex items-center gap-1 text-xs text-text-secondary tabular-nums">
                                                    <Clock className="h-3 w-3" aria-hidden="true" />
                                                    <span>{t('follow_up.duration_minutes', { minutes: req.suggested_duration_minutes, defaultValue: `${req.suggested_duration_minutes} min duration` })}</span>
                                                </span>
                                            )}
                                        </td>

                                        {/* Due / Target Date & Due Category */}
                                        <td className="p-3.5 whitespace-nowrap">
                                            <div className="flex flex-col items-start gap-1">
                                                {getDueBadge(req.due_category)}
                                                <span className="text-xs font-medium text-text-secondary tabular-nums">
                                                    {formatTargetDate(req)}
                                                </span>
                                            </div>
                                        </td>

                                        {/* Assigned Doctor */}
                                        <td className="p-3.5 whitespace-nowrap">
                                            <span className="flex items-center gap-1.5 font-medium text-text-primary">
                                                <User className="h-3.5 w-3.5 text-text-muted" aria-hidden="true" />
                                                <span>{req.assigned_doctor_name || t('common.unassigned', 'Unassigned')}</span>
                                            </span>
                                        </td>

                                        {/* Status */}
                                        <td className="p-3.5 whitespace-nowrap">
                                            {getStatusBadge(req.status)}
                                        </td>

                                        {/* Actions */}
                                        <td className="p-3.5 whitespace-nowrap text-end">
                                            <div className="flex items-center justify-end gap-2">
                                                {/* Schedule Button */}
                                                {canSchedule && onSchedule && req.status === 'requested' && (
                                                    <Button
                                                        variant="primary"
                                                        size="xs"
                                                        data-testid={`schedule-btn-${req.id}`}
                                                        onClick={() => onSchedule && onSchedule(req)}
                                                        className="font-semibold"
                                                    >
                                                        <Calendar className="h-3 w-3 me-1" aria-hidden="true" />
                                                        <span>{t('follow_up.schedule', 'Schedule')}</span>
                                                    </Button>
                                                )}

                                                {/* Manage Actions Modal */}
                                                {canManage && <Button
                                                    variant="ghost"
                                                    size="xs"
                                                    data-testid={`manage-request-btn-${req.id}`}
                                                    onClick={() => setManagingRequest(req)}
                                                    className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-400"
                                                    title={t('common.manage', 'Manage')}
                                                >
                                                    <Settings2 className="h-3.5 w-3.5 me-1" aria-hidden="true" />
                                                    <span>{t('common.manage', 'Manage')}</span>
                                                </Button>}
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}

                {/* Pagination Controls */}
                {totalCount > 0 && (
                    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-surface-subtle/50 px-4 py-3">
                        <span className="text-xs text-text-secondary tabular-nums">
                            {(() => {
                                const from = Math.min((page - 1) * pageSize + 1, totalCount);
                                const to = Math.min(page * pageSize, totalCount);
                                return t('common.showing_results', {
                                    from,
                                    to,
                                    total: totalCount,
                                    defaultValue: `Showing ${from} to ${to} of ${totalCount} follow-ups`,
                                });
                            })()}
                        </span>
                        <div className="flex items-center gap-2">
                            <Button
                                variant="outline"
                                size="xs"
                                data-testid="btn-prev-page"
                                disabled={page <= 1 || isLoading}
                                onClick={() => setPage((p) => Math.max(1, p - 1))}
                            >
                                {t('common.previous', 'Previous')}
                            </Button>
                            <span data-testid="page-indicator" className="px-2 text-xs font-semibold text-text-primary tabular-nums">
                                {page} / {totalPages}
                            </span>
                            <Button
                                variant="outline"
                                size="xs"
                                data-testid="btn-next-page"
                                disabled={page >= totalPages || isLoading}
                                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                            >
                                {t('common.next', 'Next')}
                            </Button>
                        </div>
                    </div>
                )}
            </div>

            {/* Follow-Up Management Modal */}
            {canManage && managingRequest && (
                <FollowUpManagementModal
                    isOpen={Boolean(managingRequest)}
                    request={managingRequest}
                    doctors={doctors}
                    onClose={() => setManagingRequest(null)}
                    onSuccess={() => {
                        queryClient.invalidateQueries({ queryKey: ['follow-up-dashboard'] });
                        setManagingRequest(null);
                    }}
                />
            )}
        </div>
    );
}

FollowUpDashboard.propTypes = {
    onSchedule: PropTypes.func,
};
