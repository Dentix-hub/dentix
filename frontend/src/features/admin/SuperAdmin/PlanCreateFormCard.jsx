import { Activity, CheckSquare, PlusCircle, Square, X } from 'lucide-react';
import { KNOWN_PLAN_FEATURES } from './planFeatureUtils';

/** Creation form card for adding a new subscription plan inside PlansManager. */
const PlanCreateFormCard = ({
    newPlanData,
    setNewPlanData,
    newSelectedFeatures,
    toggleNewFeature,
    newCustomFeatures,
    handleNewCustomChange,
    isSubmitting,
    handleCreatePlan,
    onCancel,
    isRtl,
    t,
}) => (
    <div className="bg-white dark:bg-slate-900 rounded-card p-6 border-2 border-emerald-500 animate-fade-in-up">
        <div className="space-y-4">
            <div className="flex items-center gap-2 mb-4 text-emerald-600 dark:text-emerald-400 font-bold pb-3 border-b border-emerald-100 dark:border-emerald-900/30">
                <PlusCircle size={18} />
                {t('super_admin.plans.add_plan') || 'إضافة خطة جديدة'}
            </div>

            <div className="grid grid-cols-2 gap-4">
                <div>
                    <label htmlFor="new_plan_code" className="block text-xs font-bold text-slate-600 dark:text-slate-300 mb-1.5">
                        {t('super_admin.plans.plan_id_label') || 'المعرف البرمجي'}
                    </label>
                    <input
                        id="new_plan_code"
                        type="text"
                        value={newPlanData.name}
                        onChange={(e) => setNewPlanData(prev => ({ ...prev, name: e.target.value }))}
                        className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-emerald-500 outline-none font-bold text-sm"
                        placeholder="gold_plan"
                    />
                </div>
                <div>
                    <label htmlFor="new_plan_name_ar" className="block text-xs font-bold text-slate-600 dark:text-slate-300 mb-1.5">
                        {t('super_admin.plans.plan_name_label') || 'اسم الخطة (عربي)'}
                    </label>
                    <input
                        id="new_plan_name_ar"
                        type="text"
                        value={newPlanData.display_name_ar}
                        onChange={(e) => setNewPlanData(prev => ({ ...prev, display_name_ar: e.target.value }))}
                        className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-emerald-500 outline-none font-bold text-sm"
                        placeholder={isRtl ? 'الباقة الذهبية' : 'Gold Plan'}
                    />
                </div>
            </div>

            <div className="flex gap-4">
                <div className="flex-1">
                    <label htmlFor="new_plan_price" className="block text-xs font-bold text-slate-600 dark:text-slate-300 mb-1.5">
                        {t('super_admin.plans.price_label') || 'السعر'} ({t('super_admin.finance.currency') || 'ج.م'})
                    </label>
                    <input
                        id="new_plan_price"
                        type="number"
                        min="0"
                        step="any"
                        value={newPlanData.price}
                        onChange={(e) => setNewPlanData(prev => ({ ...prev, price: e.target.value === '' ? '' : parseFloat(e.target.value) }))}
                        className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 tabular-nums focus:ring-2 focus:ring-emerald-500 outline-none font-bold text-sm"
                    />
                </div>
                <div className="flex-1">
                    <p className="text-sm font-bold text-slate-800 dark:text-white">{isRtl ? 'شهر تقويمي' : 'Calendar month'}</p>
                    <p className="text-xs text-slate-500 dark:text-slate-400">{isRtl ? 'بدون مدة ثابتة بالأيام.' : 'No fixed day-count billing.'}</p>
                    <details className="mt-2 text-xs text-slate-600 dark:text-slate-300">
                        <summary className="cursor-pointer">{isRtl ? 'مدة العقد بالأيام' : 'Contract duration in days'}</summary>
                        <label htmlFor="new_plan_duration">{t('super_admin.plans.duration_label')}</label>
                        <input
                            id="new_plan_duration"
                            type="number"
                            min="1"
                            value={newPlanData.duration_days}
                            onChange={(e) => setNewPlanData(prev => ({ ...prev, duration_days: Number(e.target.value) }))}
                            className="w-full rounded-lg border border-slate-200 dark:border-slate-700 p-2 bg-white dark:bg-slate-900 tabular-nums mt-1"
                        />
                    </details>
                </div>
            </div>

            <div className="flex gap-4">
                <div className="flex-1">
                    <label htmlFor="new_plan_users" className="block text-xs font-bold text-slate-600 dark:text-slate-300 mb-1.5">
                        {t('super_admin.plans.users_label') || 'المستخدمين'}
                    </label>
                    <input
                        id="new_plan_users"
                        type="number"
                        min="1"
                        value={newPlanData.max_users || ''}
                        onChange={(e) => setNewPlanData(prev => ({ ...prev, max_users: e.target.value ? parseInt(e.target.value, 10) : null }))}
                        className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 tabular-nums focus:ring-2 focus:ring-emerald-500 outline-none font-bold text-sm placeholder-slate-400"
                        placeholder="∞"
                    />
                </div>
                <div className="flex-1">
                    <label htmlFor="new_plan_patients" className="block text-xs font-bold text-slate-600 dark:text-slate-300 mb-1.5">
                        {t('super_admin.plans.patients_label') || 'المرضى'}
                    </label>
                    <input
                        id="new_plan_patients"
                        disabled
                        title={t('super_admin.plans.patient_limit_unenforced')}
                        type="number"
                        min="1"
                        value={newPlanData.max_patients || ''}
                        onChange={(e) => setNewPlanData(prev => ({ ...prev, max_patients: e.target.value ? parseInt(e.target.value, 10) : null }))}
                        className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-200 tabular-nums outline-none font-bold text-sm placeholder-slate-400"
                        placeholder="∞"
                    />
                    <p className="text-type-caption text-text-secondary">{t('super_admin.plans.patient_limit_unenforced')}</p>
                </div>
            </div>

            {/* Feature Checklist for Creation */}
            <div className="p-4 bg-slate-50 dark:bg-slate-800/60 rounded-xl border border-slate-200 dark:border-slate-700 space-y-3">
                <label className="block text-xs font-bold text-slate-600 dark:text-slate-300">
                    {t('super_admin.plans.features_label') || 'مميزات الخطة المتاحة'}
                </label>
                <div className="grid grid-cols-1 gap-2">
                    {KNOWN_PLAN_FEATURES.map(feat => {
                        const isChecked = newSelectedFeatures.includes(feat.key);
                        const isSellable = feat.isSellable !== false;
                        return (
                            <button
                                type="button"
                                key={feat.key}
                                disabled={!isSellable}
                                onClick={() => isSellable && toggleNewFeature(feat.key)}
                                className={`w-full flex items-center justify-between gap-3 p-2 rounded-xl text-xs font-bold transition-all text-start ${
                                    !isSellable
                                        ? 'opacity-60 bg-slate-100/50 dark:bg-slate-800/40 text-slate-400 cursor-not-allowed'
                                        : isChecked
                                            ? 'bg-emerald-100/70 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-300'
                                            : 'hover:bg-slate-200/50 dark:hover:bg-slate-700/50 text-slate-600 dark:text-slate-400'
                                }`}
                            >
                                <div className="flex items-center gap-3">
                                    {isChecked ? <CheckSquare size={16} className={isSellable ? 'text-emerald-600 shrink-0' : 'text-slate-400 shrink-0'} /> : <Square size={16} className="text-slate-400 shrink-0" />}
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
                        value={newCustomFeatures}
                        onChange={(e) => handleNewCustomChange(e.target.value)}
                        placeholder={t('super_admin.plans.custom_features_placeholder') || 'مميزات إضافية مخصصة (مفصولة بفواصل)'}
                        className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 text-xs outline-none focus:ring-2 focus:ring-emerald-500"
                    />
                </div>
            </div>

            {/* AI Settings Section for New Plan */}
            <div className="bg-emerald-50 dark:bg-emerald-900/10 p-4 rounded-2xl border border-emerald-100 dark:border-emerald-900/30">
                <h4 className="font-bold text-emerald-600 mb-3 flex items-center gap-2">
                    <Activity size={16} /> {t('super_admin.plans.ai_settings') || 'إعدادات الذكاء الاصطناعي'}
                </h4>
                <div className="space-y-3">
                    <div className="flex items-center justify-between">
                        <label htmlFor="new_ai_enabled" className="text-sm font-bold text-slate-600 dark:text-slate-300">
                            {t('super_admin.plans.ai_helper_label') || 'المساعد الذكي (AI)'}
                        </label>
                        <input
                            id="new_ai_enabled"
                            type="checkbox"
                            checked={newPlanData.is_ai_enabled || false}
                            onChange={(e) => setNewPlanData(prev => ({ ...prev, is_ai_enabled: e.target.checked }))}
                            className="w-5 h-5 accent-emerald-600 rounded-lg cursor-pointer"
                        />
                    </div>
                    <div className="flex items-center justify-between">
                        <label htmlFor="new_default_plan" className="text-sm font-bold text-slate-600 dark:text-slate-300">
                            {t('super_admin.plans.default_plan_label') || 'الخطة الافتراضية للعيادات الجديدة'}
                        </label>
                        <input
                            id="new_default_plan"
                            type="checkbox"
                            checked={newPlanData.is_default || false}
                            onChange={(e) => setNewPlanData(prev => ({ ...prev, is_default: e.target.checked }))}
                            className="w-5 h-5 accent-emerald-600 rounded-lg cursor-pointer"
                        />
                    </div>
                    <div>
                        <label htmlFor="new_ai_limit" className="block text-xs font-bold text-slate-500 mb-1">
                            {t('super_admin.plans.ai_daily_limit') || 'الحد اليومي لطلبات الذكاء الاصطناعي'} (0 = {t('super_admin.plans.ai_disabled') || 'معطّل'})
                        </label>
                        <input
                            id="new_ai_limit"
                            type="number"
                            min="0"
                            value={newPlanData.ai_daily_limit || 0}
                            onChange={(e) => setNewPlanData(prev => ({ ...prev, ai_daily_limit: e.target.value === '' ? 0 : parseInt(e.target.value, 10) }))}
                            className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-800 dark:text-slate-200 focus:ring-2 focus:ring-emerald-500 outline-none font-bold text-sm"
                        />
                    </div>
                </div>
            </div>

            <div className="flex gap-3 pt-2">
                <button
                    type="button"
                    disabled={isSubmitting}
                    onClick={handleCreatePlan}
                    className="flex-1 bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-400 text-white py-2.5 rounded-xl font-bold text-sm flex items-center justify-center gap-2 transition-colors cursor-pointer"
                >
                    <PlusCircle size={18} /> {isSubmitting ? (t('common.saving') || 'جاري الإنشاء...') : (t('super_admin.plans.create_button') || 'إنشاء الخطة')}
                </button>
                <button
                    type="button"
                    disabled={isSubmitting}
                    onClick={onCancel}
                    className="px-4 bg-slate-200 hover:bg-slate-300 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-600 dark:text-slate-300 rounded-xl font-bold transition-colors cursor-pointer"
                >
                    <X size={18} />
                </button>
            </div>
        </div>
    </div>
);

export default PlanCreateFormCard;
