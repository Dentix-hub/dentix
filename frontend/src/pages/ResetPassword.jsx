import { passwordPolicyError, PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH } from '@/auth/passwordPolicy';
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useSearchParams, useNavigate } from 'react-router-dom';
import { Lock, Eye, EyeOff, CheckCircle, AlertCircle, ArrowLeft, Loader2 } from 'lucide-react';
import { verifyResetToken, resetPassword } from '../api';
import AuthLayout from '@/components/auth/AuthLayout';
import { Button } from '@/shared/ui';

export default function ResetPassword() {
    const { t } = useTranslation();
    const [searchParams] = useSearchParams();
    const navigate = useNavigate();
    const token = searchParams.get('token');
    const [password, setPassword] = useState('');
    const [confirmPassword, setConfirmPassword] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [loading, setLoading] = useState(true);
    const [submitting, setSubmitting] = useState(false);
    const [tokenValid, setTokenValid] = useState(false);
    const [success, setSuccess] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (!token) {
            setError(t('auth.reset_password.errors.invalid_link'));
            setLoading(false);
            return;
        }
        // Verify token on mount
        verifyResetToken(token)
            .then(res => {
                const payload = res.data?.data || res.data || {};
                const isValid = payload.valid === true;
                setTokenValid(isValid);
                if (!isValid) {
                    setError(res.data?.message || t('auth.reset_password.errors.invalid_link'));
                }
            })
            .catch(() => {
                setError(t('auth.reset_password.errors.verification_error'));
            })
            .finally(() => {
                setLoading(false);
            });
    }, [t, token]);

    const handleSubmit = async (e) => {
        e.preventDefault();
        if (!password) return setError(t('auth.reset_password.errors.password_required'));
        const policyError = passwordPolicyError(password);
        if (policyError) return setError(t(`auth.reset_password.errors.${policyError}`));
        if (password !== confirmPassword) return setError(t('auth.reset_password.errors.password_mismatch'));
        setSubmitting(true);
        setError('');
        try {
            await resetPassword(token, password);
            setSuccess(true);
            setTimeout(() => navigate('/login'), 3000);
        } catch (err) {
            setError(err.response?.data?.detail || t('auth.forgot_password.errors.generic'));
        } finally {
            setSubmitting(false);
        }
    };

    if (loading) {
        return (
            <div className="min-h-screen flex items-center justify-center bg-background">
                <Loader2 size={28} className="animate-spin text-primary" aria-hidden="true" />
            </div>
        );
    }

    return (
        <AuthLayout
            footer={
                <div className="text-center">
                    <Link
                        to="/login"
                        className="inline-flex items-center gap-1.5 text-sm font-medium text-primary-700 hover:underline dark:text-primary-300"
                    >
                        <ArrowLeft size={16} aria-hidden="true" />
                        {t('auth.forgot_password.back_to_login')}
                    </Link>
                </div>
            }
        >
            {success ? (
                <div className="text-center">
                    <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-card bg-emerald-50 text-emerald-600 dark:bg-emerald-950/40 dark:text-emerald-400">
                        <CheckCircle size={24} aria-hidden="true" />
                    </div>
                    <h2 className="text-xl font-bold text-text-primary">
                        {t('auth.reset_password.success_title')}
                    </h2>
                    <p className="mt-1.5 text-sm text-text-secondary">
                        {t('auth.reset_password.success_msg')}
                    </p>
                </div>
            ) : !tokenValid ? (
                <div className="text-center">
                    <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-card bg-red-50 text-red-600 dark:bg-red-950/40 dark:text-red-400">
                        <AlertCircle size={24} aria-hidden="true" />
                    </div>
                    <h2 className="text-xl font-bold text-text-primary">
                        {t('auth.reset_password.invalid_link_title')}
                    </h2>
                    <p className="mt-1.5 mb-4 text-sm text-text-secondary">{error}</p>
                    <Link
                        to="/forgot-password"
                        className="text-sm font-semibold text-primary-700 hover:underline dark:text-primary-300"
                    >
                        {t('auth.reset_password.request_new')}
                    </Link>
                </div>
            ) : (
                <>
                    <div className="mb-6 text-center">
                        <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-card bg-primary/10 text-primary">
                            <Lock size={22} aria-hidden="true" />
                        </div>
                        <h1 className="text-xl font-bold text-text-primary">
                            {t('auth.reset_password.title')}
                        </h1>
                        <p className="mt-1 text-sm text-text-secondary">
                            {t('auth.reset_password.subtitle')}
                        </p>
                    </div>
                    <form onSubmit={handleSubmit} className="space-y-4">
                        <div className="space-y-1.5">
                            <label className="block text-sm font-medium text-text-primary">
                                {t('auth.reset_password.new_password')}
                            </label>
                            <div className="relative">
                                <input
                                    type={showPassword ? "text" : "password"}
                                    value={password}
                                    onChange={(e) => setPassword(e.target.value)}
                                    minLength={PASSWORD_MIN_LENGTH}
                                    maxLength={PASSWORD_MAX_LENGTH * 2}
                                    className="w-full rounded-control border border-border bg-input py-2.5 pe-3.5 ps-12 text-sm text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                                />
                                <button
                                    type="button"
                                    aria-label={t(showPassword ? 'auth.hide_password' : 'auth.show_password')}
                                    aria-pressed={showPassword}
                                    onClick={() => setShowPassword(!showPassword)}
                                    className="absolute start-1 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-control text-text-secondary hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                                >
                                    {showPassword ? <EyeOff size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
                                </button>
                            </div>
                        </div>
                        <div className="space-y-1.5">
                            <label className="block text-sm font-medium text-text-primary">
                                {t('auth.reset_password.confirm_password')}
                            </label>
                            <input
                                type={showPassword ? "text" : "password"}
                                value={confirmPassword}
                                onChange={(e) => setConfirmPassword(e.target.value)}
                                minLength={PASSWORD_MIN_LENGTH}
                                maxLength={PASSWORD_MAX_LENGTH * 2}
                                className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 text-sm text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </div>
                        {error && (
                            <div role="alert" className="flex items-center gap-2 rounded-control border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-700 dark:border-red-800 dark:bg-red-950/60 dark:text-red-200">
                                <AlertCircle size={16} className="shrink-0" aria-hidden="true" />
                                <span>{error}</span>
                            </div>
                        )}
                        <Button
                            type="submit"
                            variant="primary"
                            isLoading={submitting}
                            className="w-full"
                        >
                            {t('auth.reset_password.submit')}
                        </Button>
                    </form>
                </>
            )}
        </AuthLayout>
    );
}
