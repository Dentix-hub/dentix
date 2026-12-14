import { useState } from 'react';
import logger from '@/utils/logger';
import { api } from '@/api';
import { Shield, Smartphone, Check, X, Copy, AlertCircle } from 'lucide-react';
import { toast, Modal, Button } from '@/shared/ui';
import { useTranslation } from 'react-i18next';

export default function TwoFactorSetup({ isEnabled, onToggle }) {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    const [setupData, setSetupData] = useState(null);
    const [verificationCode, setVerificationCode] = useState('');
    const [loading, setLoading] = useState(false);
    const [showConfirm, setShowConfirm] = useState(false);
    const [disableConfirmOpen, setDisableConfirmOpen] = useState(false);
    const [disablePassword, setDisablePassword] = useState('');
    const [disableCode, setDisableCode] = useState('');

    const startSetup = async () => {
        setLoading(true);
        try {
            const res = await api.post('/api/v1/auth/2fa/setup');
            const data = res.data?.data || res.data;
            if (data?.secret && data?.qr_code) {
                setSetupData(data);
                setShowConfirm(true);
            } else {
                toast.error(t('super_admin.two_factor.invalid_setup_payload') || 'بيانات إعداد المصادقة غير مكتملة');
            }
        } catch (err) {
            logger.error('2FA setup failed:', err);
            toast.error(err.response?.data?.detail || t('super_admin.two_factor.setup_fail') || 'فشل بدء إعداد التحقق بخطوتين');
        } finally {
            setLoading(false);
        }
    };

    const cancelSetup = () => {
        setShowConfirm(false);
        setSetupData(null);
        setVerificationCode('');
    };

    const verifyAndEnable = async () => {
        if (!setupData?.secret) {
            toast.error(t('super_admin.two_factor.missing_secret') || 'الرمز السري غير متوفر، يرجى إعادة بدء الإعداد');
            return;
        }

        if (verificationCode.length !== 6) {
            toast.error(t('super_admin.two_factor.code_length_error') || 'يرجى إدخال الرمز المكون من 6 أرقام');
            return;
        }

        setLoading(true);
        try {
            await api.post('/api/v1/auth/2fa/verify', {
                code: verificationCode,
                secret: setupData.secret
            });
            toast.success(t('super_admin.two_factor.enable_success') || 'تم تفعيل التحقق بخطوتين بنجاح');
            setShowConfirm(false);
            setSetupData(null);
            setVerificationCode('');
            if (onToggle) onToggle(true);
        } catch (err) {
            logger.error('2FA verify failed:', err);
            toast.error(err.response?.data?.detail || t('super_admin.two_factor.invalid_code') || 'رمز التحقق غير صحيح');
        } finally {
            setLoading(false);
        }
    };

    const handleDisableClick = () => {
        setDisablePassword('');
        setDisableCode('');
        setDisableConfirmOpen(true);
    };

    const closeDisableModal = () => {
        setDisableConfirmOpen(false);
        setDisablePassword('');
        setDisableCode('');
    };

    const confirmDisable2FA = async () => {
        const trimmedPassword = disablePassword;
        const trimmedCode = disableCode.trim();
        if (!trimmedPassword && trimmedCode.length !== 6) {
            return;
        }
        setLoading(true);
        try {
            const payload = trimmedCode.length === 6
                ? { code: trimmedCode }
                : { password: trimmedPassword };
            await api.delete('/api/v1/auth/2fa/disable', { data: payload });
            toast.success(t('super_admin.two_factor.disable_success') || 'تم تعطيل التحقق بخطوتين');
            closeDisableModal();
            if (onToggle) onToggle(false);
        } catch (err) {
            logger.error('2FA disable failed:', err);
            toast.error(err.response?.data?.detail || t('super_admin.two_factor.disable_fail') || 'فشل تعطيل التحقق بخطوتين');
        } finally {
            setLoading(false);
        }
    };

    const copySecret = async () => {
        if (!setupData?.secret) return;
        try {
            if (navigator?.clipboard?.writeText) {
                await navigator.clipboard.writeText(setupData.secret);
                toast.success(t('super_admin.two_factor.secret_copied') || 'تم نسخ الرمز السري');
            } else {
                toast.error(t('super_admin.two_factor.clipboard_unsupported') || 'الحافظة غير مدعومة في متصفحك');
            }
        } catch (err) {
            logger.error('Failed to copy secret:', err);
            toast.error(t('super_admin.two_factor.clipboard_fail') || 'فشل نسخ الرمز السري');
        }
    };

    return (
        <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 p-6" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="flex items-center gap-4 mb-5">
                <div className={`p-3 rounded-xl ${isEnabled ? 'bg-emerald-50 dark:bg-emerald-950/30 text-emerald-600 dark:text-emerald-400' : 'bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400'}`}>
                    <Shield size={24} />
                </div>
                <div className="text-start">
                    <h3 className="text-lg font-bold text-slate-900 dark:text-white">
                        {t('super_admin.two_factor.title') || 'التحقق بخطوتين (2FA)'}
                    </h3>
                    <p className="text-slate-500 dark:text-slate-400 font-medium text-sm">
                        {t('super_admin.two_factor.subtitle') || 'تأمين حسابك باستخدام تطبيق Authenticator'}
                    </p>
                </div>
                <div className="ms-auto">
                    {isEnabled ? (
                        <span className="px-3 py-1 bg-emerald-600 text-white text-xs font-bold rounded-full">
                            {t('common.enabled') || 'مفعل'}
                        </span>
                    ) : (
                        <span className="px-3 py-1 bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 text-xs font-bold rounded-full">
                            {t('common.disabled') || 'غير مفعل'}
                        </span>
                    )}
                </div>
            </div>

            {!isEnabled ? (
                !showConfirm ? (
                    <div className="space-y-4">
                        <p className="text-slate-600 dark:text-slate-400 font-medium text-sm leading-relaxed">
                            {t('super_admin.two_factor.desc') || 'يضيف التحقق بخطوتين طبقة إضافية من الأمان لحسابك. عند تسجيل الدخول، ستحتاج إلى إدخال رمز من تطبيق Google Authenticator أو أي تطبيق مماثل.'}
                        </p>
                        <button 
                            type="button"
                            onClick={startSetup}
                            disabled={loading}
                            className="w-full py-2.5 px-4 bg-indigo-600 hover:bg-indigo-700 disabled:bg-slate-300 dark:disabled:bg-slate-700 text-white rounded-xl font-bold text-sm transition-colors flex items-center justify-center gap-2 cursor-pointer"
                        >
                            <Smartphone size={18} />
                            {loading ? (t('common.loading') || 'جاري التحميل...') : (t('super_admin.two_factor.start_setup') || 'إعداد التحقق بخطوتين')}
                        </button>
                    </div>
                ) : (
                    <div className="space-y-5 animate-in slide-in-from-right duration-300 text-start">
                        {setupData && (
                            <div className="flex flex-col md:flex-row gap-6 items-center">
                                {setupData.qr_code && (
                                    <div className="p-3 bg-white rounded-2xl border border-slate-200">
                                        <img 
                                            src={`data:image/png;base64,${setupData.qr_code}`} 
                                            alt="2FA QR Code" 
                                            className="w-44 h-44"
                                        />
                                    </div>
                                )}
                                <div className="flex-1 space-y-4">
                                    <div className="space-y-1">
                                        <h4 className="font-bold text-slate-900 dark:text-white">
                                            {t('super_admin.two_factor.scan_qr') || 'امسح رمز الاستجابة السريعة'}
                                        </h4>
                                        <p className="text-xs text-slate-500 dark:text-slate-400 font-medium">
                                            {t('super_admin.two_factor.scan_qr_desc') || 'استخدم تطبيق Google Authenticator لمسح الكود أعلاه'}
                                        </p>
                                    </div>
                                    
                                    {setupData.secret && (
                                        <div className="p-3.5 bg-slate-50 dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700">
                                            <p className="text-xs text-slate-500 dark:text-slate-400 font-bold mb-1">
                                                {t('super_admin.two_factor.manual_secret') || 'الرمز السري اليدوي'}
                                            </p>
                                            <div className="flex items-center justify-between gap-2">
                                                <code className="text-sm font-bold text-slate-800 dark:text-slate-200 tracking-wider select-all" dir="ltr">{setupData.secret}</code>
                                                <button 
                                                    type="button" 
                                                    onClick={copySecret} 
                                                    className="p-2 hover:bg-white dark:hover:bg-slate-700 rounded-lg text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 transition-colors cursor-pointer"
                                                    aria-label={t('common.copy') || 'نسخ'}
                                                >
                                                    <Copy size={16} />
                                                </button>
                                            </div>
                                        </div>
                                    )}
                                </div>
                            </div>
                        )}

                        <div className="space-y-1.5">
                            <label htmlFor="two_factor_verification_code" className="block text-sm font-bold text-slate-700 dark:text-slate-300">
                                {t('super_admin.two_factor.enter_code') || 'أدخل الرمز المكون من 6 أرقام للتأكيد'}
                            </label>
                            <input 
                                id="two_factor_verification_code"
                                type="text"
                                dir="ltr"
                                maxLength="6"
                                placeholder="000000"
                                value={verificationCode}
                                onChange={(e) => setVerificationCode(e.target.value.replace(/\D/g, ''))}
                                className="w-full p-3 bg-slate-50 dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 focus:border-emerald-500 outline-none text-center text-xl font-black tracking-[0.4em] tabular-nums text-slate-800 dark:text-slate-200"
                            />
                        </div>

                        <div className="flex gap-3">
                            <button 
                                type="button"
                                onClick={verifyAndEnable}
                                disabled={loading || verificationCode.length !== 6}
                                className="flex-1 py-2.5 px-4 bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-400 dark:disabled:bg-slate-700 text-white rounded-xl font-bold text-sm transition-colors flex items-center justify-center gap-2 cursor-pointer"
                            >
                                <Check size={18} />
                                {loading ? (t('common.saving') || 'جاري التفعيل...') : (t('super_admin.two_factor.activate_now') || 'تفعيل الآن')}
                            </button>
                            <button 
                                type="button"
                                onClick={cancelSetup}
                                disabled={loading}
                                className="px-4 py-2.5 bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 rounded-xl font-bold text-sm hover:bg-slate-200 dark:hover:bg-slate-700 cursor-pointer"
                            >
                                {t('common.cancel') || 'إلغاء'}
                            </button>
                        </div>
                    </div>
                )
            ) : (
                <div className="space-y-4">
                    <div className="p-4 bg-emerald-50 dark:bg-emerald-950/20 rounded-xl border border-emerald-200/70 dark:border-emerald-900/30 flex items-start gap-3">
                        <AlertCircle className="text-emerald-600 dark:text-emerald-400 mt-0.5 shrink-0" size={18} />
                        <p className="text-sm font-semibold text-emerald-800 dark:text-emerald-300 leading-relaxed text-start">
                            {t('super_admin.two_factor.enabled_desc') || 'حسابك محمي حالياً بواسطة التحقق بخطوتين. سيُطلب منك إدخال الرمز في كل مرة تقوم فيها بتسجيل الدخول من جهاز جديد.'}
                        </p>
                    </div>
                    <button 
                        type="button"
                        onClick={handleDisableClick}
                        disabled={loading}
                        className="w-full py-2.5 px-4 border border-rose-200 dark:border-rose-900/40 text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/30 rounded-xl font-bold text-sm transition-colors flex items-center justify-center gap-2 cursor-pointer"
                    >
                        <X size={18} />
                        {loading ? (t('common.loading') || 'جاري التعطيل...') : (t('super_admin.two_factor.disable_btn') || 'تعطيل التحقق بخطوتين')}
                    </button>
                </div>
            )}

            {/* Confirm Modal for Disabling 2FA (requires password or active TOTP code) */}
            <Modal
                isOpen={disableConfirmOpen}
                onClose={closeDisableModal}
                title={t('super_admin.two_factor.disable_confirm_title') || 'تأكيد تعطيل التحقق بخطوتين'}
                maxWidth="max-w-sm"
            >
                <div className="space-y-4">
                    <p className="text-type-body text-text-secondary">
                        {t('super_admin.two_factor.disable_confirm_msg') || 'هل أنت متأكد من تعطيل التحقق بخطوتين؟ هذا سيقلل من أمان حسابك.'}
                    </p>
                    <div className="space-y-2">
                        <label htmlFor="two_factor_disable_password" className="block text-xs font-bold text-text-primary">
                            {t('super_admin.two_factor.disable_password_label') || 'كلمة المرور الحالية'}
                        </label>
                        <input
                            id="two_factor_disable_password"
                            type="password"
                            autoComplete="current-password"
                            placeholder="••••••••"
                            value={disablePassword}
                            onChange={(e) => setDisablePassword(e.target.value)}
                            className="w-full p-3 bg-slate-50 dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 outline-none text-sm"
                        />
                    </div>
                    <div className="space-y-2">
                        <label htmlFor="two_factor_disable_code" className="block text-xs font-bold text-text-primary">
                            {t('super_admin.two_factor.disable_code_label') || 'أو رمز التحقق الحالي (6 أرقام)'}
                        </label>
                        <input
                            id="two_factor_disable_code"
                            type="text"
                            dir="ltr"
                            maxLength="6"
                            placeholder="000000"
                            value={disableCode}
                            onChange={(e) => setDisableCode(e.target.value.replace(/\D/g, ''))}
                            className="w-full p-3 bg-slate-50 dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 outline-none text-center font-mono tracking-widest text-sm tabular-nums text-slate-800 dark:text-slate-200"
                        />
                    </div>
                    <div className="flex justify-end gap-3 pt-2">
                        <Button variant="ghost" onClick={closeDisableModal} disabled={loading}>
                            {t('common.cancel') || 'إلغاء'}
                        </Button>
                        <Button
                            variant="danger"
                            isLoading={loading}
                            disabled={loading || (!disablePassword && disableCode.trim().length !== 6)}
                            onClick={confirmDisable2FA}
                        >
                            {t('common.confirm') || 'تأكيد'}
                        </Button>
                    </div>
                </div>
            </Modal>
        </div>
    );
}
