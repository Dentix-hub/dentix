import { useState } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { useNavigate, Link, useSearchParams, useLocation } from 'react-router-dom';
import { useAuth } from '../auth/useAuth';
import { resolvePostLoginPath } from '@/auth/postLoginRedirect';
import { isRunningAsPWA } from '@/utils/pwa';
import AuthLayout from '@/components/auth/AuthLayout';
import { Sun, Moon, Globe, Loader2, Eye, EyeOff } from 'lucide-react';

export default function Login({ isDarkMode, toggleDarkMode }) {
    const { t, i18n } = useTranslation();
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [rememberMe, setRememberMe] = useState(() => isRunningAsPWA());
    const [showPassword, setShowPassword] = useState(false);
    const [error, setError] = useState('');
    const [isSubmitting, setIsSubmitting] = useState(false);
    const navigate = useNavigate();
    const location = useLocation();
    const [searchParams] = useSearchParams();
    const { login, verify2FA } = useAuth();
    const [show2FA, setShow2FA] = useState(false);
    const [twoFACode, setTwoFACode] = useState('');
    const [tempToken, setTempToken] = useState('');
    const reason = searchParams.get('reason');
    const registrationSuccessMessage = typeof location.state?.message === 'string' ? location.state.message : '';
    const postLoginDestination = (role) => resolvePostLoginPath(role, location.state?.from);
    const activeLang = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(activeLang).toLowerCase().startsWith('ar');
    const sessionNoticeMessage = reason === 'session_mismatch'
        ? t('auth.login.errors.session_mismatch')
        : reason === 'session_expired'
        ? t('auth.login.errors.session_expired', 'انتهت صلاحية الجلسة. يرجى تسجيل الدخول مرة أخرى.')
        : '';

    const handleLogin = async (e) => {
        e.preventDefault();
        if (isSubmitting) return;
        setIsSubmitting(true);
        setError('');
        try {
            const data = await login(username.trim(), password, rememberMe);

            if (data.user_status === '2fa_required') {
                setTempToken(data.access_token);
                setShow2FA(true);
                setIsSubmitting(false);
                return;
            }

            navigate(postLoginDestination(data.role), { replace: true });
        } catch (err) {
            logger.error("Login Error:", err);
            setError(err.response?.data?.detail || t('auth.login.errors.server'));
        } finally {
            setIsSubmitting(false);
        }
    };

    const handleVerify2FA = async (e) => {
        e.preventDefault();
        if (isSubmitting) return;
        setIsSubmitting(true);
        setError('');
        try {
            const data = await verify2FA(twoFACode, tempToken);
            navigate(postLoginDestination(data.role), { replace: true });
        } catch (err) {
            setError(err.response?.data?.detail || 'رمز التحقق غير صحيح');
        } finally {
            setIsSubmitting(false);
        }
    };

    const iconControlClass = 'inline-flex h-10 w-10 items-center justify-center rounded-control border border-border bg-surface-subtle text-text-secondary transition-colors duration-fast hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface';

    return (
        <AuthLayout
            logoAlt="DENTIX Logo"
            topStart={
                <button
                    type="button"
                    onClick={() => i18n.changeLanguage(isArabic ? 'en' : 'ar')}
                    className={iconControlClass}
                    title={isArabic ? 'Switch to English' : 'تغيير للعربية'}
                    aria-label={isArabic ? 'Switch to English' : 'تغيير للعربية'}
                >
                    <Globe size={18} aria-hidden="true" />
                </button>
            }
            topEnd={
                <button
                    type="button"
                    onClick={toggleDarkMode}
                    className={iconControlClass}
                    aria-label={t('auth.login.dark_mode')}
                    aria-pressed={isDarkMode}
                >
                    {isDarkMode ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
                </button>
            }
            footer={
                <div className="flex flex-col gap-2 text-center">
                    <div className="flex flex-wrap justify-center gap-3 text-xs font-medium text-text-secondary">
                        <a href={isArabic ? '/ar' : '/en'} className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-300 transition-colors rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface">{t('auth.login.about')}</a>
                        <span className="text-text-muted" aria-hidden="true">•</span>
                        <a href={isArabic ? '/en' : '/ar'} className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-300 transition-colors rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface" aria-label="Switch marketing language">
                            {isArabic ? 'English' : 'عربي'}
                        </a>
                        <span className="text-text-muted" aria-hidden="true">•</span>
                        <a href={i18n?.language === 'en' ? '/en/terms' : '/ar/terms'} className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-300 transition-colors rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface">{t('auth.login.terms')}</a>
                        <span className="text-text-muted" aria-hidden="true">•</span>
                        <a href={i18n?.language === 'en' ? '/en/privacy' : '/ar/privacy'} className="text-text-secondary hover:text-primary-700 dark:hover:text-primary-300 transition-colors rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface">{t('auth.login.privacy')}</a>
                    </div>
                    <p className="text-xs text-text-muted">
                        {t('auth.login.copyright')}
                    </p>
                </div>
            }
        >
            {(error || sessionNoticeMessage) && (
                <div className="mb-5 rounded-control border border-red-200 bg-red-50 px-3.5 py-3 text-start text-sm font-medium text-red-700 dark:border-red-800 dark:bg-red-950/60 dark:text-red-200" role="alert">
                    {error || sessionNoticeMessage}
                </div>
            )}
            {registrationSuccessMessage && !error && !sessionNoticeMessage && (
                <div className="mb-5 rounded-control border border-emerald-200 bg-emerald-50 px-3.5 py-3 text-start text-sm font-medium text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200" role="status">
                    {registrationSuccessMessage}
                </div>
            )}

            {!show2FA ? (
                <form onSubmit={handleLogin} className="space-y-4">
                    <div className="space-y-1.5 text-start">
                        <label
                            htmlFor="login-username"
                            className="block text-sm font-medium text-text-primary"
                        >
                            {t('auth.login.username')}
                        </label>
                        <input
                            id="login-username"
                            type="text"
                            name="username"
                            autoComplete="username"
                            dir="auto"
                            placeholder={t('auth.login.username')}
                            className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 text-sm text-start text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary-700 focus:ring-2 focus:ring-primary-700/25 dark:focus:border-primary-400 dark:focus:ring-primary-400/25"
                            value={username}
                            onChange={(e) => setUsername(e.target.value)}
                            required
                        />
                    </div>
                    <div className="space-y-1.5 text-start">
                        <label
                            htmlFor="login-password"
                            className="block text-sm font-medium text-text-primary"
                        >
                            {t('auth.login.password')}
                        </label>
                        <div className="flex items-center rounded-control border border-border bg-input text-text-primary transition-colors focus-within:border-primary-700 focus-within:ring-2 focus-within:ring-primary-700/25 dark:focus-within:border-primary-400 dark:focus-within:ring-primary-400/25">
                            <input
                                id="login-password"
                                type={showPassword ? "text" : "password"}
                                name="password"
                                autoComplete="current-password"
                                dir="auto"
                                placeholder={t('auth.login.password')}
                                className="min-w-0 flex-1 rounded-control border-0 bg-transparent px-3.5 py-2.5 text-sm text-start text-text-primary placeholder:text-text-muted outline-none focus-visible:ring-0 focus-visible:ring-offset-0 [&::-ms-reveal]:hidden"
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                required
                            />
                            <button
                                type="button"
                                aria-label={t(showPassword ? 'auth.hide_password' : 'auth.show_password')}
                                aria-pressed={showPassword}
                                onClick={() => setShowPassword(!showPassword)}
                                className="me-1 flex h-9 w-9 shrink-0 items-center justify-center rounded-control text-text-secondary hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400"
                            >
                                {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
                            </button>
                        </div>
                    </div>
                    <div className="flex items-center justify-between gap-2 pt-0.5">
                        <label className="flex min-h-10 cursor-pointer items-center gap-2.5 text-sm text-text-primary">
                            <input
                                type="checkbox"
                                name="remember_me"
                                className="h-4 w-4 shrink-0 cursor-pointer rounded accent-primary-700 dark:accent-primary-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
                                checked={rememberMe}
                                onChange={(e) => setRememberMe(e.target.checked)}
                            />
                            {t('auth.login.remember_me')}
                        </label>
                        <Link
                            to="/forgot-password"
                            className="rounded text-sm font-semibold text-primary-700 hover:text-primary-800 hover:underline dark:text-primary-300 dark:hover:text-primary-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
                        >
                            {t('auth.login.forgot_password')}
                        </Link>
                    </div>
                    <button
                        type="submit"
                        disabled={isSubmitting}
                        className="flex w-full items-center justify-center gap-2 rounded-control bg-primary-700 py-2.5 text-sm font-semibold text-white transition-colors duration-fast hover:bg-primary-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:cursor-not-allowed disabled:opacity-60"
                    >
                        {isSubmitting && <Loader2 size={18} className="animate-spin" aria-hidden="true" />}
                        {t('auth.login.submit')}
                    </button>
                    <div className="pt-1 text-center">
                        <span className="me-2 text-sm text-text-secondary">
                            {isArabic ? 'لا تملك حساب عيادة؟' : "Don't have a clinic account?"}
                        </span>
                        <Link
                            to="/register"
                            className="rounded text-sm font-semibold text-primary-700 hover:text-primary-800 hover:underline dark:text-primary-300 dark:hover:text-primary-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
                        >
                            {t('auth.login.register_new')}
                        </Link>
                    </div>
                </form>
            ) : (
                <form onSubmit={handleVerify2FA} className="space-y-4">
                    <div className="rounded-control border border-primary/20 bg-primary/5 p-3.5 text-center">
                        <label
                            htmlFor="login-2fa-code"
                            className="block text-sm font-medium text-text-primary"
                        >
                            {isArabic
                                ? 'تم تفعيل التحقق بخطوتين. يرجى إدخال الرمز من تطبيق المصادقة.'
                                : 'Two-factor authentication is enabled. Please enter the code from your authenticator app.'}
                        </label>
                    </div>
                    <div>
                        <input
                            id="login-2fa-code"
                            type="text"
                            inputMode="numeric"
                            maxLength="6"
                            placeholder="000000"
                            className="w-full rounded-control border border-border bg-input px-4 py-3.5 text-center font-mono text-2xl font-bold tracking-[0.6em] tabular-nums text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary-700 focus:ring-2 focus:ring-primary-700/25 dark:focus:border-primary-400 dark:focus:ring-primary-400/25"
                            value={twoFACode}
                            onChange={(e) => setTwoFACode(e.target.value.replace(/\D/g, ''))}
                            required
                            autoFocus
                        />
                    </div>
                    <button
                        type="submit"
                        disabled={isSubmitting || twoFACode.length < 6}
                        className="flex w-full items-center justify-center gap-2 rounded-control bg-emerald-700 py-2.5 text-sm font-semibold text-white transition-colors duration-fast hover:bg-emerald-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-700 dark:focus-visible:ring-emerald-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:cursor-not-allowed disabled:opacity-60"
                    >
                        {isSubmitting && <Loader2 size={18} className="animate-spin" aria-hidden="true" />}
                        {isArabic ? 'تأكيد الرمز' : 'Verify Code'}
                    </button>
                    <button
                        type="button"
                        onClick={() => setShow2FA(false)}
                        className="w-full rounded-control py-2 text-sm font-medium text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 dark:focus-visible:ring-primary-400 focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
                    >
                        {isArabic ? 'العودة لتسجيل الدخول' : 'Back to Login'}
                    </button>
                </form>
            )}
        </AuthLayout>
    );
}
