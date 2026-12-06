import { useState } from 'react';
import logger from '@/utils/logger';
import { Edit3, Users, Activity, PlusCircle, Trash2, Sparkles } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api, createSubscriptionPlan, deleteSubscriptionPlan } from '@/api';
import { toast, ConfirmDialog } from '@/shared/ui';
import { KNOWN_PLAN_FEATURES, parseFeatures, serializeFeatures, formatBillingTerm } from './planFeatureUtils';
import PlanEditFormCard from './PlanEditFormCard';
import PlanCreateFormCard from './PlanCreateFormCard';

const sanitizeNumber = (val, fallback = 0) => {
    if (val === '' || val == null) return fallback;
    const num = Number(val);
    return isNaN(num) || !isFinite(num) ? fallback : num;
};

const sanitizeNullableInt = (val) => {
    if (val === '' || val == null) return null;
    const num = parseInt(val, 10);
    return isNaN(num) || num <= 0 ? null : num;
};

const PlansManager = ({ plans, editingPlan, setEditingPlan, editedPlanData, setEditedPlanData, handleSavePlan, onRefresh }) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [isCreating, setIsCreating] = useState(false);
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [planToDelete, setPlanToDelete] = useState(null);
    const [isDeleting, setIsDeleting] = useState(false);
    const [priceConfirmData, setPriceConfirmData] = useState(null);

    const [newPlanData, setNewPlanData] = useState({
        name: '',
        display_name_ar: '',
        price: 0,
        duration_days: 30,
        max_users: null,
        max_patients: null,
        features: '[]',
        is_ai_enabled: false,
        ai_daily_limit: 0,
        is_default: false,
    });
    const [newSelectedFeatures, setNewSelectedFeatures] = useState([]);
    const [newCustomFeatures, setNewCustomFeatures] = useState('');

    // Feature toggling for creation
    const toggleNewFeature = (key) => {
        const updated = newSelectedFeatures.includes(key)
            ? newSelectedFeatures.filter(k => k !== key)
            : [...newSelectedFeatures, key];
        setNewSelectedFeatures(updated);
        setNewPlanData(prev => ({
            ...prev,
            features: serializeFeatures(updated, newCustomFeatures)
        }));
    };

    const handleNewCustomChange = (text) => {
        setNewCustomFeatures(text);
        setNewPlanData(prev => ({
            ...prev,
            features: serializeFeatures(newSelectedFeatures, text)
        }));
    };

    const validatePlanFields = (data, isNew = false) => {
        if (isNew && !data.name?.trim()) {
            toast.error(t('super_admin.plans.error_missing_code') || 'يرجى إدخال المعرف البرمجي للخطة');
            return false;
        }
        if (!data.display_name_ar?.trim()) {
            toast.error(t('super_admin.plans.fill_required') || 'يرجى إدخال اسم الخطة بالعربية');
            return false;
        }
        const price = sanitizeNumber(data.price, -1);
        if (price < 0) {
            toast.error(t('super_admin.plans.error_invalid_price') || 'يرجى إدخال سعر صحيح (0 أو أكثر)');
            return false;
        }
        const duration = sanitizeNumber(data.duration_days, 0);
        if (duration <= 0) {
            toast.error(t('super_admin.plans.error_invalid_duration') || 'يرجى إدخال مدة أيام صحيحة أكبر من الصفر');
            return false;
        }
        if (data.max_users !== null && data.max_users !== undefined && data.max_users !== '') {
            const users = Number(data.max_users);
            if (users <= 0) {
                toast.error(t('super_admin.plans.error_invalid_users') || 'الحد الأقصى للمستخدمين يجب أن يكون 1 على الأقل');
                return false;
            }
        }
        if (data.is_ai_enabled) {
            const aiLimit = sanitizeNumber(data.ai_daily_limit, 0);
            if (aiLimit <= 0) {
                toast.error(t('super_admin.plans.error_ai_limit_required') || 'يجب تحديد حد يومي لطلبات الذكاء الاصطناعي أكبر من 0 عند تفعيل المساعد');
                return false;
            }
        } else if (!data.is_ai_enabled && sanitizeNumber(data.ai_daily_limit, 0) > 0) {
            toast.error(t('super_admin.plans.error_ai_disabled_zero') || 'الحد اليومي يجب أن يكون 0 عند تعطيل المساعد الذكي');
            return false;
        }
        return true;
    };

    const handleCreatePlan = async () => {
        if (isSubmitting) return;

        const isValid = validatePlanFields(newPlanData, true);
        if (!isValid) return;

        setIsSubmitting(true);
        try {
            const payload = {
                billing_cycle_unit: "month",
                name: newPlanData.name.trim(),
                display_name_ar: newPlanData.display_name_ar.trim(),
                price: Math.max(0, sanitizeNumber(newPlanData.price, 0)),
                duration_days: Math.max(1, parseInt(newPlanData.duration_days, 10) || 30),
                max_users: sanitizeNullableInt(newPlanData.max_users),
                max_patients: sanitizeNullableInt(newPlanData.max_patients),
                features: serializeFeatures(newSelectedFeatures, newCustomFeatures),
                is_ai_enabled: Boolean(newPlanData.is_ai_enabled),
                ai_daily_limit: Math.max(0, parseInt(newPlanData.ai_daily_limit, 10) || 0),
                is_default: Boolean(newPlanData.is_default),
            };
            await createSubscriptionPlan(payload);
            setIsCreating(false);
            setNewPlanData({
                name: '',
                display_name_ar: '',
                price: 0,
                duration_days: 30,
                max_users: null,
                max_patients: null,
                features: '[]',
                is_ai_enabled: false,
                ai_daily_limit: 0,
                is_default: false,
            });
            setNewSelectedFeatures([]);
            setNewCustomFeatures('');
            if (onRefresh) onRefresh();
            toast.success(t('super_admin.plans.create_success') || 'تم إنشاء الخطة بنجاح');
        } catch (err) {
            logger.error('Failed to create subscription plan:', err);
            const detail = err.response?.data?.detail || err.response?.data?.message || err.message;
            toast.error((t('super_admin.plans.create_fail') || 'فشل إنشاء الخطة') + ': ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)));
        } finally {
            setIsSubmitting(false);
        }
    };

    const handleConfirmDelete = async () => {
        if (!planToDelete) return;
        setIsDeleting(true);
        try {
            await deleteSubscriptionPlan(planToDelete.id);
            toast.success(t('super_admin.plans.delete_success') || 'تم حذف الخطة');
            setPlanToDelete(null);
            if (onRefresh) onRefresh();
        } catch (err) {
            logger.error('Failed to delete subscription plan:', err);
            const detail = err.response?.data?.detail || err.response?.data?.message || err.message;
            toast.error((t('super_admin.plans.delete_fail') || 'فشل حذف الخطة') + ': ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)));
        } finally {
            setIsDeleting(false);
        }
    };

    const onSavePlanClicked = async (plan) => {
        const candidate = {
            billing_cycle_unit: plan.billing_cycle_unit || "month",
            ai_features: Object.hasOwn(editedPlanData, "ai_features") ? editedPlanData.ai_features : plan.ai_features,
            expected_revision: plan.policy_revision,
            display_name_ar: editedPlanData.display_name_ar !== undefined ? editedPlanData.display_name_ar : plan.display_name_ar,
            price: editedPlanData.price !== undefined ? editedPlanData.price : plan.price,
            duration_days: editedPlanData.duration_days !== undefined ? editedPlanData.duration_days : plan.duration_days,
            max_users: editedPlanData.max_users !== undefined ? editedPlanData.max_users : plan.max_users,
            max_patients: editedPlanData.max_patients !== undefined ? editedPlanData.max_patients : plan.max_patients,
            features: editedPlanData.features !== undefined ? editedPlanData.features : plan.features,
            is_ai_enabled: editedPlanData.is_ai_enabled !== undefined ? editedPlanData.is_ai_enabled : plan.is_ai_enabled,
            ai_daily_limit: editedPlanData.ai_daily_limit !== undefined ? editedPlanData.ai_daily_limit : plan.ai_daily_limit,
            is_default: editedPlanData.is_default !== undefined ? editedPlanData.is_default : plan.is_default,
        };

        const isValid = validatePlanFields(candidate, false);
        if (!isValid) return;

        const payload = {
            ...candidate,
            expected_revision: plan.policy_revision || 1,
            reason: t('super_admin.plans.audit_reason_update') || 'تحديث الخطة بواسطة المدير العام',
            display_name_ar: candidate.display_name_ar.trim(),
            price: Math.max(0, sanitizeNumber(candidate.price, 0)),
            duration_days: Math.max(1, parseInt(candidate.duration_days, 10) || 30),
            max_users: sanitizeNullableInt(candidate.max_users),
            max_patients: sanitizeNullableInt(candidate.max_patients),
            ai_daily_limit: candidate.is_ai_enabled ? Math.max(0, parseInt(candidate.ai_daily_limit, 10) || 0) : 0,
            is_ai_enabled: Boolean(candidate.is_ai_enabled),
            is_default: Boolean(candidate.is_default),
        };

        if (handleSavePlan) {
            if (Number(payload.price) !== Number(plan.price) && api && typeof api.post === 'function') {
                try {
                    const previewRes = await api.post(`/api/v1/admin/subscriptions/plans/${plan.id}/preview`, {
                        price: payload.price,
                    });
                    const affectedCount = previewRes.data?.affected_tenants_count ?? 0;
                    setPriceConfirmData({
                        planId: plan.id,
                        payload,
                        affectedCount,
                        oldPrice: plan.price,
                        newPrice: payload.price,
                    });
                    return;
                } catch (err) {
                    logger.error('Failed to preview plan price update:', err);
                    toast.error(t('super_admin.plans.error_saving'));
                    return;
                }
            }
            handleSavePlan(plan.id, payload);
        }
    };

    return (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-8" dir={isRtl ? 'rtl' : 'ltr'}>
            {(Array.isArray(plans) ? plans : []).map(plan => {
                const isEditing = editingPlan === plan.id;
                const currentFeatures = isEditing 
                    ? parseFeatures(editedPlanData.features !== undefined ? editedPlanData.features : plan.features)
                    : parseFeatures(plan.features);

                const toggleEditFeature = (key) => {
                    const keys = currentFeatures.keys.includes(key)
                        ? currentFeatures.keys.filter(k => k !== key)
                        : [...currentFeatures.keys, key];
                    const serialized = serializeFeatures(keys, currentFeatures.custom, editedPlanData.features ?? plan.features);
                    setEditedPlanData(prev => ({ ...prev, features: serialized }));
                };

                const handleEditCustomChange = (text) => {
                    const serialized = serializeFeatures(currentFeatures.keys, text, editedPlanData.features ?? plan.features);
                    setEditedPlanData(prev => ({ ...prev, features: serialized }));
                };

                return (
                    <div key={plan.id} className={`relative group bg-white dark:bg-slate-900 rounded-2xl p-8 border hover:border-indigo-500/50 transition-all duration-300 ${isEditing ? 'border-indigo-500 ring-4 ring-indigo-500/10 z-10 scale-105 shadow-2xl' : 'border-slate-100 dark:border-slate-800 shadow-lg'}`}>
                        {isEditing ? (
                            <PlanEditFormCard
                                plan={plan}
                                editedPlanData={editedPlanData}
                                setEditedPlanData={setEditedPlanData}
                                currentFeatures={currentFeatures}
                                toggleEditFeature={toggleEditFeature}
                                handleEditCustomChange={handleEditCustomChange}
                                onSavePlanClicked={onSavePlanClicked}
                                onCancel={() => { setEditingPlan(null); setEditedPlanData({}); }}
                                isRtl={isRtl}
                                t={t}
                            />
                        ) : (
                            <>
                                <div className={`absolute top-0 ${isRtl ? 'end-0' : 'start-0'} w-full h-[140px] bg-gradient-to-br from-indigo-500 to-teal-600 rounded-t-[2.5rem] opacity-10 group-hover:opacity-15 transition-opacity`} />
                                <div className="relative pt-4">
                                    <div className="flex justify-between items-start mb-6">
                                        <div>
                                            <div className="flex items-center gap-2">
                                                <h3 className="text-2xl font-bold text-slate-800 dark:text-white mb-2">
                                                    {isRtl ? plan.display_name_ar : (plan.display_name_en || plan.name)}
                                                </h3>
                                                {plan.is_default && (
                                                    <span className="bg-indigo-500 text-white text-[10px] px-2 py-0.5 rounded-full font-bold mb-2">{t('super_admin.plans.default_badge') || 'افتراضية'}</span>
                                                )}
                                            </div>
                                            <div className="flex items-baseline gap-1">
                                                <span className="text-4xl font-bold text-indigo-600 dark:text-indigo-400">{plan.price}</span>
                                                <span className="text-sm font-bold text-slate-500">{t('super_admin.finance.currency') || 'ج.م'} / {formatBillingTerm(plan, isRtl)}</span>
                                            </div>
                                        </div>
                                        <div className="flex gap-2">
                                            <button
                                                type="button"
                                                onClick={() => setEditingPlan(plan.id)}
                                                className="p-3 bg-white dark:bg-slate-800 hover:bg-indigo-50 dark:hover:bg-slate-700 text-indigo-600 rounded-2xl shadow-sm border border-slate-100 dark:border-slate-700 transition-all hover:scale-110"
                                                title={t('super_admin.plans.edit_plan') || 'تعديل'}
                                                aria-label={t('super_admin.plans.edit_plan') || 'تعديل'}
                                            >
                                                <Edit3 size={20} />
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => setPlanToDelete(plan)}
                                                className="p-3 bg-white dark:bg-slate-800 hover:bg-red-50 dark:hover:bg-red-900/20 text-red-500 rounded-2xl shadow-sm border border-slate-100 dark:border-slate-700 transition-all hover:scale-110"
                                                title={t('super_admin.plans.delete_plan') || 'حذف'}
                                                aria-label={t('super_admin.plans.delete_plan') || 'حذف'}
                                            >
                                                <Trash2 size={20} />
                                            </button>
                                        </div>
                                    </div>

                                    <div className="space-y-4">
                                        <div className="flex items-center gap-3 p-3 bg-slate-50 dark:bg-slate-800/50 rounded-2xl">
                                            <div className="p-2 bg-indigo-100 dark:bg-indigo-900/40 text-indigo-600 rounded-xl">
                                                <Users size={18} />
                                            </div>
                                            <div>
                                                <p className="text-xs text-slate-500 font-bold">{t('super_admin.plans.users_label') || 'المستخدمين'}</p>
                                                <p className="font-bold text-slate-700 dark:text-slate-200">{plan.max_users ? `${plan.max_users} ${t('super_admin.users.title') || 'مستخدم'}` : (t('super_admin.plans.unlimited') || 'غير محدود')}</p>
                                            </div>
                                        </div>

                                        {/* AI Badge */}
                                        {plan.is_ai_enabled && (
                                            <div className="flex items-center gap-3 p-3 bg-indigo-50 dark:bg-indigo-900/10 rounded-2xl border border-indigo-100 dark:border-indigo-900/30">
                                                <div className="p-2 bg-indigo-100 dark:bg-indigo-900/40 text-indigo-600 rounded-xl">
                                                    <Activity size={18} />
                                                </div>
                                                <div>
                                                    <p className="text-xs text-indigo-500 font-bold flex items-center gap-1">
                                                        {t('super_admin.plans.ai_settings') || 'الذكاء الاصطناعي'} <span className="w-2 h-2 rounded-full bg-indigo-500 animate-pulse"></span>
                                                    </p>
                                                    <p className="font-bold text-indigo-700 dark:text-indigo-300">
                                                        {`${Math.max(0, Number(plan.ai_daily_limit) || 0)} ${t('super_admin.plans.requests_unit') || 'طلب / يوم'}`}
                                                    </p>
                                                </div>
                                            </div>
                                        )}

                                        {/* Features List */}
                                        <div className="pt-4 border-t border-slate-100 dark:border-slate-800 space-y-2">
                                            <div className="flex flex-wrap gap-1.5">
                                                {currentFeatures.keys.map(key => {
                                                    const feat = KNOWN_PLAN_FEATURES.find(f => f.key === key);
                                                    return (
                                                        <span key={key} className="inline-flex items-center gap-1 px-2.5 py-1 bg-indigo-50 dark:bg-indigo-900/30 text-indigo-700 dark:text-indigo-300 text-xs font-bold rounded-lg border border-indigo-100 dark:border-indigo-900/50">
                                                            <Sparkles size={12} className="text-indigo-500" />
                                                            {feat ? (isRtl ? feat.label_ar : feat.label_en) : key}
                                                        </span>
                                                    );
                                                })}
                                            </div>
                                            {currentFeatures.custom && (
                                                <p className="text-xs text-slate-500 dark:text-slate-400 bg-slate-50 dark:bg-slate-800/30 p-2.5 rounded-xl border border-dashed border-slate-200 dark:border-slate-700">
                                                    {currentFeatures.custom}
                                                </p>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            </>
                        )}
                    </div>
                );
            })}

            {/* Add New Plan Card */}
            {isCreating ? (
                <PlanCreateFormCard
                    newPlanData={newPlanData}
                    setNewPlanData={setNewPlanData}
                    newSelectedFeatures={newSelectedFeatures}
                    toggleNewFeature={toggleNewFeature}
                    newCustomFeatures={newCustomFeatures}
                    handleNewCustomChange={handleNewCustomChange}
                    isSubmitting={isSubmitting}
                    handleCreatePlan={handleCreatePlan}
                    onCancel={() => setIsCreating(false)}
                    isRtl={isRtl}
                    t={t}
                />
            ) : (
                <button 
                    type="button"
                    onClick={() => setIsCreating(true)} 
                    className="group border-3 border-dashed border-slate-200 dark:border-slate-700 rounded-2xl p-8 flex flex-col items-center justify-center gap-4 hover:border-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-900/10 transition-all min-h-[400px]"
                >
                    <div className="p-4 bg-slate-100 dark:bg-slate-800 rounded-full text-slate-500 group-hover:bg-indigo-600 group-hover:text-white transition-all duration-300">
                        <PlusCircle size={32} />
                    </div>
                    <p className="font-bold text-slate-500 group-hover:text-indigo-600 transition-colors">{t('super_admin.plans.add_plan') || 'إضافة خطة جديدة'}</p>
                </button>
            )}

            {/* Confirm Dialog for Deleting Plan */}
            <ConfirmDialog
                isOpen={Boolean(planToDelete)}
                onClose={() => setPlanToDelete(null)}
                onConfirm={handleConfirmDelete}
                title={t('super_admin.plans.delete_title') || 'إيقاف/حذف الخطة من البيع'}
                message={t('super_admin.plans.delete_confirm', { name: planToDelete ? (isRtl ? planToDelete.display_name_ar : (planToDelete.display_name_en || planToDelete.name)) : '' }) || 'هل أنت متأكد من إيقاف بيع هذه الخطة؟ ستبقى سارية للعيادات المشتركة حالياً ولن تتاح للبيع الجديد.'}
                confirmText={t('common.delete') || 'إيقاف البيع'}
                cancelText={t('common.cancel') || 'إلغاء'}
                variant="danger"
                isLoading={isDeleting}
            />

            {/* PR-11 Confirm Dialog for Plan Price Changes (Preserving Historical Receipts) */}
            <ConfirmDialog
                isOpen={Boolean(priceConfirmData)}
                onClose={() => setPriceConfirmData(null)}
                onConfirm={() => {
                    if (priceConfirmData && handleSavePlan) {
                        handleSavePlan(priceConfirmData.planId, priceConfirmData.payload);
                    }
                    setPriceConfirmData(null);
                }}
                title={t('super_admin.plans.price_change_title', 'تأكيد تعديل سعر الباقة')}
                message={
                    priceConfirmData
                        ? t('super_admin.plans.price_change_notice', {
                              count: priceConfirmData.affectedCount,
                              oldPrice: priceConfirmData.oldPrice,
                              newPrice: priceConfirmData.newPrice,
                          }) ||
                          `تعديل سعر الباقة من ${priceConfirmData.oldPrice} إلى ${priceConfirmData.newPrice} EGP سيسري على التجديدات المستقبلية لـ (${priceConfirmData.affectedCount}) عيادة مشتركة. الإيصالات المالية السابقة محفوظة قانونياً ولن يتم تعديلها بأثر رجعي.`
                        : ''
                }
                confirmText={t('common.confirm', 'تأكيد التعديل')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="warning"
            />
        </div>
    );
};

export default PlansManager;
