import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import {
    DndContext,
    DragOverlay,
    closestCorners,
    KeyboardSensor,
    PointerSensor,
    useSensor,
    useSensors
} from '@dnd-kit/core';
import {
    SortableContext,
    sortableKeyboardCoordinates,
    verticalListSortingStrategy,
    useSortable
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import {
    Calendar,
    Clock,
    Plus,
    User,
    CheckCircle,
    Trash2,
    LayoutGrid,
    List as ListIcon,
    Home,
    GripVertical,
    StickyNote,
    Edit2,
    CalendarClock,
    Search,
    X
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import { createAppointment, deleteAppointment } from '@/api';
import { getAppointmentById } from '@/api/appointments';
import { getDoctors } from '@/api/admin';
import {
    useAppointments,
    useUpdateAppointmentStatus,
    useUpdateAppointment,
    useNextVisitRequests,
    useScheduleNextVisitRequest,
    useCancelNextVisitRequest
} from '@/hooks/useAppointments';
import NextVisitQueue from '@/features/appointments/components/NextVisitQueue';
import LateLabWorkBadge from '@/features/lab/LateLabWorkBadge';
import { useUpcomingLabAlerts } from '@/hooks/useUpcomingLabAlerts';
import { createPermissionState } from '@/auth/usePermissions';
import { usePatients, useCreatePatient } from '@/hooks/usePatients';
import { getTodayDateTimeStr } from '@/utils/toothUtils';
import {
    getDateInTimeZone,
    msUntilNextClinicMidnight,
    selectAppointmentsForBusinessDate,
} from '@/utils/dateTime';
import {
    Button,
    Input,
    Modal,
    SkeletonBox,
    EmptyState,
    toast,
    ConfirmDialog,
    PageHeader,
    PatientSelect,
    StatCard,
    DateTimePicker
} from '@/shared/ui';
import WeeklyCalendar from '@/shared/ui/WeeklyCalendar';
import FollowUpDashboard from '@/features/appointments/FollowUpDashboard';
import { useAuth } from '@/auth/useAuth';
import { useTenantStore } from '@/store/tenant.store';
import AssistantLauncherButton from '@/features/ai/AssistantLauncherButton';
import { formatApiError } from '@/utils/formatApiError';

const STATUS_OPTIONS = [
    'Scheduled',
    'Confirmed',
    'Waiting',
    'In-Chair',
    'Completed',
    'Postponed',
    'No Show',
    'Cancelled'
];

const getBoardColumnId = (status) => {
    if (status === 'Waiting' || status === 'Arrived') return 'Waiting';
    if (status === 'In-Chair' || status === 'In Progress') return 'In-Chair';
    if (status === 'Completed') return 'Completed';
    if (status === 'Cancelled' || status === 'No Show') return 'Cancelled';
    return 'Scheduled';
};

const getStatusLabel = (t, status) => {
    switch (status) {
        case 'Scheduled':
            return t('appointments.status.scheduled');
        case 'Confirmed':
            return t('appointments.status.confirmed', 'Confirmed');
        case 'Waiting':
            return t('appointments.status.waiting');
        case 'Arrived':
            return t('appointments.status.arrived', 'Arrived');
        case 'In-Chair':
            return t('appointments.status.in_chair');
        case 'In Progress':
            return t('appointments.status.in_progress', 'In Progress');
        case 'Completed':
            return t('appointments.status.completed');
        case 'Postponed':
            return t('appointments.status.postponed');
        case 'No Show':
            return t('appointments.status.no_show');
        case 'Cancelled':
            return t('appointments.status.cancelled');
        default:
            return status || t('appointments.status.cancelled');
    }
};

const VALID_APPOINTMENT_VIEWS = ['calendar', 'list', 'board', 'follow-ups'];

const normalizeViewParam = (param) => {
    if (param === 'follow-ups' || param === 'followup') return 'follow-ups';
    if (VALID_APPOINTMENT_VIEWS.includes(param)) return param;
    return null;
};

const pad2 = (value) => String(value).padStart(2, '0');

/**
 * Formats a date as clinic-local wall clock (YYYY-MM-DDTHH:mm:ss) without a
 * timezone suffix. Appointment date_time values are clinic wall clock, not UTC.
 */
function formatLocalWallClockIso(value) {
    if (!value) return '';
    if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
        return `${value}T00:00:00`;
    }
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}T${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

const getInitialViewMode = () => {
    if (typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches) return 'list';
    return 'calendar';
};

export default function Appointments() {
    const { user } = useAuth();
    const tenantTimezone = useTenantStore((state) => state.tenant?.timezone);
    const [searchParams, setSearchParams] = useSearchParams();
    const { t, i18n } = useTranslation();
    const preselectPatientId = searchParams.get('patient_id');
    // Command palette links use ?action=new, ?appointment=<apptId>, or legacy ?id=<patientId>
    const openNewAction = searchParams.get('action') === 'new';
    const commandPalettePatientId = preselectPatientId || searchParams.get('id');
    const appointmentParam = searchParams.get('appointment');
    const urlViewParam = searchParams.get('view');
    const [viewMode, setViewMode] = useState(() => (
        normalizeViewParam(urlViewParam) || getInitialViewMode()
    ));
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [confirmDelete, setConfirmDelete] = useState({ open: false, id: null });
    const [activeRequestId, setActiveRequestId] = useState(null);
    const [newAppt, setNewAppt] = useState({
        patient_id: '',
        date_time: getTodayDateTimeStr(),
        notes: '',
        doctor_id: user?.role === 'doctor' ? user.id : '',
        duration_minutes: 30
    });
    const [isQuickAddOpen, setIsQuickAddOpen] = useState(false);
    const [pendingStatusIds, setPendingStatusIds] = useState(() => new Set());
    const [quickPatient, setQuickPatient] = useState({ name: '', phone: '' });

    useEffect(() => {
        const normalized = normalizeViewParam(urlViewParam);
        if (normalized) {
            setViewMode(normalized);
        }
    }, [urlViewParam]);

    const handleViewModeChange = useCallback((nextMode) => {
        setViewMode(nextMode);
        setSearchParams((prev) => {
            const next = new URLSearchParams(prev);
            next.set('view', nextMode);
            return next;
        }, { replace: true });
    }, [setSearchParams]);

    useEffect(() => {
        if (!preselectPatientId && !commandPalettePatientId && !openNewAction) return;
        const patientIdToSelect = preselectPatientId || commandPalettePatientId;
        if (patientIdToSelect) {
            setNewAppt(prev => ({ ...prev, patient_id: patientIdToSelect }));
        }
        setIsModalOpen(true);
        setSearchParams((prev) => {
            const next = new URLSearchParams(prev);
            next.delete('patient_id');
            next.delete('id');
            next.delete('action');
            return next;
        }, { replace: true });
    }, [preselectPatientId, commandPalettePatientId, openNewAction, setSearchParams]);

    useEffect(() => {
        if (user?.id && !newAppt.doctor_id && user.role === 'doctor') {
            setNewAppt(prev => ({ ...prev, doctor_id: user.id }));
        }
    }, [user, newAppt.doctor_id]);

    const queryClient = useQueryClient();
    const {
        data: appointmentsData,
        isLoading: apptsLoading,
        isError: apptsError,
        error: apptsQueryError,
        refetch: refetchAppointments
    } = useAppointments();
    const appointments = useMemo(() => {
        if (Array.isArray(appointmentsData)) return appointmentsData;
        if (Array.isArray(apptsQueryError?.partialItems)) return apptsQueryError.partialItems;
        return [];
    }, [appointmentsData, apptsQueryError]);
    const [clinicToday, setClinicToday] = useState(() => getDateInTimeZone(tenantTimezone));
    const [deepLinkError, setDeepLinkError] = useState('');

    useEffect(() => {
        setClinicToday(getDateInTimeZone(tenantTimezone));
        let timerId;
        const scheduleNextMidnight = () => {
            const delay = msUntilNextClinicMidnight(tenantTimezone);
            timerId = window.setTimeout(() => {
                setClinicToday(getDateInTimeZone(tenantTimezone));
                queryClient.invalidateQueries({ queryKey: queryKeys.appointments });
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
                scheduleNextMidnight();
            }, delay);
        };
        scheduleNextMidnight();
        return () => {
            if (timerId) window.clearTimeout(timerId);
        };
    }, [tenantTimezone, queryClient]);
    const { data: patients = [], isLoading: patientsLoading, refetch: refetchPatients } = usePatients();
    const { data: nextVisitRequests = [], isLoading: nvrLoading } = useNextVisitRequests({ status: 'all' });
    const canViewLabs = useMemo(() => createPermissionState(user).canViewModule('labs'), [user]);
    const { alertsByAppointmentId } = useUpcomingLabAlerts({ enabled: canViewLabs });
    const updateMutation = useUpdateAppointment();
    const updateStatusMutation = useUpdateAppointmentStatus();
    const createPatientMutation = useCreatePatient();
    const scheduleRequestMutation = useScheduleNextVisitRequest();
    const cancelRequestMutation = useCancelNextVisitRequest();
    const loading = apptsLoading || patientsLoading;

    const [doctors, setDoctors] = useState([]);

    useEffect(() => {
        let active = true;
        getDoctors()
            .then((res) => {
                if (active) {
                    setDoctors(res?.data?.doctors || res?.data || []);
                }
            })
            .catch(() => {});
        return () => {
            active = false;
        };
    }, []);

    const [editModal, setEditModal] = useState({
        open: false,
        appt: null,
        date_time: '',
        duration_minutes: 30,
        doctor_id: '',
        notes: ''
    });

    const [postponeModal, setPostponeModal] = useState({
        open: false,
        appt: null,
        date_time: ''
    });

    const handleOpenEdit = useCallback((appt) => {
        setEditModal({
            open: true,
            appt,
            date_time: appt.date_time ? appt.date_time.substring(0, 16) : '',
            duration_minutes: appt.duration_minutes || 30,
            doctor_id: appt.doctor_id ? appt.doctor_id.toString() : '',
            notes: appt.notes || ''
        });
    }, []);

    useEffect(() => {
        if (!appointmentParam || apptsLoading) return;
        const matched = appointments.find((a) => String(a.id) === String(appointmentParam));
        const clearParam = () => {
            setSearchParams((prev) => {
                const next = new URLSearchParams(prev);
                next.delete('appointment');
                return next;
            }, { replace: true });
        };

        if (matched) {
            setDeepLinkError('');
            handleOpenEdit(matched);
            clearParam();
            return;
        }

        let cancelled = false;
        getAppointmentById(appointmentParam)
            .then((res) => {
                if (cancelled) return;
                const detail = res?.data;
                if (detail) {
                    setDeepLinkError('');
                    handleOpenEdit(detail);
                } else {
                    setDeepLinkError(t('appointments.messages.deep_link_not_found', 'Appointment could not be found.'));
                }
            })
            .catch(() => {
                if (!cancelled) {
                    setDeepLinkError(t('appointments.messages.deep_link_error', 'Failed to load requested appointment.'));
                }
            })
            .finally(() => {
                if (!cancelled) clearParam();
            });
        return () => {
            cancelled = true;
        };
    }, [appointmentParam, apptsLoading, appointments, handleOpenEdit, setSearchParams, t]);

    const handleUpdateAppointment = async () => {
        if (!editModal.appt) return;
        const toastId = toast.loading(t('appointments.messages.updating'));
        try {
            const formattedDate = editModal.date_time ? formatLocalWallClockIso(editModal.date_time) : undefined;
            const payload = {
                date_time: formattedDate,
                duration_minutes: editModal.duration_minutes ? parseInt(editModal.duration_minutes, 10) : 30,
                doctor_id: editModal.doctor_id ? parseInt(editModal.doctor_id, 10) : null,
                notes: editModal.notes || ''
            };
            await updateMutation.mutateAsync({ id: editModal.appt.id, data: payload });
            toast.success(t('appointments.messages.update_success'), { id: toastId });
            setEditModal({ open: false, appt: null, date_time: '', duration_minutes: 30, doctor_id: '', notes: '' });
            refetchAppointments();
        } catch (err) {
            toast.error(formatApiError(err, t('appointments.messages.update_error')), { id: toastId });
        }
    };

    const handleOpenPostpone = useCallback((appt) => {
        setPostponeModal({
            open: true,
            appt,
            date_time: ''
        });
    }, []);

    const handleConfirmPostpone = async () => {
        if (!postponeModal.appt) return;
        const toastId = toast.loading(t('appointments.messages.updating'));
        try {
            const payload = {
                status: 'Postponed',
                ...(postponeModal.date_time ? { date_time: formatLocalWallClockIso(postponeModal.date_time) } : {})
            };
            await updateMutation.mutateAsync({ id: postponeModal.appt.id, data: payload });
            toast.success(t('appointments.messages.update_success'), { id: toastId });
            setPostponeModal({ open: false, appt: null, date_time: '' });
            refetchAppointments();
        } catch (err) {
            toast.error(formatApiError(err, t('appointments.messages.update_error')), { id: toastId });
        }
    };

    const handleScheduleRequest = useCallback((request) => {
        setActiveRequestId(request.id);
        const preferredDate = request.preferred_time_window_start
            ? formatLocalWallClockIso(request.preferred_time_window_start)
            : getTodayDateTimeStr();

        setNewAppt({
            patient_id: request.patient_id.toString(),
            date_time: preferredDate,
            notes: request.reason || '',
            doctor_id: user?.role === 'doctor' ? user.id : '',
            duration_minutes: request.suggested_duration_minutes || 30
        });
        setIsModalOpen(true);
    }, [user]);

    const handleDismissRequest = useCallback(async (request) => {
        const toastId = toast.loading(t('common.processing', 'Processing...'));
        try {
            await cancelRequestMutation.mutateAsync({
                requestId: request.id,
                data: { reason: 'Dismissed from reception triage' }
            });
            toast.success(t('appointments.request_dismissed', 'Next-visit request dismissed'), { id: toastId });
        } catch {
            toast.error(t('common.error_occurred', 'Failed to dismiss request'), { id: toastId });
        }
    }, [cancelRequestMutation, t]);

    const handleCreate = useCallback(async () => {
        if (!newAppt.patient_id || !newAppt.date_time) {
            toast.error(t('appointments.messages.fill_all'));
            return;
        }
        const toastId = toast.loading(t('appointments.messages.booking'));
        try {
            if (activeRequestId) {
                await scheduleRequestMutation.mutateAsync({
                    requestId: activeRequestId,
                    data: {
                        date_time: newAppt.date_time,
                        doctor_id: newAppt.doctor_id ? parseInt(newAppt.doctor_id, 10) : null,
                        duration_minutes: newAppt.duration_minutes || 30,
                        price_list_id: newAppt.price_list_id ? parseInt(newAppt.price_list_id, 10) : null,
                        notes: newAppt.notes,
                    }
                });
            } else {
                const payload = {
                    ...newAppt,
                    patient_id: parseInt(newAppt.patient_id, 10),
                    doctor_id: newAppt.doctor_id ? parseInt(newAppt.doctor_id, 10) : null,
                    price_list_id: newAppt.price_list_id ? parseInt(newAppt.price_list_id, 10) : null
                };
                await createAppointment(payload);
            }
            // Direct API call bypasses the mutation hooks: invalidate dashboard/list caches explicitly.
            queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
            setIsModalOpen(false);
            setActiveRequestId(null);
            setNewAppt({
                patient_id: '',
                date_time: getTodayDateTimeStr(),
                notes: '',
                doctor_id: user?.role === 'doctor' ? user.id : '',
                duration_minutes: 30
            });
            refetchAppointments();
            toast.success(t('appointments.messages.booking_success'), { id: toastId });
        } catch (err) {
            toast.error(formatApiError(err, t('appointments.messages.booking_error')), { id: toastId });
        }
    }, [activeRequestId, newAppt, refetchAppointments, scheduleRequestMutation, queryClient, t, user]);

    const handleEventDrop = async (id, newDateTime) => {
        const toastId = toast.loading(t('appointments.messages.updating'));
        try {
            const formattedDate = formatLocalWallClockIso(newDateTime);
            await updateMutation.mutateAsync({ id, data: { date_time: formattedDate } });
            toast.success(t('appointments.messages.update_success'), { id: toastId });
            refetchAppointments();
        } catch (err) {
            toast.error(formatApiError(err, t('appointments.messages.update_error')), { id: toastId });
            refetchAppointments();
        }
    };

    const handleSelectSlot = (dateTime) => {
        setNewAppt(prev => ({ ...prev, date_time: dateTime.substring(0, 16) }));
        setIsModalOpen(true);
    };

    const handleQuickAdd = (query) => {
        setQuickPatient({ name: query, phone: '' });
        setIsQuickAddOpen(true);
    };

    const handleQuickCreatePatient = async () => {
        if (!quickPatient.name) {
            toast.error(t('patients.messages.name_required', 'Patient name is required'));
            return;
        }
        const toastId = toast.loading(t('patients.messages.creating', 'Creating patient...'));
        try {
            const res = await createPatientMutation.mutateAsync(quickPatient);
            const newPatientId = res.data.id;
            setNewAppt(prev => ({ ...prev, patient_id: newPatientId.toString() }));
            setIsQuickAddOpen(false);
            refetchPatients();
            toast.success(t('patients.messages.create_success', 'Patient created successfully'), { id: toastId });
        } catch (error) {
            const errorMsg = error.response?.data?.detail || t('patients.messages.create_error', 'Failed to create patient');
            toast.error(errorMsg, { id: toastId });
        }
    };

    const handleStatus = useCallback(async (id, status) => {
        const toastId = toast.loading(t('appointments.messages.updating'));
        setPendingStatusIds(prev => new Set(prev).add(id));
        try {
            await updateStatusMutation.mutateAsync({ id, status });
            toast.success(t('appointments.messages.update_success'), { id: toastId });
        } catch (err) {
            toast.error(formatApiError(err, t('appointments.messages.update_error')), { id: toastId });
        } finally {
            setPendingStatusIds(prev => {
                const next = new Set(prev);
                next.delete(id);
                return next;
            });
        }
    }, [t, updateStatusMutation]);

    const handleDeleteConfirm = useCallback(async (id) => {
        const toastId = toast.loading(t('appointments.messages.deleting'));
        try {
            await deleteAppointment(id);
            refetchAppointments();
            toast.success(t('appointments.messages.delete_success'), { id: toastId });
            setConfirmDelete({ open: false, id: null });
        } catch {
            toast.error(t('appointments.messages.delete_error'), { id: toastId });
        }
    }, [refetchAppointments, t]);

    const columns = useMemo(() => [
        { id: 'Scheduled', title: t('appointments.status.scheduled'), dot: 'bg-sky-500' },
        { id: 'Waiting', title: t('appointments.status.waiting'), dot: 'bg-amber-500' },
        { id: 'In-Chair', title: t('appointments.status.in_chair'), dot: 'bg-teal-500' },
        { id: 'Completed', title: t('appointments.status.completed'), dot: 'bg-emerald-500' },
        { id: 'Cancelled', title: t('appointments.status.cancelled_noshow'), dot: 'bg-slate-400' },
    ], [t]);

    const [activeId, setActiveId] = useState(null);    const sensors = useSensors(
        useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
        useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })
    );

    const handleDragStart = (event) => setActiveId(event.active.id);

    const handleDragEnd = useCallback(async (event) => {
        const { active, over } = event;
        setActiveId(null);
        if (!over) return;

        const appointmentId = active.id;
        let targetColumnId = over.id;
        const overAppt = appointments.find(a => a.id === targetColumnId);
        if (overAppt) {
            targetColumnId = getBoardColumnId(overAppt.status);
        } else if (!columns.some(c => c.id === targetColumnId)) {
            targetColumnId = getBoardColumnId(targetColumnId);
        }

        const activeAppt = appointments.find(a => a.id === appointmentId);
        if (activeAppt && getBoardColumnId(activeAppt.status) !== targetColumnId && columns.find(c => c.id === targetColumnId)) {
            try {
                await updateStatusMutation.mutateAsync({ id: appointmentId, status: targetColumnId });
                toast.success(t('appointments.messages.update_success'));
            } catch {
                // Hook/API handling remains authoritative for mutation errors.
            }
        }
    }, [appointments, columns, t, updateStatusMutation]);

    const getColumnAppointments = (status) =>
        appointments.filter(a => getBoardColumnId(a.status) === status);

    const formatAppointmentDateTime = (value) => new Date(value).toLocaleString(
        i18n.language?.startsWith('ar') ? 'ar-EG' : 'en-US',
        { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }
    );

    const stats = useMemo(() => {
        const todayAppts = selectAppointmentsForBusinessDate(appointments, clinicToday);
        const waitingCount = todayAppts.filter((a) => a.status === 'Waiting' || a.status === 'Arrived').length;
        const inChairCount = todayAppts.filter((a) => a.status === 'In-Chair' || a.status === 'In Progress').length;
        return [
            { label: t('appointments.stats.today_total'), value: todayAppts.length, icon: Calendar, color: 'blue' },
            { label: t('appointments.stats.waiting'), value: waitingCount, icon: Clock, color: waitingCount > 0 ? 'amber' : 'slate' },
            { label: t('appointments.stats.in_chair'), value: inChairCount, icon: User, color: inChairCount > 0 ? 'teal' : 'slate' },
            { label: t('appointments.stats.completed_today'), value: todayAppts.filter(a => a.status === 'Completed').length, icon: CheckCircle, color: 'emerald' },
        ];
    }, [appointments, t, clinicToday]);

    return (
        <div className="min-w-0 space-y-5 pb-8 sm:space-y-6 sm:pb-12">
            <PageHeader
                title={t('appointments.title')}
                breadcrumbs={[
                    { label: t('nav.home', 'Home'), icon: Home, path: '/' },
                    { label: t('appointments.title') }
                ]}
                actions={
                    <>
                        <div className="flex min-h-11 w-full rounded-control border border-border bg-surface p-1 sm:w-auto" role="group" aria-label={t('appointments.view.label', 'Appointment view')}>
                            <ViewButton active={viewMode === 'calendar'} onClick={() => handleViewModeChange('calendar')} title={t('appointments.view.calendar')} icon={Calendar} />
                            <ViewButton active={viewMode === 'list'} onClick={() => handleViewModeChange('list')} title={t('appointments.view.list')} icon={ListIcon} />
                            <ViewButton active={viewMode === 'board'} onClick={() => handleViewModeChange('board')} title={t('appointments.view.board')} icon={LayoutGrid} />
                            <ViewButton active={viewMode === 'follow-ups'} onClick={() => handleViewModeChange('follow-ups')} title={t('appointments.view.follow_ups', 'Follow-Ups')} icon={CalendarClock} />
                        </div>
                        <Button onClick={() => setIsModalOpen(true)} className="min-h-11 justify-center">
                            <Plus size={18} className="me-1.5" aria-hidden="true" />
                            {t('appointments.new_booking')}
                        </Button>
                    </>
                }
            />

            {viewMode !== 'follow-ups' && (
                <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
                    {stats.map((stat) => (
                        <StatCard
                            key={stat.label}
                            title={stat.label}
                            value={stat.value}
                            icon={stat.icon}
                            color={stat.color}
                        />
                    ))}
                </div>
            )}

            {viewMode !== 'follow-ups' && (
                <NextVisitQueue
                    requests={nextVisitRequests}
                    isLoading={nvrLoading}
                    doctors={doctors}
                    onSchedule={handleScheduleRequest}
                    onDismiss={handleDismissRequest}
                    defaultCollapsed={true}
                />
            )}

            {viewMode !== 'follow-ups' && (apptsError || deepLinkError) && (
                <div
                    role="alert"
                    data-testid="appointments-incomplete-banner"
                    className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm font-medium text-amber-800 dark:text-amber-300"
                >
                    <span>
                        {deepLinkError || t('appointments.messages.incomplete_range', 'Could not load the full appointment range. Some appointments may be missing.')}
                    </span>
                    {apptsError && (
                        <Button type="button" size="sm" variant="secondary" onClick={() => refetchAppointments()}>
                            {t('common.retry', 'Retry')}
                        </Button>
                    )}
                </div>
            )}

            {viewMode === 'follow-ups' ? (
                <FollowUpDashboard onSchedule={handleScheduleRequest} />
            ) : loading ? (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-3 md:gap-5">
                    <SkeletonBox className="h-72 w-full rounded-card md:h-96" />
                    <SkeletonBox className="h-72 w-full rounded-card md:h-96" />
                    <SkeletonBox className="h-72 w-full rounded-card md:h-96" />
                </div>
            ) : appointments.length === 0 ? (
                <EmptyState
                    title={t('appointments.no_appointments')}
                    description={t('appointments.no_appointments_desc')}
                    icon={Calendar}
                    action={<Button onClick={() => setIsModalOpen(true)}>{t('appointments.add_appointment')}</Button>}
                />
            ) : viewMode === 'calendar' ? (
                <div className="min-w-0 overflow-hidden rounded-card border border-border bg-surface p-3 sm:p-4">
                    <WeeklyCalendar
                        appointments={appointments}
                        alertsByAppointmentId={alertsByAppointmentId}
                        clinicToday={clinicToday}
                        clinicTimeZone={tenantTimezone}
                        onEventClick={handleOpenEdit}
                        onEventDrop={handleEventDrop}
                        onSelectSlot={handleSelectSlot}
                    />
                </div>
            ) : viewMode === 'list' ? (
                <AppointmentList
                    appointments={appointments}
                    patients={patients}
                    t={t}
                    formatAppointmentDateTime={formatAppointmentDateTime}
                    pendingStatusIds={pendingStatusIds}
                    alertsByAppointmentId={alertsByAppointmentId}
                    onStatusChange={handleStatus}
                    onDelete={(id) => setConfirmDelete({ open: true, id })}
                    onEdit={handleOpenEdit}
                    onPostpone={handleOpenPostpone}
                />
            ) : (
                <DndContext
                    sensors={sensors}
                    collisionDetection={closestCorners}
                    onDragStart={handleDragStart}
                    onDragEnd={handleDragEnd}
                >
                    <div className="min-w-0">
                        <p className="mb-2 text-xs font-medium text-text-secondary md:hidden">
                            {t('appointments.board.swipe_hint', 'Swipe horizontally to view stages. You can also change status from each card without dragging.')}
                        </p>
                        <div className="flex min-h-[32rem] snap-x snap-mandatory items-start gap-3 overflow-x-auto overscroll-x-contain pb-5 sm:gap-4 lg:gap-5">
                            {columns.map(col => (
                                <SortableContext
                                    key={col.id}
                                    items={getColumnAppointments(col.id).map(a => a.id)}
                                    strategy={verticalListSortingStrategy}
                                >
                                    <KanbanColumn
                                        col={col}
                                        appointments={getColumnAppointments(col.id)}
                                        patients={patients}
                                        t={t}
                                        formatAppointmentDateTime={formatAppointmentDateTime}
                                        pendingStatusIds={pendingStatusIds}
                                        alertsByAppointmentId={alertsByAppointmentId}
                                        onStatusChange={handleStatus}
                                        onDelete={(id) => setConfirmDelete({ open: true, id })}
                                        onEdit={handleOpenEdit}
                                        onPostpone={handleOpenPostpone}
                                    />
                                </SortableContext>
                            ))}
                        </div>
                    </div>

                    <DragOverlay>
                        {activeId ? (
                            <AppointmentCard
                                appt={appointments.find(a => a.id === activeId)}
                                patient={patients.find(p => p.id === appointments.find(a => a.id === activeId)?.patient_id)}
                                t={t}
                                formatAppointmentDateTime={formatAppointmentDateTime}
                                pendingStatusIds={pendingStatusIds}
                                onStatusChange={handleStatus}
                                onDelete={(id) => setConfirmDelete({ open: true, id })}
                                onEdit={handleOpenEdit}
                                onPostpone={handleOpenPostpone}
                                isOverlay
                            />
                        ) : null}
                    </DragOverlay>
                </DndContext>
            )}

            <Modal
                isOpen={isModalOpen}
                onClose={() => {
                    setIsModalOpen(false);
                    setIsQuickAddOpen(false);
                    setActiveRequestId(null);
                }}
                title={activeRequestId ? t('appointments.form.schedule_followup_title', i18n.language?.startsWith('ar') ? 'تأكيد حجز موعد المتابعة' : 'Schedule Next-Visit Follow-up') : t('appointments.form.title')}
                size="md"
            >
                <div className="min-w-0 space-y-4">
                    {!isQuickAddOpen ? (
                        <>
                            <PatientSelect
                                patients={patients}
                                value={newAppt.patient_id}
                                onChange={event => setNewAppt({ ...newAppt, patient_id: event.target.value })}
                                onQuickAdd={handleQuickAdd}
                                label={t('appointments.form.select_patient')}
                                placeholder={t('appointments.form.select_patient_placeholder')}
                            />
                            <DateTimePicker
                                label={t('appointments.form.datetime')}
                                value={newAppt.date_time}
                                onChange={event => setNewAppt({ ...newAppt, date_time: event.target.value })}
                            />
                            <div>
                                <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.duration')}</label>
                                <Input
                                    type="number"
                                    min="5"
                                    step="5"
                                    value={newAppt.duration_minutes}
                                    onChange={event => setNewAppt({ ...newAppt, duration_minutes: event.target.value })}
                                />
                            </div>
                            {doctors && doctors.length >= 1 && (
                                <div>
                                    <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.doctor')}</label>
                                    <select
                                        className="w-full rounded-xl border border-border bg-surface p-3 text-sm font-bold text-text-primary outline-none focus:ring-2 focus:ring-primary/20"
                                        value={newAppt.doctor_id}
                                        onChange={event => setNewAppt({ ...newAppt, doctor_id: event.target.value })}
                                    >
                                        <option value="">{t('appointments.edit_form.select_doctor')}</option>
                                        {doctors.map(doc => (
                                            <option key={doc.id} value={doc.id}>{doc.full_name || doc.name || doc.username}</option>
                                        ))}
                                    </select>
                                </div>
                            )}
                            <div>
                                <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.form.notes')}</label>
                                <textarea
                                    className="w-full resize-none rounded-xl border border-border bg-surface p-3 text-sm font-bold outline-none focus:ring-2 focus:ring-primary/20"
                                    rows={3}
                                    placeholder={t('appointments.form.notes_placeholder')}
                                    value={newAppt.notes}
                                    onChange={event => setNewAppt({ ...newAppt, notes: event.target.value })}
                                />
                            </div>
                            <div className="sticky bottom-0 z-10 -mx-3 flex gap-2 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 sm:-mx-4 sm:px-4">
                                <Button variant="ghost" onClick={() => setIsModalOpen(false)} className="min-h-11 flex-1 justify-center">
                                    {t('appointments.form.cancel_btn')}
                                </Button>
                                <Button onClick={handleCreate} className="min-h-11 flex-[2] justify-center">
                                    {t('appointments.form.confirm_btn')}
                                </Button>
                            </div>
                        </>
                    ) : (
                        <div className="min-w-0 space-y-4">
                            <div className="rounded-card border border-primary-200 bg-primary-50 p-3 sm:p-4 dark:border-primary-800/60 dark:bg-primary-950/40">
                                <h4 className="mb-1 text-sm font-semibold text-primary-800 dark:text-primary-300">{t('patients.quick_add_title', 'Quick Add New Patient')}</h4>
                                <p className="text-xs text-text-secondary">{t('patients.quick_add_desc', 'Enter the basic details to register this patient immediately.')}</p>
                            </div>
                            <Input
                                label={t('patients.form.name', 'Patient Name')}
                                value={quickPatient.name}
                                onChange={event => setQuickPatient({ ...quickPatient, name: event.target.value })}
                                autoFocus
                            />
                            <Input
                                label={t('patients.form.phone', 'Phone Number')}
                                value={quickPatient.phone}
                                onChange={event => setQuickPatient({ ...quickPatient, phone: event.target.value })}
                                inputMode="tel"
                            />
                            <div className="sticky bottom-0 z-10 -mx-3 flex gap-2 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 sm:-mx-4 sm:px-4">
                                <Button variant="ghost" onClick={() => setIsQuickAddOpen(false)} className="min-h-11 flex-1 justify-center">
                                    {t('common.back', 'Back')}
                                </Button>
                                <Button onClick={handleQuickCreatePatient} isLoading={createPatientMutation.isPending} className="min-h-11 flex-[2] justify-center">
                                    {t('patients.form.create_btn', 'Create & Select')}
                                </Button>
                            </div>
                        </div>
                    )}
                </div>
            </Modal>

            <ConfirmDialog
                isOpen={confirmDelete.open}
                onClose={() => setConfirmDelete({ open: false, id: null })}
                onConfirm={() => handleDeleteConfirm(confirmDelete.id)}
                title={t('appointments.confirm_delete_title', 'حذف الموعد')}
                message={t('appointments.confirm_delete_desc', 'هل أنت متأكد من حذف هذا الموعد؟ هذه العملية لا يمكن التراجع عنها.')}
            />

            <Modal
                isOpen={editModal.open}
                onClose={() => setEditModal({ open: false, appt: null, date_time: '', duration_minutes: 30, doctor_id: '', notes: '' })}
                title={t('appointments.edit_form.title')}
                size="md"
            >
                <div className="min-w-0 space-y-4">
                    <div>
                        <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.patient')}</label>
                        <div className="rounded-xl border border-border bg-surface-subtle p-3 text-sm font-bold text-text-primary">
                            {patients.find(p => p.id === editModal.appt?.patient_id)?.name || editModal.appt?.patient_name || t('common.unknown', 'Unknown')}
                        </div>
                        <LateLabWorkBadge
                            alerts={alertsByAppointmentId.get(editModal.appt?.id)}
                            className="mt-2"
                        />
                        {Number(editModal.appt?.patient_id) > 0 && Number(editModal.appt?.id) > 0 && (
                            <AssistantLauncherButton
                                className="mt-2 w-full"
                                testId="appointment-assistant-launcher"
                                label={t('ai_chat.assist_here', 'Assistant')}
                                context={{
                                    kind: 'patient',
                                    patientId: Number(editModal.appt.patient_id),
                                    source: 'appointment',
                                    sourceRefs: [
                                        { kind: 'appointment', id: Number(editModal.appt.id) },
                                        { kind: 'patient', id: Number(editModal.appt.patient_id) },
                                    ],
                                }}
                            />
                        )}
                    </div>
                    <DateTimePicker
                        label={t('appointments.edit_form.datetime')}
                        value={editModal.date_time}
                        onChange={event => setEditModal(prev => ({ ...prev, date_time: event.target.value }))}
                    />
                    <div>
                        <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.duration')}</label>
                        <Input
                            type="number"
                            min="5"
                            step="5"
                            value={editModal.duration_minutes}
                            onChange={event => setEditModal(prev => ({ ...prev, duration_minutes: event.target.value }))}
                        />
                    </div>
                    {doctors && doctors.length > 0 && (
                        <div>
                            <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.doctor')}</label>
                            <select
                                className="w-full rounded-xl border border-border bg-surface p-3 text-sm font-bold text-text-primary outline-none focus:ring-2 focus:ring-primary/20"
                                value={editModal.doctor_id}
                                onChange={event => setEditModal(prev => ({ ...prev, doctor_id: event.target.value }))}
                            >
                                <option value="">{t('appointments.edit_form.select_doctor')}</option>
                                {doctors.map(doc => (
                                    <option key={doc.id} value={doc.id}>{doc.full_name || doc.name || doc.username}</option>
                                ))}
                            </select>
                        </div>
                    )}
                    <div>
                        <label className="mb-2 block text-sm font-bold text-text-primary">{t('appointments.edit_form.notes')}</label>
                        <textarea
                            className="w-full resize-none rounded-xl border border-border bg-surface p-3 text-sm font-bold outline-none focus:ring-2 focus:ring-primary/20"
                            rows={3}
                            placeholder={t('appointments.edit_form.notes_placeholder')}
                            value={editModal.notes}
                            onChange={event => setEditModal(prev => ({ ...prev, notes: event.target.value }))}
                        />
                    </div>
                    <div className="sticky bottom-0 z-10 -mx-3 flex gap-2 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 sm:-mx-4 sm:px-4">
                        <Button
                            variant="ghost"
                            onClick={() => setEditModal({ open: false, appt: null, date_time: '', duration_minutes: 30, doctor_id: '', notes: '' })}
                            className="min-h-11 flex-1 justify-center"
                        >
                            {t('appointments.edit_form.cancel_btn')}
                        </Button>
                        <Button
                            onClick={handleUpdateAppointment}
                            isLoading={updateMutation.isPending}
                            className="min-h-11 flex-[2] justify-center"
                        >
                            {t('appointments.edit_form.save_btn')}
                        </Button>
                    </div>
                </div>
            </Modal>

            <Modal
                isOpen={postponeModal.open}
                onClose={() => setPostponeModal({ open: false, appt: null, date_time: '' })}
                title={t('appointments.postpone.title')}
                size="md"
            >
                <div className="min-w-0 space-y-4">
                    <p className="text-sm text-text-secondary leading-relaxed">
                        {t('appointments.postpone.desc')}
                    </p>
                    <DateTimePicker
                        label={t('appointments.postpone.new_datetime')}
                        value={postponeModal.date_time}
                        onChange={event => setPostponeModal(prev => ({ ...prev, date_time: event.target.value }))}
                    />
                    <div className="sticky bottom-0 z-10 -mx-3 flex gap-2 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 sm:-mx-4 sm:px-4">
                        <Button
                            variant="ghost"
                            onClick={() => setPostponeModal({ open: false, appt: null, date_time: '' })}
                            className="min-h-11 flex-1 justify-center"
                        >
                            {t('appointments.postpone.cancel_btn')}
                        </Button>
                        <Button
                            onClick={handleConfirmPostpone}
                            isLoading={updateMutation.isPending}
                            className="min-h-11 flex-[2] justify-center"
                        >
                            {t('appointments.postpone.confirm_btn')}
                        </Button>
                    </div>
                </div>
            </Modal>
        </div>
    );
}

