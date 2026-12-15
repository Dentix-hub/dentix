import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { Mail, ArrowLeft, Send, CheckCircle, AlertCircle, AlertTriangle } from 'lucide-react';
import { forgotPassword } from '../api';
import AuthLayout from '@/components/auth/AuthLayout';
import { Button } from '@/shared/ui';

export default function ForgotPassword() {
    const { t } = useTranslation();
    const [email, setEmail] = useState('');
    const [loading, setLoading] = useState(false);
    const [success, setSuccess] = useState(false);
    const [error, setError] = useState('');
    const [devToken, setDevToken] = useState(null);

    const handleSubmit = async (e) => {
        e.preventDefault();
        if (!email) return setError(t('auth.forgot_password.errors.email_required'));
        setLoading(true);
        setError('');
        try {
            const res = await forgotPassword(email);
            setSuccess(true);
            // For development - show token if SMTP not configured
            if (res.data.dev_token) {
                setDevToken(res.data.dev_token);
            }
        } catch (err) {
            setError(err.response?.data?.detail || t('auth.forgot_password.errors.generic'));
        } finally {
            setLoading(false);
        }
    };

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
            {!success ? (
                <>
                    <div className="mb-6 text-center">
                        <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-card bg-primary/10 text-primary">
                            <Mail size={22} aria-hidden="true" />
                        </div>
                        <h1 className="text-xl font-bold text-text-primary">
                            {t('auth.forgot_password.title')}
                        </h1>
                        <p className="mt-1 text-sm text-text-secondary">
                            {t('auth.forgot_password.subtitle')}
                        </p>
                    </div>
                    <form onSubmit={handleSubmit} className="space-y-4">
                        <div className="space-y-1.5">
                            <label className="block text-sm font-medium text-text-primary">
                                {t('auth.forgot_password.email')}
                            </label>
                            <input
                                type="email"
                                value={email}
                                onChange={(e) => setEmail(e.target.value)}
                                placeholder="example@email.com"
                                className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 text-left text-sm text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                                dir="ltr"
                                aria-describedby="no-email-help"
                            />
                            <p id="no-email-help" className="text-xs text-text-secondary">
                                {t('auth.forgot_password.no_email_help')}
                            </p>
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
                            isLoading={loading}
                            icon={Send}
                            className="w-full"
                        >
                            {t('auth.forgot_password.submit')}
                        </Button>
                    </form>
                </>
            ) : (
                <div className="text-center">
                    <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-card bg-emerald-50 text-emerald-600 dark:bg-emerald-950/40 dark:text-emerald-400">
                        <CheckCircle size={24} aria-hidden="true" />
                    </div>
                    <h2 className="text-xl font-bold text-text-primary">
                        {t('auth.forgot_password.success_title')}
                    </h2>
                    <p className="mt-1.5 mb-4 text-sm text-text-secondary">
                        {t('auth.forgot_password.success_msg')}
                    </p>
                    {devToken && (
                        <div className="mb-4 rounded-control border border-amber-200 bg-amber-50 p-3.5 text-left dark:border-amber-800/60 dark:bg-amber-950/30" dir="ltr">
                            <p className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-amber-800 dark:text-amber-300">
                                <AlertTriangle size={14} aria-hidden="true" />
                                <span>Development Mode (SMTP not configured)</span>
                            </p>
                            <p className="mb-1.5 text-xs text-text-secondary">Reset Link:</p>
                            <a
                                href={`/reset-password?token=${devToken}`}
                                className="break-all text-sm font-medium text-primary hover:underline"
                            >
                                /reset-password?token={devToken}
                            </a>
                        </div>
                    )}
                </div>
            )}
        </AuthLayout>
    );
}

