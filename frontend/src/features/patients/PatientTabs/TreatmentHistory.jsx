import ObservationSummary from '@/features/care-sessions/ObservationSummary';
import { useState } from 'react';
import PropTypes from 'prop-types';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
    Edit2,
    Trash2,
    ChevronDown,
    ChevronUp,
    Calendar,
    Activity,
    CheckCircle2,
    CalendarClock,
    Settings2,
    History,
    AlertTriangle,
} from 'lucide-react';
import { fdiToPalmer, formatTreatmentTeeth, parseTreatmentTeeth } from '@/utils/toothUtils';
import { formatTreatmentNotesForDisplay } from '@/utils/formatClinicalNotes';
import { useTranslation } from 'react-i18next';
import ProcedureStatusControl from '@/features/clinical-chart/components/ProcedureStatusControl';
import { CANONICAL_PROCEDURES_BY_CODE } from '@/features/clinical-chart/domain/catalogDefinitions';
import FollowUpManagementModal from '@/features/care-sessions/FollowUpManagementModal';
import HistoricalCareSessionModal from '@/features/care-sessions/HistoricalCareSessionModal';
import CareSessionAddendumModal from '@/features/care-sessions/CareSessionAddendumModal';
import VisitDocumentation from '@/features/care-sessions/VisitDocumentation';
import CareObservationAmendmentModal from '@/features/care-sessions/CareObservationAmendmentModal';
import { getPatientCareSessions } from '@/api/patients';
import { usePatientClinicalWorkItems } from '../hooks/usePatientClinicalWorkItems';
import { getDoctors } from '@/api/admin';
import { useAuthStore } from '@/store/auth.store';

/**
 * Format date handling actual_visit_date or session_date (Fixes Defect 4).
 */
function formatCareSessionDate(session) {
    if (!session) return '--';
    const dateVal = session.actual_visit_date || session.session_date || session.started_at || session.date || session.created_at;
    if (!dateVal) return '--';
    try {
        return new Date(dateVal).toLocaleDateString([], {
            year: 'numeric',
            month: 'short',
            day: 'numeric',
        });
    } catch {
        return String(dateVal);
    }
}

/**
 * Checks if a CareSession belongs to a specific Treatment row via verified work_item_id provenance.
 */
function isSessionMatchingTreatment(session, item) {
    if (!session || !item || !item.work_item_id) return false;

    // 1. Check if care_session_procedures table links to work_item_id
    if (session.procedures && session.procedures.length > 0) {
        const matchesProc = session.procedures.some(
            (p) => String(p.work_item_id) === String(item.work_item_id)
        );
        if (matchesProc) return true;
    }

    // 2. Check steps work_item_id
    if (session.steps && session.steps.length > 0) {
        const matchesStep = session.steps.some(
            (s) => String(s.work_item_id) === String(item.work_item_id)
        );
        if (matchesStep) return true;
    }

    // 3. Check observations work_item_id
    if (session.observations && session.observations.length > 0) {
        const matchesObs = session.observations.some(
            (o) => String(o.work_item_id) === String(item.work_item_id)
        );
        if (matchesObs) return true;
    }

    return false;
}