function ViewButton({ active, onClick, title, icon: Icon }) {
    return (
        <button
            type="button"
            onClick={onClick}
            title={title}
            aria-label={title}
            aria-pressed={active}
            className={`inline-flex min-h-9 min-w-11 flex-1 items-center justify-center rounded-lg px-3 transition-colors sm:flex-none ${active ? 'bg-primary-700 text-white' : 'text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
        >
            <Icon size={18} aria-hidden="true" />
        </button>
    );
}

const STATUS_DOT_CLASS = {
    Scheduled: 'bg-sky-500',
    Confirmed: 'bg-sky-600',
    Waiting: 'bg-amber-500',
    Arrived: 'bg-amber-600',
    'In-Chair': 'bg-teal-500',
    'In Progress': 'bg-teal-600',
    Completed: 'bg-emerald-500',
    Postponed: 'bg-orange-500',
    'No Show': 'bg-rose-500',
    Cancelled: 'bg-slate-400',
};

function StatusSelect({ appt, t, onStatusChange, disabled = false, className = '' }) {
    const dotClass = STATUS_DOT_CLASS[appt.status] || 'bg-slate-400';
    const options = STATUS_OPTIONS.includes(appt.status) || !appt.status
        ? STATUS_OPTIONS
        : [appt.status, ...STATUS_OPTIONS];
    return (
        <div className={`relative flex items-center ${className}`}>
            <span
                className={`pointer-events-none absolute start-3 h-2 w-2 rounded-full ${dotClass}`}
                aria-hidden="true"
            />
            <select
                className="min-h-10 w-full rounded-control border border-border bg-surface py-1.5 ps-7 pe-3 text-xs font-semibold text-text-primary outline-none transition-colors hover:border-border-strong focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60"
                value={appt.status}
                disabled={disabled}
                onChange={(event) => onStatusChange(appt.id, event.target.value)}
                onPointerDown={(event) => event.stopPropagation()}
                aria-label={t('appointments.table.change_status')}
            >
                {options.map(status => (
                    <option key={status} value={status}>
                        {getStatusLabel(t, status)}
                    </option>
                ))}
            </select>
        </div>
    );
}

function AppointmentList({
    appointments,
    patients,
    t,
    formatAppointmentDateTime,
    pendingStatusIds,
    alertsByAppointmentId,
    onStatusChange,
    onDelete,
    onEdit,
    onPostpone
}) {
    const [searchTerm, setSearchTerm] = useState('');
    const [statusFilter, setStatusFilter] = useState('all');
    const [dateFilter, setDateFilter] = useState('');

    const filterStatusOptions = useMemo(() => {
        const seen = new Set(STATUS_OPTIONS);
        const extras = [];
        for (const appt of appointments) {
            if (appt?.status && !seen.has(appt.status)) {
                seen.add(appt.status);
                extras.push(appt.status);
            }
        }
        return [...STATUS_OPTIONS, ...extras];
    }, [appointments]);

    const filteredAppointments = useMemo(() => {
        const q = searchTerm.trim().toLowerCase();
        return appointments.filter((appt) => {
            if (statusFilter !== 'all' && appt.status !== statusFilter) return false;
            if (dateFilter && !String(appt.date_time || '').startsWith(dateFilter)) return false;
            if (q) {
                const patient = patients.find(p => p.id === appt.patient_id);
                const haystack = [
                    patient?.name,
                    patient?.phone,
                    appt.patient_name,
                    appt.notes,
                ]
                    .filter(Boolean)
                    .join(' ')
                    .toLowerCase();
                if (!haystack.includes(q)) return false;
            }
            return true;
        });
    }, [appointments, patients, searchTerm, statusFilter, dateFilter]);

    const hasListFilters = Boolean(searchTerm.trim() || statusFilter !== 'all' || dateFilter);

    const clearListFilters = () => {
        setSearchTerm('');
        setStatusFilter('all');
        setDateFilter('');
    };

    return (
        <div className="min-w-0 space-y-4">
            <div className="flex flex-wrap items-center gap-2.5 rounded-card border border-border bg-surface p-3 shadow-low">
                <div className="relative min-w-[200px] flex-1">
                    <Search size={16} className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-text-muted" aria-hidden="true" />
                    <input
                        type="search"
                        value={searchTerm}
                        onChange={(e) => setSearchTerm(e.target.value)}
                        placeholder={t('appointments.list.search_placeholder', 'Search by patient name or notes...')}
                        aria-label={t('appointments.list.search_placeholder', 'Search by patient name or notes...')}
                        className="min-h-10 w-full rounded-control border border-border bg-input py-2 ps-9 pe-3 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                    />
                </div>
                <select
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    aria-label={t('appointments.table.status')}
                    className="min-h-10 rounded-control border border-border bg-input px-3 py-2 text-xs font-semibold text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                >
                    <option value="all">{t('appointments.list.all_statuses', 'All Statuses')}</option>
                    {filterStatusOptions.map((status) => (
                        <option key={status} value={status}>
                            {getStatusLabel(t, status)}
                        </option>
                    ))}
                </select>
                <div className="min-w-[150px] flex-1 sm:max-w-[190px]">
                    <DateTimePicker
                        value={dateFilter}
                        onChange={(e) => setDateFilter(e.target.value)}
                        mode="date"
                        compact
                        placeholder={t('appointments.list.date_filter', 'Filter by date')}
                    />
                </div>
                {hasListFilters && (
                    <Button type="button" variant="ghost" size="sm" onClick={clearListFilters} icon={X}>
                        {t('appointments.list.clear_filters', 'Clear Filters')}
                    </Button>
                )}
            </div>

            {filteredAppointments.length === 0 ? (
                <div className="rounded-card border border-border bg-surface p-8 text-center">
                    <p className="text-sm font-medium text-text-secondary">
                        {t('appointments.list.no_matching', 'No appointments match the current filters.')}
                    </p>
                    {hasListFilters && (
                        <Button type="button" variant="secondary" size="sm" onClick={clearListFilters} className="mt-3">
                            {t('appointments.list.clear_filters', 'Clear Filters')}
                        </Button>
                    )}
                </div>
            ) : (
                <>
                    <div className="hidden overflow-hidden rounded-card border border-border bg-surface shadow-low md:block">
                        <div className="overflow-x-auto">
                            <table className="w-full min-w-[700px] text-start">
                                <thead className="border-b border-border bg-surface-subtle text-xs font-semibold text-text-secondary">
                                    <tr>
                                        <th scope="col" className="px-4 py-3 text-start">{t('appointments.table.patient')}</th>
                                        <th scope="col" className="px-4 py-3 text-start">{t('appointments.table.doctor')}</th>
                                        <th scope="col" className="px-4 py-3 text-start">{t('appointments.table.datetime')}</th>
                                        <th scope="col" className="px-4 py-3 text-start">{t('appointments.table.notes')}</th>
                                        <th scope="col" className="px-4 py-3 text-start">{t('appointments.table.status')}</th>
                                        <th scope="col" className="px-4 py-3 text-center">{t('appointments.table.actions')}</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border">
                                    {filteredAppointments.map(appt => {
                                        const patient = patients.find(p => p.id === appt.patient_id);
                                        const displayName = appt.patient_name || patient?.name || t('common.unknown', 'Unknown');
                                        return (
                                            <tr key={appt.id} className="transition-colors hover:bg-surface-hover">
                                                <td className="px-4 py-3.5">
                                                    <div className="flex min-w-0 items-center gap-3">
                                                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-sm font-semibold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200">
                                                            {displayName?.charAt(0) || '?'}
                                                        </div>
                                                        <span className="max-w-48 truncate font-semibold text-text-primary" dir="auto">{displayName}</span>
                                                    </div>
                                                    <LateLabWorkBadge
                                                        alerts={alertsByAppointmentId?.get(appt.id)}
                                                        compact
                                                        className="mt-2 max-w-xs"
                                                    />
                                                </td>
                                                <td className="px-4 py-3.5 text-sm text-text-secondary">{appt.doctor_name || '-'}</td>
                                                <td className="px-4 py-3.5">
                                                    <div className="flex items-center gap-1.5 text-sm text-text-secondary tabular-nums">
                                                        <Calendar size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                                                        <span dir="ltr">{formatAppointmentDateTime(appt.date_time)}</span>
                                                    </div>
                                                </td>
                                                <td className="max-w-xs truncate px-4 py-3.5 text-sm text-text-secondary">{appt.notes || '-'}</td>
                                                <td className="px-4 py-3.5">
                                                    <StatusSelect appt={appt} t={t} onStatusChange={onStatusChange} disabled={pendingStatusIds?.has(appt.id)} className="min-w-40 max-w-48" />
                                                </td>
                                                <td className="px-4 py-3.5">
                                                    <div className="flex justify-center gap-2">
                                                        <button
                                                            type="button"
                                                            onClick={() => onPostpone(appt)}
                                                            className="inline-flex h-9 w-9 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-900/20"
                                                            title={t('appointments.actions.postpone')}
                                                            aria-label={t('appointments.actions.postpone')}
                                                        >
                                                            <CalendarClock size={16} aria-hidden="true" />
                                                        </button>
                                                        <button
                                                            type="button"
                                                            onClick={() => onEdit(appt)}
                                                            className="inline-flex h-9 w-9 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40 dark:hover:text-primary-300"
                                                            title={t('appointments.actions.edit')}
                                                            aria-label={t('appointments.actions.edit')}
                                                        >
                                                            <Edit2 size={16} aria-hidden="true" />
                                                        </button>
                                                        <button
                                                            type="button"
                                                            onClick={() => onDelete(appt.id)}
                                                            className="inline-flex h-9 w-9 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-red-50 hover:text-red-700 dark:hover:bg-red-950/30"
                                                            title={t('common.delete', 'Delete')}
                                                            aria-label={t('common.delete', 'Delete')}
                                                        >
                                                            <Trash2 size={16} aria-hidden="true" />
                                                        </button>
                                                    </div>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </div>

                    <div className="grid gap-3 md:hidden">
                        {filteredAppointments.map(appt => {
                            const patient = patients.find(p => p.id === appt.patient_id);
                            const displayName = appt.patient_name || patient?.name || t('common.unknown', 'Unknown');
                            return (
                                <article key={appt.id} className="min-w-0 rounded-card border border-border bg-surface p-3.5 shadow-low">
                                    <div className="flex min-w-0 items-start gap-3">
                                        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-sm font-semibold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200">
                                            {displayName?.charAt(0) || '?'}
                                        </div>
                                        <div className="min-w-0 flex-1">
                                            <h3 className="truncate text-sm font-semibold text-text-primary" dir="auto">{displayName}</h3>
                                            <p className="mt-1 flex items-center gap-1.5 text-xs font-medium text-text-secondary tabular-nums">
                                                <Clock size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                                                <span dir="ltr" className="min-w-0 truncate">{formatAppointmentDateTime(appt.date_time)}</span>
                                            </p>
                                            <p className="mt-1 flex items-center gap-1.5 text-xs font-medium text-text-secondary">
                                                <User size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                                                <span className="min-w-0 truncate">{appt.doctor_name || '-'}</span>
                                            </p>
                                        </div>
                                        <div className="flex items-center gap-2">
                                            <button
                                                type="button"
                                                onClick={() => onPostpone(appt)}
                                                className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-900/20"
                                                title={t('appointments.actions.postpone')}
                                                aria-label={t('appointments.actions.postpone')}
                                            >
                                                <CalendarClock size={16} aria-hidden="true" />
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => onEdit(appt)}
                                                className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40 dark:hover:text-primary-300"
                                                title={t('appointments.actions.edit')}
                                                aria-label={t('appointments.actions.edit')}
                                            >
                                                <Edit2 size={16} aria-hidden="true" />
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => onDelete(appt.id)}
                                                className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-red-50 hover:text-red-700 dark:hover:bg-red-950/30"
                                                title={t('common.delete', 'Delete')}
                                                aria-label={t('common.delete', 'Delete')}
                                            >
                                                <Trash2 size={16} aria-hidden="true" />
                                            </button>
                                        </div>
                                    </div>

                                    {appt.notes && (
                                        <p className="mt-2.5 flex min-w-0 items-start gap-1.5 text-xs text-text-secondary">
                                            <StickyNote size={13} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
                                            <span className="min-w-0 break-words line-clamp-2">{appt.notes}</span>
                                        </p>
                                    )}

                                    <LateLabWorkBadge
                                        alerts={alertsByAppointmentId?.get(appt.id)}
                                        compact
                                        className="mt-2.5"
                                    />

                                    <div className="mt-3 border-t border-border pt-3">
                                        <StatusSelect appt={appt} t={t} onStatusChange={onStatusChange} disabled={pendingStatusIds?.has(appt.id)} />
                                    </div>
                                </article>
                            );
                        })}
                    </div>
                </>
            )}
        </div>
    );
}

const KanbanColumn = ({
    col,
    appointments,
    patients,
    t,
    formatAppointmentDateTime,
    pendingStatusIds,
    alertsByAppointmentId,
    onStatusChange,
    onDelete,
    onEdit,
    onPostpone
}) => {
    const { setNodeRef } = useSortable({ id: col.id });

    return (
        <section
            ref={setNodeRef}
            className="w-[min(18rem,calc(100vw-1.5rem))] min-w-[min(18rem,calc(100vw-1.5rem))] snap-start rounded-card border border-border bg-surface-subtle/60 p-3 sm:w-72 sm:min-w-72 sm:p-3.5"
        >
            <div className="mb-3 flex items-center justify-between gap-2 border-b border-border pb-2.5">
                <div className="flex min-w-0 items-center gap-2">
                    <span className={`h-2 w-2 shrink-0 rounded-full ${col.dot}`} aria-hidden="true" />
                    <span className="min-w-0 truncate text-sm font-semibold text-text-primary">{col.title}</span>
                </div>
                <span className="shrink-0 text-xs font-semibold text-text-secondary tabular-nums">{appointments.length}</span>
            </div>

            <div className="flex min-h-[12rem] flex-col gap-2.5">
                {appointments.map(appt => (
                    <AppointmentCard
                        key={appt.id}
                        appt={appt}
                        patient={patients.find(p => p.id === appt.patient_id)}
                        t={t}
                        formatAppointmentDateTime={formatAppointmentDateTime}
                        pendingStatusIds={pendingStatusIds}
                        alertsByAppointmentId={alertsByAppointmentId}
                        onStatusChange={onStatusChange}
                        onDelete={onDelete}
                        onEdit={onEdit}
                        onPostpone={onPostpone}
                    />
                ))}
                {appointments.length === 0 && (
                    <div className="flex min-h-32 flex-1 flex-col items-center justify-center rounded-card border border-dashed border-border p-4 text-text-muted">
                        <span className="text-center text-xs font-medium">{t('appointments.no_appointments')}</span>
                    </div>
                )}
            </div>
        </section>
    );
};

const AppointmentCard = ({
    appt,
    patient,
    t,
    formatAppointmentDateTime,
    pendingStatusIds,
    alertsByAppointmentId,
    onStatusChange,
    onDelete,
    onEdit,
    onPostpone,
    isOverlay
}) => {
    const {
        attributes,
        listeners,
        setNodeRef,
        transform,
        transition,
        isDragging
    } = useSortable({ id: appt?.id || 'null' });

    if (!appt) return null;

    const style = {
        transform: CSS.Translate.toString(transform),
        transition,
        zIndex: isOverlay ? 1000 : undefined,
    };

    const displayName = appt.patient_name || patient?.name || t('common.unknown', 'Unknown');

    return (
        <article
            ref={setNodeRef}
            style={style}
            className={`relative min-w-0 rounded-card border border-border bg-surface p-3.5 transition-colors ${isDragging ? 'opacity-0' : 'opacity-100'} ${isOverlay ? 'shadow-lg ring-2 ring-primary' : 'hover:border-border-strong'}`}
        >
            <div className="mb-2.5 flex min-w-0 items-start gap-2">
                {!isOverlay && (
                    <button
                        type="button"
                        {...attributes}
                        {...listeners}
                        className="inline-flex h-9 w-7 shrink-0 cursor-grab touch-none items-center justify-center rounded-control text-text-muted transition-colors hover:bg-surface-hover hover:text-text-primary active:cursor-grabbing"
                        aria-label={t('appointments.drag_handle', 'Drag appointment')}
                    >
                        <GripVertical size={16} aria-hidden="true" />
                    </button>
                )}
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control bg-primary/10 text-sm font-semibold text-primary">
                    {displayName?.charAt(0) || '?'}
                </div>
                <div className="min-w-0 flex-1">
                    <h4 className="truncate text-sm font-semibold text-text-primary" dir="auto">
                        {displayName}
                    </h4>
                    <p className="text-xs text-text-muted tabular-nums">#{appt.id}</p>
                </div>
                {!isOverlay && (
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => onPostpone(appt)}
                            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-900/20"
                            title={t('appointments.actions.postpone')}
                            aria-label={t('appointments.actions.postpone')}
                        >
                            <CalendarClock size={14} aria-hidden="true" />
                        </button>
                        <button
                            type="button"
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => onEdit(appt)}
                            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40 dark:hover:text-primary-300"
                            title={t('appointments.actions.edit')}
                            aria-label={t('appointments.actions.edit')}
                        >
                            <Edit2 size={14} aria-hidden="true" />
                        </button>
                        <button
                            type="button"
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => onDelete(appt.id)}
                            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-red-50 hover:text-red-700 dark:hover:bg-red-950/30"
                            title={t('common.delete', 'Delete')}
                            aria-label={t('common.delete', 'Delete')}
                        >
                            <Trash2 size={14} aria-hidden="true" />
                        </button>
                    </div>
                )}
            </div>

            <div className="mb-2.5 flex min-w-0 items-center gap-1.5 text-xs font-medium text-text-secondary tabular-nums">
                <Clock size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                <span dir="ltr" className="min-w-0 truncate">{formatAppointmentDateTime(appt.date_time)}</span>
            </div>

            <div className="mb-2.5 flex min-w-0 items-center gap-1.5 text-xs font-medium text-text-secondary">
                <User size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                <span className="min-w-0 truncate">{appt.doctor_name || '-'}</span>
            </div>

            {appt.notes && (
                <p className="mb-3 line-clamp-2 break-words text-xs text-text-secondary">
                    {appt.notes}
                </p>
            )}

            {!isOverlay && (
                <LateLabWorkBadge
                    alerts={alertsByAppointmentId?.get(appt.id)}
                    compact
                    className="mb-2.5"
                />
            )}

            {!isOverlay && (
                <div className="border-t border-border pt-2.5">
                    <StatusSelect appt={appt} t={t} onStatusChange={onStatusChange} disabled={pendingStatusIds?.has(appt.id)} />
                </div>
            )}
        </article>
    );
};
