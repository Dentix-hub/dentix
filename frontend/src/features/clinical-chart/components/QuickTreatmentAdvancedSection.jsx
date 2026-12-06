import { Calendar, CheckCircle2, Clock, SlidersHorizontal } from 'lucide-react';
import { format } from 'date-fns';
import { ar } from 'date-fns/locale';
import { Button } from '@/shared/ui';

/** Collapsible advanced section (canals, sessions notes, complications) inside QuickTreatmentSheet. */
export const QuickTreatmentAdvancedSection = ({
    treatment,
    setTreatment,
    currentStatus,
    consumedMaterials,
    effectiveTeeth,
    effectiveSurfacesByTooth,
    showAdvanced,
    setShowAdvanced,
    onClose,
    onOpenDetails,
    t,
}) => (
    <div>
        <button
            type="button"
            data-testid="quick-treatment-more-details-button"
            onClick={() => {
                if (typeof onOpenDetails === 'function') {
                    onClose?.();
                    onOpenDetails({
                        ...treatment,
                        status: currentStatus,
                        consumedMaterials,
                        selectedTeeth: effectiveTeeth,
                        selectedSurfacesByTooth: effectiveSurfacesByTooth,
                        escalated_from_quick_sheet: true,
                    });
                } else {
                    setShowAdvanced(!showAdvanced);
                }
            }}
            className="w-full py-2 text-xs text-blue-600 font-bold border border-blue-200 dark:border-blue-800 rounded-xl hover:bg-blue-50 dark:hover:bg-blue-950/40 transition-colors flex items-center justify-center gap-1.5"
        >
            <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{showAdvanced ? t('quick_treatment_sheet.hide_details', '- إخفاء التفاصيل') : t('quick_treatment_sheet.more_details_button', 'تفاصيل إضافية')}</span>
        </button>

        {showAdvanced && (
            <div className="mt-3 space-y-3 rounded-2xl border border-blue-100 bg-blue-50/30 p-3 dark:border-blue-900/40 dark:bg-blue-950/20">
                <div>
                    <label htmlFor="treatment-canal-count" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                        عدد القنوات
                    </label>
                    <input
                        id="treatment-canal-count"
                        type="number"
                        value={treatment.canal_count ?? ''}
                        onChange={(e) => setTreatment((prev) => ({ ...prev, canal_count: e.target.value }))}
                        placeholder="e.g. 3"
                        className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                    />
                </div>

                <div>
                    <span className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                        تفاصيل القنوات
                    </span>
                    {(treatment.canals || []).map((canal, idx) => (
                        <div key={idx} className="flex gap-2 mb-2">
                            <input
                                value={canal.name}
                                onChange={(e) => {
                                    const updated = [...treatment.canals];
                                    updated[idx] = { ...updated[idx], name: e.target.value };
                                    setTreatment((prev) => ({ ...prev, canals: updated }));
                                }}
                                placeholder="الاسم"
                                aria-label={`اسم القناة ${idx + 1}`}
                                className="flex-1 rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                            />
                            <input
                                value={canal.length}
                                onChange={(e) => {
                                    const updated = [...treatment.canals];
                                    updated[idx] = { ...updated[idx], length: e.target.value };
                                    setTreatment((prev) => ({ ...prev, canals: updated }));
                                }}
                                placeholder="مم"
                                aria-label={`طول القناة ${idx + 1}`}
                                className="w-20 rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                            />
                        </div>
                    ))}
                    <button
                        type="button"
                        onClick={() => setTreatment((prev) => ({
                            ...prev,
                            canals: [...(prev.canals || []), { name: '', length: '' }],
                        }))}
                        className="text-xs font-bold text-blue-600 hover:underline dark:text-blue-400"
                    >
                        + إضافة قناة
                    </button>
                </div>

                <div>
                    <label htmlFor="treatment-sessions-text" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                        جلسات العلاج
                    </label>
                    <textarea
                        id="treatment-sessions-text"
                        aria-label="جلسات العلاج"
                        value={treatment.sessions || ''}
                        onChange={(e) => setTreatment((prev) => ({ ...prev, sessions: e.target.value }))}
                        placeholder="جلسات العلاج..."
                        className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white h-16"
                    />
                </div>

                <div>
                    <label htmlFor="treatment-complications" className="mb-1 block text-xs font-bold text-red-600 dark:text-red-400">
                        مضاعفات العلاج
                    </label>
                    <textarea
                        id="treatment-complications"
                        aria-label="مضاعفات العلاج"
                        value={treatment.complications || ''}
                        onChange={(e) => setTreatment((prev) => ({ ...prev, complications: e.target.value }))}
                        placeholder="المضاعفات..."
                        className="w-full rounded-xl border border-red-200 bg-white p-2.5 text-xs text-red-700 outline-none focus:border-red-500 dark:border-red-900/60 dark:bg-slate-900 dark:text-red-300 h-16"
                    />
                </div>
            </div>
        )}
    </div>
);