const TreatmentHistory = ({
    history = [],
    patientId,
    careSessions: propCareSessions,
    nativeWritesEnabled = false,
    nativeWritesLoading = false,
    onRecheckNativeWrites,
    onEdit,
    onDelete,
    onAdd,
}) => {
    const { t, i18n } = useTranslation();
    const queryClient = useQueryClient();
    const [viewMode, setViewMode] = useState('procedures'); // 'procedures' | 'sessions'
    const [expandedRowIds, setExpandedRowIds] = useState(new Set());
    const [managingFollowUpRequest, setManagingFollowUpRequest] = useState(null);
    const [isHistoricalModalOpen, setIsHistoricalModalOpen] = useState(false);
    const [amendingObservation, setAmendingObservation] = useState(null); // { observation, sessionId }
    const [amendingVisit, setAmendingVisit] = useState(null);

    const user = useAuthStore((state) => state.user);
    const role = (user?.role || '').toLowerCase();
    const permissionsList = Array.isArray(user?.permissions)
        ? user.permissions
        : (typeof user?.permissions === 'string' ? JSON.parse(user?.permissions || '[]') : []);

    const hasClinicalWritePermission =
        ['admin', 'super_admin', 'doctor'].includes(role) ||
        permissionsList.includes('clinical:write') ||
        permissionsList.includes('clinical_write') ||
        permissionsList.includes('CLINICAL_WRITE');
    const canManageClinicalFollowUp = hasClinicalWritePermission && nativeWritesEnabled;

    const doctorsQuery = useQuery({
        queryKey: ['doctors', 'treatment-history'],
        queryFn: async () => {
            const res = await getDoctors();
            const docs = res?.data?.doctors || res?.data || [];
            return Array.isArray(docs) ? docs : [];
        },
        enabled: canManageClinicalFollowUp,
        staleTime: 5 * 60 * 1000,
    });
    const doctors = doctorsQuery.data || [];

    // Fetch care sessions for patient (Defect 6 fix)
    const { data: fetchedSessions = [] } = useQuery({
        queryKey: ['patient', patientId, 'care-sessions'],
        queryFn: async () => {
            if (!patientId) return [];
            const res = await getPatientCareSessions(patientId);
            return res?.data?.data || res?.data || [];
        },
        enabled: Boolean(patientId && !propCareSessions && nativeWritesEnabled),
    });

    const { data: workItems = [] } = usePatientClinicalWorkItems(patientId, nativeWritesEnabled);

    const allSessions = propCareSessions || fetchedSessions;
    const careSessions = allSessions.filter((session) => !session.amends_session_id);
    const renderDocumentation = (session) => <VisitDocumentation session={session} addenda={allSessions.filter((entry) => entry.amends_session_id === session.id)} doctors={doctors} canAmend={canManageClinicalFollowUp} onAmend={setAmendingVisit} t={t} />;

    const linkedWorkItemIds = new Set(
        (history || [])
            .map((h) => h.work_item_id)
            .filter((wid) => wid !== null && wid !== undefined)
            .map(String)
    );
    const isArabic = i18n?.language?.startsWith('ar');
    const proposedWorkItems = nativeWritesEnabled
        ? workItems
              .filter((wi) => {
                  if (!wi || wi.id == null) return false;
                  if (String(wi.kind || '').toLowerCase() !== 'procedure') return false;
                  if (String(wi.status || '').toLowerCase() !== 'proposed') return false;
                  if (linkedWorkItemIds.has(String(wi.id))) return false;
                  return true;
              })
              .map((wi) => {
                  const catalogDef = CANONICAL_PROCEDURES_BY_CODE.get(String(wi.code || '').toUpperCase());
                  const procedureLabel =
                      wi.title ||
                      wi.display_name ||
                      (catalogDef ? (isArabic ? catalogDef.nameAr : catalogDef.name) : wi.code) ||
                      'Procedure';
                  const targets = Array.isArray(wi.targets) ? wi.targets : [];
                  const toothKeys = [...new Set(targets.map((target) => target?.tooth_key).filter(Boolean).map(String))];
                  const toothDisplay =
                      toothKeys.length > 0
                          ? toothKeys
                                .map((tk) => fdiToPalmer(Number(tk) || tk) || `T${tk}`)
                                .join(', ')
                          : '-';

                  return {
                      rowKey: `proposed-wi-${wi.id}`,
                      work_item_id: wi.id,
                      code: wi.code,
                      date: wi.created_at || wi.recorded_at || null,
                      toothDisplay,
                      procedureLabel,
                      notes: wi.notes || '',
                  };
              })
        : [];

    const totalProceduresCount = history.length + proposedWorkItems.length;

    const availableWorkItems = (history || [])
        .filter((h) => Boolean(h.work_item_id))
        .map((h) => {
            const teethDisplay = formatTreatmentTeeth(h, { empty: '' });
            return {
                id: h.work_item_id,
                code: h.procedure || h.procedure_code || 'PROC',
                tooth_number: h.tooth_number,
                tooth_numbers: h.tooth_numbers,
                display_label: `${h.procedure || 'Procedure'} ${teethDisplay ? `(${teethDisplay})` : ''}`,
            };
        });

    const handleHistorySuccess = () => {
        queryClient.invalidateQueries({ queryKey: ['patient', patientId, 'care-sessions'] });
        setManagingFollowUpRequest(null);
        setIsHistoricalModalOpen(false);
        setAmendingObservation(null);
        setAmendingVisit(null);
    };

    const toggleRow = (itemId) => {
        setExpandedRowIds((prev) => {
            const next = new Set(prev);
            if (next.has(itemId)) {
                next.delete(itemId);
            } else {
                next.add(itemId);
            }
            return next;
        });
    };

    const sessionStatusLabel = (status) => ({
        completed: t('care_session.step_completed', 'Completed'),
        in_progress: t('care_session.status_in_progress', 'Active Visit'),
        paused: t('care_sessions.status_paused', 'Paused Session'),
        cancelled: t('care_session.cancelled_label', 'Cancelled'),
    })[status] || status;

    return (
        <div
            data-testid="treatment-history-container"
            className="rounded-card border border-border bg-surface overflow-hidden"
        >
            {/* Header with View Mode Switcher and Add Manual */}
            <div className="grid min-w-0 gap-3 border-b border-border p-3.5 sm:p-4 bg-surface-subtle/50">
                <div className="flex min-w-0 flex-wrap items-center gap-3">
                    <h3 className="font-semibold text-text-primary">
                        {t('patientDetails.treatment_history.title', 'Treatment & Visit History')}
                    </h3>
                    {careSessions.length > 0 && (
                        <div className="grid w-full min-w-0 grid-cols-2 rounded-control border border-border bg-surface p-1 sm:w-auto text-xs font-semibold tabular-nums">
                            <button
                                type="button"
                                data-testid="view-procedures-tab"
                                onClick={() => setViewMode('procedures')}
                                className={`min-h-9 rounded-control px-2.5 py-1.5 text-center transition-colors ${
                                    viewMode === 'procedures'
                                        ? 'bg-primary-700 text-white'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                            >
                                {t('patientDetails.treatment_history.procedures_view', 'Procedures')} ({totalProceduresCount})
                            </button>
                            <button
                                type="button"
                                data-testid="view-sessions-tab"
                                onClick={() => setViewMode('sessions')}
                                className={`min-h-9 rounded-control px-2.5 py-1.5 text-center transition-colors ${
                                    viewMode === 'sessions'
                                        ? 'bg-primary-700 text-white'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                            >
                                {t('patientDetails.treatment_history.sessions_view', 'Visits & Care Sessions')} ({careSessions.length})
                            </button>
                        </div>
                    )}
                </div>

                <div className="flex min-w-0 flex-wrap items-center gap-2">
                    {hasClinicalWritePermission && (
                        <button
                            type="button"
                            data-testid="record-past-visit-btn"
                            disabled={!nativeWritesEnabled}
                            aria-describedby={!nativeWritesEnabled ? 'native-session-unavailable' : undefined}
                            onClick={() => setIsHistoricalModalOpen(true)}
                            className="inline-flex min-h-10 items-center gap-1.5 rounded-control border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-text-primary hover:bg-surface-hover disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            <History className="h-3.5 w-3.5 text-primary" />
                            <span>{t('patientDetails.treatment_history.record_past_visit', '+ Record Session')}</span>
                        </button>
                    )}
                    {onAdd && (
                        <button
                            type="button"
                            onClick={onAdd}
                            className="inline-flex min-h-10 items-center justify-center rounded-control border border-primary/30 bg-primary/5 px-3 py-1.5 text-xs font-semibold text-primary-700 hover:bg-primary/10 dark:text-primary-300"
                        >
                            {t('patientDetails.treatment_history.add_manual', '+ Add Procedure')}
                        </button>
                    )}
                </div>
                {hasClinicalWritePermission && !nativeWritesEnabled && !nativeWritesLoading && !isHistoricalModalOpen && (
                    <div id="native-session-unavailable" data-testid="native-session-unavailable" role="status" className="space-y-2 text-sm text-text-secondary">
                        <p>{t('care_session.native_writes_unavailable', 'Session recording is not enabled for this clinic. Ask the system administrator to enable clinical sessions, then check again.')}</p>
                        {onRecheckNativeWrites && (
                            <button type="button" onClick={onRecheckNativeWrites} className="min-h-11 font-bold text-primary">
                                {t('care_session.recheck_availability', 'Check again')}
                            </button>
                        )}
                    </div>
                )}
            </div>

            {/* PROCEDURES VIEW */}
            {viewMode === 'procedures' && (
                <div className="min-w-0 p-3 sm:overflow-x-auto sm:p-0">
                    <table className="block w-full text-start align-middle sm:table" data-testid="treatments-table">
                        <thead className="hidden bg-slate-50 text-xs font-bold text-slate-600 sm:table-header-group dark:bg-slate-800/60 dark:text-slate-400">
                            <tr>
                                <th className="p-3.5 whitespace-nowrap">{t('patientDetails.treatment_history.date', 'Date')}</th>
                                <th className="p-3.5 whitespace-nowrap">{t('patientDetails.treatment_history.tooth', 'Tooth')}</th>
                                <th className="p-3.5 whitespace-nowrap min-w-[130px]">{t('patientDetails.treatment_history.diagnosis', 'Diagnosis')}</th>
                                <th className="p-3.5 whitespace-nowrap min-w-[150px]">{t('patientDetails.treatment_history.treatment', 'Procedure')}</th>
                                <th className="p-3.5 whitespace-nowrap">{t('patientDetails.treatment_history.status', 'Status')}</th>
                                <th className="p-3.5 whitespace-nowrap min-w-[200px]">{t('patientDetails.treatment_history.details', 'Details & Sessions')}</th>
                                <th className="p-3.5 whitespace-nowrap">{t('patientDetails.treatment_history.actions', 'Actions')}</th>
                            </tr>
                        </thead>
                        <tbody className="block space-y-3 sm:table-row-group sm:space-y-0 sm:divide-y sm:divide-border">
                            {history.map((item) => {
                                const matchedSessions = careSessions.filter((s) => isSessionMatchingTreatment(s, item));
                                const isExpanded = expandedRowIds.has(item.id);

                                return (
                                    <tr key={item.id} className="grid min-w-0 grid-cols-2 gap-3 rounded-card border border-border bg-surface p-3 transition-colors sm:table-row sm:border-0 sm:p-0 sm:hover:bg-surface-subtle">
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary tabular-nums sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.date', 'Date')}</span>
                                            {item.date ? new Date(item.date).toLocaleDateString() : '--'}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary tabular-nums sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.tooth', 'Tooth')}</span>
                                            <div className="flex flex-wrap items-center gap-1">
                                                <span>{formatTreatmentTeeth(item)}</span>
                                                {parseTreatmentTeeth(item).length > 1 && (
                                                    <span
                                                        data-testid={`multi-teeth-badge-${item.id}`}
                                                        className="inline-flex items-center rounded-md bg-blue-50 px-1.5 py-0.5 text-[11px] font-bold text-blue-700 dark:bg-blue-950/60 dark:text-blue-300"
                                                    >
                                                        {t('patientDetails.treatment_history.multi_teeth_badge', '{{count}} أسنان', { count: parseTreatmentTeeth(item).length })}
                                                    </span>
                                                )}
                                            </div>
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.diagnosis', 'Diagnosis')}</span>
                                            {item.diagnosis || '-'}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2 order-first font-bold sm:order-none">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.treatment', 'Procedure')}</span>
                                            {item.procedure}
                                        </td>
                                        {/* Defect 7 Fix: ProcedureStatusControl replaces static badge */}
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.status', 'Status')}</span>
                                            {patientId && item.work_item_id ? (
                                                <ProcedureStatusControl
                                                    patientId={Number(patientId)}
                                                    workItemId={item.work_item_id}
                                                    versionId={item.work_item_version_id}
                                                    currentStatus={item.status}
                                                    compact
                                                />
                                            ) : (
                                                <span
                                                    className={`inline-block px-2 py-0.5 rounded-full text-xs font-bold ${
                                                        item.status === 'Done'
                                                            ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300'
                                                            : item.status === 'In Progress'
                                                            ? 'bg-blue-100 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300'
                                                            : item.status === 'Pending'
                                                            ? 'bg-amber-100 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300'
                                                            : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400'
                                                    }`}
                                                >
                                                    {t(`patientDetails.treatment_history.statuses.${item.status || 'Done'}`, item.status || 'Done')}
                                                </span>
                                            )}
                                        </td>
                                        {/* Details & Expandable Actual Care Sessions (Defect 6 Fix) */}
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.details', 'Details & Sessions')}</span>
                                            {item.canal_count && (
                                                <div className="font-bold mb-1 text-blue-700 dark:text-blue-400">
                                                    {t('patientDetails.treatment_history.canal_count', 'Canals:')} {item.canal_count}
                                                </div>
                                            )}
                                            {(() => {
                                                try {
                                                    const canals = JSON.parse(item.canal_lengths);
                                                    if (Array.isArray(canals) && canals.length > 0) {
                                                        return (
                                                            <div className="flex flex-wrap gap-1.5 my-1">
                                                                {canals.map((c, idx) => (
                                                                    <div
                                                                        key={idx}
                                                                        className="flex items-center gap-1 bg-blue-50 border border-blue-200 px-2 py-0.5 rounded-md dark:border-blue-900/60 dark:bg-blue-950/40"
                                                                    >
                                                                        <span className="font-bold text-blue-800 dark:text-blue-300">
                                                                            {c.name || t('patientDetails.treatment_history.canal_default_name', 'Canal')}:
                                                                        </span>
                                                                        <span className="font-mono text-blue-900 font-bold dark:text-blue-200">
                                                                            {c.length}
                                                                        </span>
                                                                        <span className="text-xs text-blue-500">
                                                                            {t('patientDetails.treatment_history.canal_unit', 'mm')}
                                                                        </span>
                                                                    </div>
                                                                ))}
                                                            </div>
                                                        );
                                                    }
                                                    return item.canal_lengths ? (
                                                        <div className="font-bold text-slate-800 bg-yellow-50 p-1 rounded border border-yellow-200 dark:bg-yellow-950/30 dark:border-yellow-800/40">
                                                            {t('patientDetails.treatment_history.lengths', 'Lengths:')} {item.canal_lengths}
                                                        </div>
                                                    ) : null;
                                                } catch {
                                                    return item.canal_lengths ? (
                                                        <div className="font-bold text-slate-800 dark:text-slate-200">
                                                            {t('patientDetails.treatment_history.lengths', 'Lengths:')} {item.canal_lengths}
                                                        </div>
                                                    ) : null;
                                                }
                                            })()}
                                            {item.complications && (
                                                <div className="mt-1 inline-flex items-center gap-1.5 rounded-control bg-red-50 px-2 py-1 text-xs font-medium text-red-700 dark:bg-red-950/30 dark:text-red-300">
                                                    <AlertTriangle size={13} className="shrink-0" aria-hidden="true" />
                                                    <span>{item.complications}</span>
                                                </div>
                                            )}
                                            {formatTreatmentNotesForDisplay(item.notes, t) && (
                                                <div className="mt-1 text-slate-500 italic text-xs dark:text-slate-400">
                                                    {formatTreatmentNotesForDisplay(item.notes, t)}
                                                </div>
                                            )}

                                            {/* Expandable Real Care Sessions Toggle (Defect 6 Fix) */}
                                            {matchedSessions.length > 0 && (
                                                <div className="mt-2">
                                                    <button
                                                        type="button"
                                                        data-testid={`toggle-sessions-${item.id}`}
                                                        onClick={() => toggleRow(item.id)}
                                                        className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/80 px-2 py-0.5 text-xs font-bold text-indigo-700 transition-colors hover:bg-indigo-100 dark:border-indigo-900/60 dark:bg-indigo-950/40 dark:text-indigo-300"
                                                    >
                                                        <Activity className="h-3 w-3" />
                                                        <span>
                                                            {t('patientDetails.treatment_history.care_sessions_count', `Care Sessions (${matchedSessions.length})`, {
                                                                count: matchedSessions.length,
                                                            })}
                                                        </span>
                                                        {isExpanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
                                                    </button>

                                                    {/* Expanded Session Cards */}
                                                    {isExpanded && (
                                                        <div
                                                            data-testid={`sessions-breakdown-${item.id}`}
                                                            className="mt-2 space-y-2 border-s-2 border-primary/40 ps-3"
                                                        >
                                                            {matchedSessions.map((session) => (
                                                                <div
                                                                    key={session.id}
                                                                    className="rounded-control border border-border bg-surface-subtle/50 p-2.5"
                                                                >
                                                                    <div className="flex flex-wrap items-center justify-between gap-1.5 pb-1.5 border-b border-border">
                                                                        <div className="flex min-w-0 flex-wrap items-center gap-2 tabular-nums">
                                                                            <span className="font-semibold text-text-primary">
                                                                                {t('care_session.session_label', 'Session')} <bdi dir="ltr">#{session.id}</bdi>
                                                                            </span>
                                                                            <span className="flex items-center gap-1 text-xs text-text-secondary">
                                                                                <Calendar className="h-3 w-3" />
                                                                                {formatCareSessionDate(session)}
                                                                            </span>
                                                                            {session.is_historical && (
                                                                                <span className="rounded bg-slate-100 px-1.5 py-0.2 text-xs font-semibold text-slate-600 dark:bg-slate-700 dark:text-slate-300">
                                                                                    {t('care_session.past_visit_badge', 'Past visit')}
                                                                                </span>
                                                                            )}
                                                                        </div>
                                                                        <span
                                                                            className={`rounded-full px-2 py-0.2 text-xs font-bold ${
                                                                                session.status === 'completed'
                                                                                    ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300'
                                                                                    : session.status === 'in_progress'
                                                                                    ? 'bg-blue-100 text-blue-800 dark:bg-blue-950/60 dark:text-blue-300'
                                                                                    : 'bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300'
                                                                            }`}
                                                                        >
                                                                            {sessionStatusLabel(session.status)}
                                                                        </span>
                                                                    </div>

                                                                    {/* Steps executed in this session */}
                                                                    {session.steps && session.steps.length > 0 && (
                                                                        <div className="mt-2 space-y-1">
                                                                            <span className="text-xs font-bold uppercase tracking-wider text-slate-500">
                                                                                {t('care_session.steps_tab', 'Workflow Steps')} ({(session.steps || []).filter((s) => s.status === 'completed').length}/{(session.steps || []).length}):
                                                                            </span>
                                                                            <div className="flex flex-wrap gap-1">
                                                                                {session.steps.map((step) => (
                                                                                    <span
                                                                                        key={step.id}
                                                                                        className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium ${
                                                                                            step.status === 'completed'
                                                                                                ? 'bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300'
                                                                                                : 'bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-300'
                                                                                        }`}
                                                                                    >
                                                                                        {step.status === 'completed' && <CheckCircle2 className="h-3 w-3 text-emerald-600" />}
                                                                                        <span>{step.title}</span>
                                                                                    </span>
                                                                                ))}
                                                                            </div>
                                                                        </div>
                                                                    )}

                                                                    <div className="mt-3 min-w-0">
                                                                        <ObservationSummary
                                                                            observations={session.observations || []}
                                                                            t={t}
                                                                            testIdPrefix="obs-item"
                                                                            actionIdPrefix="amend-obs-btn"
                                                                            onAmend={canManageClinicalFollowUp ? (observation) => setAmendingObservation({ observation, sessionId: session.id }) : undefined}
                                                                        />
                                                                    </div>

                                                                    {/* Session Notes */}
                                                                    {renderDocumentation(session)}

                                                                    {/* Next Visit Requests */}
                                                                    {session.next_visit_requests && session.next_visit_requests.length > 0 && (
                                                                        <div className="mt-2 space-y-1">
                                                                            {session.next_visit_requests.map((nvr) => (
                                                                                <div
                                                                                    key={nvr.id}
                                                                                    className="flex items-center gap-1.5 rounded-md bg-blue-50/80 px-2 py-1 text-xs font-semibold text-blue-900 border border-blue-200 dark:bg-blue-950/30 dark:border-blue-900/40 dark:text-blue-300"
                                                                                >
                                                                                    <CalendarClock className="h-3.5 w-3.5 text-blue-600" />
                                                                                    <span>{t('care_session.followup_prefix', 'Follow-up')}: {nvr.reason} ({nvr.suggested_duration_minutes}{t('care_session.duration_unit_short', 'm')})</span>
                                                                                    {canManageClinicalFollowUp && (
                                                                                        <button
                                                                                            type="button"
                                                                                            onClick={() => setManagingFollowUpRequest({ ...nvr, patient_id: Number(patientId) })}
                                                                                            data-testid={`manage-follow-up-btn-${nvr.id}`}
                                                                                            className="ms-auto inline-flex items-center gap-1 rounded bg-blue-100 px-1.5 py-0.5 text-xs font-bold text-blue-800 hover:bg-blue-200 dark:bg-blue-900/60 dark:text-blue-200"
                                                                                            title={t('common.manage', 'Manage')}
                                                                                        >
                                                                                            <Settings2 className="h-3 w-3" />
                                                                                            <span>{t('common.manage', 'Manage')}</span>
                                                                                        </button>
                                                                                    )}
                                                                                    <span className="rounded bg-blue-200/60 px-1.5 py-0.2 text-xs uppercase font-bold text-blue-800 dark:bg-blue-900 dark:text-blue-200">
                                                                                        {nvr.status}
                                                                                    </span>
                                                                                </div>
                                                                            ))}
                                                                        </div>
                                                                    )}
                                                                </div>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                            )}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.actions', 'Actions')}</span>
                                            <div className="flex gap-1.5">
                                                {onEdit && (
                                                    <button
                                                        type="button"
                                                        onClick={() => onEdit(item)}
                                                        className="inline-flex min-h-10 min-w-10 items-center justify-center text-slate-500 hover:text-blue-600 hover:bg-blue-50 rounded-lg dark:hover:bg-slate-800"
                                                        title={t('common.edit', 'Edit')}
                                                    >
                                                        <Edit2 size={15} />
                                                    </button>
                                                )}
                                                {onDelete && (
                                                    <button
                                                        type="button"
                                                        onClick={() => onDelete(item.id)}
                                                        className="inline-flex min-h-10 min-w-10 items-center justify-center text-slate-500 hover:text-red-600 hover:bg-red-50 rounded-lg dark:hover:bg-slate-800"
                                                        title={t('common.delete', 'Delete')}
                                                    >
                                                        <Trash2 size={15} />
                                                    </button>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                );
                            })}
                            {proposedWorkItems.map((item) => {
                                const matchedSessions = careSessions.filter((s) => isSessionMatchingTreatment(s, item));
                                const isExpanded = expandedRowIds.has(item.rowKey);

                                return (
                                    <tr
                                        key={item.rowKey}
                                        data-testid={`proposed-work-item-row-${item.work_item_id}`}
                                        className="grid min-w-0 grid-cols-2 gap-3 rounded-card border border-border bg-surface p-3 transition-colors sm:table-row sm:border-0 sm:p-0 sm:hover:bg-surface-subtle"
                                    >
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary tabular-nums sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.date', 'Date')}</span>
                                            {item.date ? new Date(item.date).toLocaleDateString() : '--'}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary tabular-nums sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.tooth', 'Tooth')}</span>
                                            {item.toothDisplay}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.diagnosis', 'Diagnosis')}</span>
                                            -
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2 order-first font-bold sm:order-none">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.treatment', 'Procedure')}</span>
                                            {item.procedureLabel}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.status', 'Status')}</span>
                                            <span
                                                data-testid={`proposed-status-badge-${item.work_item_id}`}
                                                className="inline-block rounded-full border border-sky-200 bg-sky-50 px-2 py-0.5 text-xs font-bold text-sky-700 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-300"
                                            >
                                                {t('clinical.status.proposed', 'Proposed')}
                                            </span>
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-primary sm:table-cell sm:space-y-0 sm:p-3 col-span-2">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.details', 'Details & Sessions')}</span>
                                            {formatTreatmentNotesForDisplay(item.notes, t) && (
                                                <div className="mt-1 text-slate-500 italic text-xs dark:text-slate-400">
                                                    {formatTreatmentNotesForDisplay(item.notes, t)}
                                                </div>
                                            )}
                                            {matchedSessions.length > 0 && (
                                                <div className="mt-2">
                                                    <button
                                                        type="button"
                                                        data-testid={`toggle-sessions-${item.rowKey}`}
                                                        onClick={() => toggleRow(item.rowKey)}
                                                        className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/80 px-2 py-0.5 text-xs font-bold text-indigo-700 transition-colors hover:bg-indigo-100 dark:border-indigo-900/60 dark:bg-indigo-950/40 dark:text-indigo-300"
                                                    >
                                                        <Activity className="h-3 w-3" />
                                                        <span>
                                                            {t('patientDetails.treatment_history.care_sessions_count', `Care Sessions (${matchedSessions.length})`, {
                                                                count: matchedSessions.length,
                                                            })}
                                                        </span>
                                                        {isExpanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
                                                    </button>
                                                    {isExpanded && (
                                                        <div className="mt-2 space-y-2 rounded-xl border border-indigo-100 bg-indigo-50/30 p-2.5 dark:border-indigo-900/30 dark:bg-indigo-950/20">
                                                            {matchedSessions.map((session) => (
                                                                <div
                                                                    key={session.id}
                                                                    className="rounded-lg border border-slate-200 bg-white p-2.5 shadow-xs dark:border-slate-700 dark:bg-slate-800"
                                                                >
                                                                    <div className="flex flex-wrap items-center justify-between gap-1.5 pb-1 border-b border-slate-100 dark:border-slate-700/60">
                                                                        <span className="font-bold text-indigo-950 dark:text-indigo-300">
                                                                            {t('care_session.session_label', 'Session')} <bdi dir="ltr">#{session.id}</bdi>
                                                                        </span>
                                                                        <span className="flex items-center gap-1 text-xs text-slate-500 dark:text-slate-400">
                                                                            <Calendar className="h-3 w-3" />
                                                                            {formatCareSessionDate(session)}
                                                                        </span>
                                                                    </div>
                                                                    {renderDocumentation(session)}
                                                                </div>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                            )}
                                        </td>
                                        <td className="block min-w-0 space-y-1 text-xs text-text-secondary sm:table-cell sm:space-y-0 sm:p-3">
                                            <span className="block text-xs font-medium text-text-secondary sm:hidden">{t('patientDetails.treatment_history.actions', 'Actions')}</span>
                                            <span>-</span>
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
            )}

            {/* UNIFIED SESSIONS TIMELINE VIEW */}
            {viewMode === 'sessions' && (
                <div className="divide-y divide-border" data-testid="care-sessions-timeline-view">
                    {careSessions.map((session) => (
                        <div
                            key={session.id}
                            data-testid={`timeline-session-${session.id}`}
                            className="p-4"
                        >
                            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5">
                                <div className="min-w-0">
                                    <h4 className="text-sm font-semibold text-text-primary tabular-nums">
                                        {t('care_session.care_session_title', 'Care Session')} <bdi dir="ltr">#{session.id}</bdi>
                                        {session.appointment_id && (
                                            <span className="ms-2 rounded-control bg-primary/10 px-1.5 py-0.5 text-xs font-medium text-primary-700 dark:text-primary-300">
                                                {t('care_session.appt_badge', 'Appt')} #{session.appointment_id}
                                            </span>
                                        )}
                                    </h4>
                                    <p className="mt-0.5 flex items-center gap-1.5 text-xs text-text-secondary tabular-nums">
                                        <Calendar className="h-3.5 w-3.5 text-text-muted" />
                                        <span>{t('care_session.visit_date', 'Visit Date')}: {formatCareSessionDate(session)}</span>
                                        {session.is_historical && (
                                            <span className="ms-1 rounded bg-surface-subtle px-1.5 py-0.5 text-xs font-medium text-text-secondary border border-border">
                                                {t('care_session.historical_entry', 'Historical Entry')}
                                            </span>
                                        )}
                                    </p>
                                </div>
                                <span
                                    className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${
                                        session.status === 'completed'
                                            ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300'
                                            : session.status === 'in_progress'
                                            ? 'bg-blue-100 text-blue-800 dark:bg-blue-950/60 dark:text-blue-300'
                                            : 'bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300'
                                    }`}
                                >
                                    {sessionStatusLabel(session.status)}
                                </span>
                            </div>

                            {/* Steps */}
                            {session.steps && session.steps.length > 0 && (
                                <div className="mt-2.5 space-y-1">
                                    <span className="text-xs font-bold uppercase tracking-wider text-slate-500">
                                        {t('care_session.steps_tab', 'Workflow Steps')} ({(session.steps || []).filter((s) => s.status === 'completed').length}/{(session.steps || []).length}):
                                    </span>
                                    <div className="flex flex-wrap gap-1.5">
                                        {session.steps.map((st) => (
                                            <span
                                                key={st.id}
                                                className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-medium ${
                                                    st.status === 'completed'
                                                        ? 'bg-emerald-50 text-emerald-800 border border-emerald-200 dark:bg-emerald-950/30 dark:text-emerald-300'
                                                        : 'bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-300'
                                                }`}
                                            >
                                                {st.status === 'completed' && <CheckCircle2 className="h-3 w-3 text-emerald-600" />}
                                                <span>{st.title}</span>
                                            </span>
                                        ))}
                                    </div>
                                </div>
                            )}

                            <div className="mt-3 min-w-0">
                                <ObservationSummary
                                    observations={session.observations || []}
                                    t={t}
                                    testIdPrefix="obs-timeline-item"
                                    actionIdPrefix="amend-timeline-obs-btn"
                                    onAmend={canManageClinicalFollowUp ? (observation) => setAmendingObservation({ observation, sessionId: session.id }) : undefined}
                                />
                            </div>

                            {/* Notes */}
                            {renderDocumentation(session)}

                            {/* Next Visit Requests */}
                            {session.next_visit_requests && session.next_visit_requests.length > 0 && (
                                <div className="mt-2.5 space-y-1.5">
                                    {session.next_visit_requests.map((nvr) => (
                                        <div
                                            key={nvr.id}
                                            className="flex items-center justify-between gap-2 rounded-lg bg-blue-50/80 px-2.5 py-1.5 text-xs font-semibold text-blue-900 border border-blue-200 dark:bg-blue-950/30 dark:border-blue-900/40 dark:text-blue-300"
                                        >
                                            <div className="flex items-center gap-1.5">
                                                <CalendarClock className="h-4 w-4 text-blue-600" />
                                                <span>{t('care_session.followup_prefix', 'Follow-up')}: {nvr.reason} ({nvr.suggested_duration_minutes}{t('care_session.duration_unit_short', 'm')})</span>
                                            </div>
                                            <span className="rounded bg-blue-200/80 px-2 py-0.5 text-xs uppercase font-bold text-blue-800 dark:bg-blue-900 dark:text-blue-200">
                                                {nvr.status}
                                            </span>
                                        </div>
                                    ))}
                                </div>
                            )}
                        </div>
                    ))}
                </div>
            )}

            {history.length === 0 && proposedWorkItems.length === 0 && careSessions.length === 0 && (
                <div className="p-8 text-center text-slate-500 dark:text-slate-400">
                    {t('patientDetails.treatment_history.empty', 'No treatment or visit history recorded yet.')}
                </div>
            )}

            {managingFollowUpRequest && (
                <FollowUpManagementModal
                    isOpen={Boolean(managingFollowUpRequest)}
                    request={managingFollowUpRequest}
                    doctors={doctors}
                    onClose={() => setManagingFollowUpRequest(null)}
                    onSuccess={handleHistorySuccess}
                />
            )}

            {isHistoricalModalOpen && (
                <HistoricalCareSessionModal
                    isOpen={isHistoricalModalOpen}
                    onClose={() => setIsHistoricalModalOpen(false)}
                    patientId={patientId}
                    patientWorkItems={availableWorkItems}
                    doctors={doctors}
                    currentUserId={user?.id}
                    nativeWritesEnabled={nativeWritesEnabled}
                    onRecheckNativeWrites={onRecheckNativeWrites}
                    onSuccess={handleHistorySuccess}
                    t={t}
                />
            )}

            {amendingVisit && <CareSessionAddendumModal patientId={patientId} session={amendingVisit} onClose={() => setAmendingVisit(null)} onSuccess={handleHistorySuccess} t={t} />}

            {amendingObservation && (
                <CareObservationAmendmentModal
                    isOpen={Boolean(amendingObservation)}
                    onClose={() => setAmendingObservation(null)}
                    patientId={patientId}
                    sessionId={amendingObservation.sessionId}
                    observation={amendingObservation.observation}
                    onSuccess={handleHistorySuccess}
                />
            )}
        </div>
    );
};

TreatmentHistory.propTypes = {
    history: PropTypes.arrayOf(PropTypes.object),
    patientId: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
    careSessions: PropTypes.arrayOf(PropTypes.object),
    nativeWritesEnabled: PropTypes.bool,
    nativeWritesLoading: PropTypes.bool,
    onRecheckNativeWrites: PropTypes.func,
    onEdit: PropTypes.func,
    onDelete: PropTypes.func,
    onAdd: PropTypes.func,
};

export default TreatmentHistory;
