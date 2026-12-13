import { Activity, CheckSquare, Edit3, Save, Square, X } from 'lucide-react';
import PlanAIToolPolicy from './PlanAIToolPolicy';
import { KNOWN_PLAN_FEATURES, formatBillingTerm } from './planFeatureUtils';

/** Inline editor card for an existing subscription plan inside PlansManager. */
const PlanEditFormCard = ({
    plan,
    editedPlanData,
    setEditedPlanData,
    currentFeatures,
    toggleEditFeature,
    handleEditCustomChange,
    onSavePlanClicked,
    onCancel,
    isRtl,
    t,
}) => (
    <div className="space-y-5 animate-fade-in">
        <div className="flex items-center gap-2 mb-4 text-indigo-600 font-bold pb-4 border-b border-indigo-100 dark:border-indigo-900/30">
            <Edit3 size={20} />
            {t('super_admin.plans.edit_plan') || 'تعديل الخطة'}
        </div>

        <div>
            <label className={`block text-xs font-bold text-slate-500 mb-1.5 ${isRtl ? 'me-1' : 'ms-1'}`}>
                {t('super_admin.plans.plan_name_label') || 'اسم الخطة (عربي)'}
            </label>
            <input
                type="text"
                value={editedPlanData.display_name_ar ?? plan.display_name_ar ?? ''}
                onChange={(e) => setEditedPlanData(prev => ({ ...prev, display_name_ar: e.target.value }))}
                className="w-full px-4 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 outline-none transition-all font-bold"
                placeholder={isRtl ? 'مثال: الباقة الذهبية' : 'Example: Gold Plan'}
            />
        </div>

        <div className="flex gap-4">
            <div className="flex-1">
                <label className={`block text-xs font-bold text-slate-500 mb-1.5 ${isRtl ? 'me-1' : 'ms-1'}`}>
                    {t('super_admin.plans.price_label') || 'السعر'} ({t('super_admin.finance.currency') || 'ج.م'})
                </label>
                <input
                    type="number"
                    min="0"
                    step="any"
                    value={editedPlanData.price ?? plan.price ?? 0}
                    onChange={(e) => setEditedPlanData(prev => ({ ...prev, price: e.target.value === '' ? '' : parseFloat(e.target.value) }))}
                    className="w-full px-4 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-indigo-500 outline-none font-bold"
                />
            </div>
            <div className="flex-1">
                <p className="text-sm font-bold">{formatBillingTerm({ ...plan, duration_days: editedPlanData.duration_days ?? plan.duration_days }, isRtl)}</p>
                <p className="text-xs text-slate-500">{isRtl ? 'التجديد حسب وحدة الفترة المحفوظة للباقة.' : 'Renewal follows the stored plan term.'}</p>
                <details className="mt-2 text-xs">
                    <summary>{isRtl ? 'مدة العقد بالأيام' : 'Contract duration in days'}</summary>
                    <label htmlFor="legacy_edit_duration">{t('super_admin.plans.duration_label')}</label>
                    <input
                        id="legacy_edit_duration"
                        type="number"
                        min="1"
                        value={editedPlanData.duration_days ?? plan.duration_days ?? 30}
                        onChange={(e) => setEditedPlanData(prev => ({ ...prev, duration_days: Number(e.target.value) }))}
                        className="w-full rounded border p-2 dark:bg-slate-900"
                    />
                </details>
            </div>
        </div>

        <div className="flex gap-4">
            <div className="flex-1">
                <label className={`block text-xs font-bold text-slate-500 mb-1.5 ${isRtl ? 'me-1' : 'ms-1'}`}>
                    {t('super_admin.plans.users_label') || 'الحد الأقصى للمستخدمين'}
                </label>
                <input
                    type="number"
                    min="1"
                    value={editedPlanData.max_users !== undefined ? (editedPlanData.max_users ?? '') : (plan.max_users ?? '')}
                    onChange={(e) => setEditedPlanData(prev => ({ ...prev, max_users: e.target.value === '' ? null : parseInt(e.target.value, 10) }))}
                    className="w-full px-4 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-indigo-500 outline-none font-bold placeholder-slate-300"
                    placeholder="∞"
                />
            </div>
            <div className="flex-1">
                <label className={`block text-xs font-bold text-slate-500 mb-1.5 ${isRtl ? 'me-1' : 'ms-1'}`}>
                    {t('super_admin.plans.patients_label') || 'الحد الأقصى للمرضى'}
                </label>
                <input
                    type="number"
                    min="1"
                    disabled
                    title={t('super_admin.plans.patient_limit_unenforced')}
                    value={editedPlanData.max_patients !== undefined ? (editedPlanData.max_patients ?? '') : (plan.max_patients ?? '')}
                    onChange={(e) => setEditedPlanData(prev => ({ ...prev, max_patients: e.target.value === '' ? null : parseInt(e.target.value, 10) }))}
                    className="w-full px-4 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-indigo-500 outline-none font-bold placeholder-slate-300"
                    placeholder="∞"
                />
                <p className="text-type-caption text-text-secondary">{t('super_admin.plans.patient_limit_unenforced')}</p>
            </div>
        </div>

        {/* Synchronized Feature Checklist */}
        <div className="p-4 bg-slate-50 dark:bg-slate-800/60 rounded-2xl border border-slate-200 dark:border-slate-700 space-y-3">
            <label className="block text-xs font-bold text-slate-600 dark:text-slate-300 uppercase tracking-wider">
                {t('super_admin.plans.features_label') || 'مميزات الخطة المتاحة'}
            </label>
            <div className="grid grid-cols-1 gap-2">
                {KNOWN_PLAN_FEATURES.map(feat => {
                    const isChecked = currentFeatures.keys.includes(feat.key);
                    const isSellable = feat.isSellable !== false;
                    return (
                        <button
                            type="button"
                            key={feat.key}
                            disabled={!isSellable}
                            onClick={() => isSellable && toggleEditFeature(feat.key)}
                            className={`w-full flex items-center justify-between p-2 rounded-xl text-xs font-bold transition-all text-start ${
                                !isSellable
                                    ? 'opacity-60 bg-slate-100/50 dark:bg-slate-800/40 text-slate-400 cursor-not-allowed'
                                    : isChecked
                                        ? 'bg-indigo-100/70 dark:bg-indigo-900/40 text-indigo-700 dark:text-indigo-300'
                                        : 'hover:bg-slate-200/50 dark:hover:bg-slate-700/50 text-slate-600 dark:text-slate-400'
                            }`}
                        >
                            <div className="flex items-center gap-3">
                                {isChecked ? <CheckSquare size={16} className={isSellable ? 'text-indigo-600 shrink-0' : 'text-slate-400 shrink-0'} /> : <Square size={16} className="text-slate-400 shrink-0" />}
                                <span>{isRtl ? feat.label_ar : feat.label_en}</span>
                            </div>
                            {!isSellable && (
                                <span className="text-[10px] px-2 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-500 font-normal">
                                    {t('super_admin.plans.feature_unavailable') || 'غير متاح'}
                                </span>
                            )}
                        </button>
                    );
                })}
            </div>
            <div className="pt-2 border-t border-slate-200 dark:border-slate-700">
                <input
                    type="text"
                    value={currentFeatures.custom}
                    onChange={(e) => handleEditCustomChange(e.target.value)}
                    placeholder={t('super_admin.plans.custom_features_placeholder') || 'مميزات إضافية مخصصة (مفصولة بفواصل)'}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 text-xs outline-none focus:ring-2 focus:ring-indigo-500"
                />
            </div>
        </div>

        <PlanAIToolPolicy
            value={Object.hasOwn(editedPlanData, 'ai_features') ? editedPlanData.ai_features : plan.ai_features}
            onChange={(ai_features) => setEditedPlanData(prev => ({ ...prev, ai_features }))}
        />

        {/* AI Settings Section */}
        <div className="bg-indigo-50 dark:bg-indigo-900/10 p-4 rounded-2xl border border-indigo-100 dark:border-indigo-900/30">
            <h4 className="font-bold text-indigo-600 mb-3 flex items-center gap-2">
                <Activity size={16} /> {t('super_admin.plans.ai_settings') || 'إعدادات الذكاء الاصطناعي'}
            </h4>
            <div className="space-y-3">
                <div className="flex items-center justify-between">
                    <label htmlFor={`edit_ai_enabled_${plan.id}`} className="text-sm font-bold text-slate-600 dark:text-slate-300">
                        {t('super_admin.plans.ai_helper_label') || 'المساعد الذكي (AI)'}
                    </label>
                    <input
                        id={`edit_ai_enabled_${plan.id}`}
                        type="checkbox"
                        checked={editedPlanData.is_ai_enabled ?? plan.is_ai_enabled ?? false}
                        onChange={(e) => setEditedPlanData(prev => ({ ...prev, is_ai_enabled: e.target.checked }))}
                        className="w-5 h-5 accent-indigo-600 rounded-lg cursor-pointer"
                    />
                </div>
                <div>
                    <label htmlFor={`edit_ai_limit_${plan.id}`} className="block text-xs font-bold text-slate-500 mb-1">
                        {t('super_admin.plans.ai_daily_limit') || 'الحد اليومي لطلبات الذكاء الاصطناعي'} (0 = {t('super_admin.plans.ai_disabled') || 'معطّل'})
                    </label>
                    <input
                        id={`edit_ai_limit_${plan.id}`}
                        type="number"
                        min="0"
                        value={editedPlanData.ai_daily_limit ?? plan.ai_daily_limit ?? 0}
                        onChange={(e) => setEditedPlanData(prev => ({ ...prev, ai_daily_limit: e.target.value === '' ? 0 : parseInt(e.target.value, 10) }))}
                        className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-indigo-500 outline-none font-bold text-sm"
                    />
                </div>
            </div>
            <div className="flex items-center justify-between pt-2 border-t border-indigo-100 dark:border-indigo-900/30 mt-2">
                <label htmlFor={`edit_default_plan_${plan.id}`} className="text-sm font-bold text-slate-600 dark:text-slate-300">
                    {t('super_admin.plans.default_plan_label') || 'الخطة الافتراضية للعيادات الجديدة'}
                </label>
                <input
                    id={`edit_default_plan_${plan.id}`}
                    type="checkbox"
                    checked={editedPlanData.is_default ?? plan.is_default ?? false}
                    onChange={(e) => setEditedPlanData(prev => ({ ...prev, is_default: e.target.checked }))}
                    className="w-5 h-5 accent-indigo-600 rounded-lg cursor-pointer"
                />
            </div>
        </div>

        <div className="flex gap-3 pt-2">
            <button
                type="button"
                onClick={() => onSavePlanClicked(plan)}
                className="flex-1 bg-emerald-500 hover:bg-emerald-600 text-white py-2.5 rounded-xl font-bold flex items-center justify-center gap-2 shadow-lg shadow-emerald-500/20 transition-all"
            >
                <Save size={18} /> {t('super_admin.plans.save_changes') || 'حفظ التعديلات'}
            </button>
            <button
                type="button"
                onClick={onCancel}
                className="px-4 bg-slate-200 hover:bg-slate-300 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-600 dark:text-slate-300 rounded-xl font-bold transition-all"
            >
                <X size={18} />
            </button>
        </div>
    </div>
);

export default PlanEditFormCard;