/** Legacy treatment sessions summary + CareSession workspace launcher inside QuickTreatmentSheet. */
export const QuickTreatmentSessionsSection = ({
    isNativeWritesEnabled,
    isEditing,
    onOpenCareSessions,
    treatment,
    sessions,
    t,
}) => (
    <>
        {isNativeWritesEnabled && isEditing && onOpenCareSessions && (
            <Button type="button" onClick={onOpenCareSessions} data-testid="open-unified-care-sessions">
                {t('care_session.open_unified_visits', 'Open visit workspace and history')}
            </Button>
        )}
        {Boolean(isEditing && treatment.id && sessions.length > 0) && (
            <div className="space-y-3 rounded-2xl border border-slate-200 bg-slate-50/60 p-4 dark:border-slate-800 dark:bg-slate-900/40">
                <div className="flex items-center justify-between">
                    <h4 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-300">
                        <Clock size={16} className="text-blue-500" />
                        <span>{t('care_session.legacy_history_readonly', 'Previous session records (read-only)')}</span>
                    </h4>
                </div>

                <div className="space-y-2">
                    {sessions.length === 0 ? (
                        <div data-testid="empty-sessions-notice" className="rounded-xl border border-dashed border-slate-200 bg-white py-6 text-center dark:border-slate-800 dark:bg-slate-900/50">
                            <Clock size={28} className="mx-auto mb-2 text-slate-300 opacity-50 dark:text-slate-600" />
                            <p className="text-xs font-medium text-slate-500 dark:text-slate-400">
                                {t('quick_treatment_sheet.no_sessions', 'لا يوجد جلسات مسجلة بعد')}
                            </p>
                        </div>
                    ) : (
                        sessions.map((session, index) => (
                            <div
                                key={session.id ? `session-${session.id}-${index}` : `session-idx-${index}`}
                                className="rounded-xl border border-slate-100 bg-white p-3 shadow-xs transition-all dark:border-slate-800 dark:bg-slate-900"
                            >
                                <div className="mb-1 flex items-center justify-between">
                                    <div className="flex items-center gap-2">
                                        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-blue-50 font-mono text-[10px] font-bold text-blue-600 dark:bg-blue-950 dark:text-blue-300">
                                            #{sessions.length - index}
                                        </span>
                                        <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                                            {session.actual_visit_date || session.session_date || session.date || session.created_at
                                                ? format(new Date(session.actual_visit_date || session.session_date || session.date || session.created_at), 'PPP', { locale: ar })
                                                : ''}
                                        </span>
                                    </div>
                                    <CheckCircle2 size={14} className="text-emerald-500" />
                                </div>
                                <p className="text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
                                    {session.notes}
                                </p>
                                {session.next_session_date && (
                                    <div className="mt-2 flex items-center gap-1.5 border-t border-slate-50 pt-2 text-[10px] font-bold text-blue-600 dark:border-slate-800 dark:text-blue-400">
                                        <Calendar size={12} />
                                        <span>{t('quick_treatment_sheet.next_visit_prefix', 'الموعد القادم:')} {format(new Date(session.next_session_date), 'PPP', { locale: ar })}</span>
                                    </div>
                                )}
                            </div>
                        ))
                    )}
                </div>
            </div>
        )}
    </>
);
