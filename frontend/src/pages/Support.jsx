import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import { MessageSquare, Send, Smartphone, AlertCircle, CheckCircle2, Mail, Clock } from 'lucide-react';
import { api, submitFeedback } from '../api';
import { useTranslation } from 'react-i18next';
import { Button, PageHeader } from '@/shared/ui';
export default function Support() {
    const { t, i18n } = useTranslation();
    const [loading, setLoading] = useState(false);
    const [success, setSuccess] = useState(false);
    const [form, setForm] = useState({ subject: '', message: '', priority: 'normal' });
    const [error, setError] = useState('');
    const [supportInfo, setSupportInfo] = useState({
        phone: '+20 120 130 1415',
        whatsapp: '201201301415',
        email: 'support@dentix.com',
        working_hours: '9:00 AM - 10:00 PM'
    });
    useEffect(() => {
        const fetchSettings = async () => {
            try {
                // We use the public global-settings endpoint
                const res = await api.get('/api/v1/global-settings');
                const data = res?.data?.data || res?.data;
                if (data) {
                    setSupportInfo({
                        phone: data.support_phone || '+20 120 130 1415',
                        whatsapp: data.support_whatsapp || '201201301415',
                        email: data.support_email || 'support@dentix.com',
                        working_hours: data.support_working_hours || (i18n.language?.startsWith('ar') ? '9:00 ص - 10:00 م' : '9:00 AM - 10:00 PM')
                    });
                }
            } catch (err) {
                logger.error("Failed to fetch support info", err);
            }
        };
        fetchSettings();
    }, [i18n.language]);
    const handleSubmit = async (e) => {
        e.preventDefault();
        if (!form.message) return;
        setLoading(true);
        setError('');
        try {
            await submitFeedback(form);
            setSuccess(true);
            setForm({ subject: '', message: '', priority: 'normal' });
            setTimeout(() => {
                setSuccess(false);
            }, 5000);
        } catch (err) {
            setError(t('static.support.error_send'));
        } finally {
            setLoading(false);
        }
    };
    return (
        <div className="space-y-6 pb-12">
            <PageHeader
                title={t('static.support.title')}
                subtitle={t('static.support.subtitle')}
                icon={MessageSquare}
            />
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
                {/* Contact Information Card (includes working hours as a clean divided section) */}
                <div>
                    <div className="rounded-card border border-border bg-surface p-5 sm:p-6">
                        <h3 className="mb-4 flex items-center gap-2 text-lg font-bold text-text-primary">
                            <Smartphone size={20} className="text-primary" aria-hidden="true" />
                            {t('static.support.contact_direct')}
                        </h3>
                        <div className="space-y-3">
                            <a
                                href={`https://wa.me/${supportInfo.whatsapp}`}
                                target="_blank"
                                rel="noreferrer"
                                className="flex items-center gap-3 rounded-control border border-emerald-200 bg-emerald-50/70 p-3.5 text-emerald-800 transition-colors hover:bg-emerald-100/70 dark:border-emerald-900/50 dark:bg-emerald-950/25 dark:text-emerald-300 dark:hover:bg-emerald-950/40"
                            >
                                <div className="rounded-full bg-emerald-200/80 p-2 text-emerald-700 dark:bg-emerald-900/60 dark:text-emerald-300">
                                    <MessageSquare size={18} aria-hidden="true" />
                                </div>
                                <div className="min-w-0 text-start">
                                    <p className="text-xs font-bold opacity-80">{t('static.support.whatsapp')}</p>
                                    <p className="font-mono text-base font-bold tabular-nums sm:text-lg" dir="ltr">{supportInfo.phone}</p>
                                </div>
                            </a>
                            <div className="flex items-center gap-3 rounded-control border border-border bg-surface-subtle/60 p-3.5 text-text-primary">
                                <div className="rounded-full bg-primary/10 p-2 text-primary">
                                    <Mail size={18} aria-hidden="true" />
                                </div>
                                <div className="min-w-0 flex-1 text-start">
                                    <p className="text-xs font-bold text-text-secondary">{t('static.support.email')}</p>
                                    <p className="truncate font-mono text-sm font-bold text-text-primary" dir="ltr" title={supportInfo.email}>{supportInfo.email}</p>
                                </div>
                            </div>
                        </div>

                        <div className="mt-5 border-t border-border pt-4">
                            <div className="mb-1.5 flex items-center gap-2 text-sm font-bold text-text-primary">
                                <Clock size={16} className="text-primary" aria-hidden="true" />
                                <span>{t('static.support.working_hours')}</span>
                            </div>
                            <p className="text-sm leading-relaxed text-text-secondary">
                                {t('static.support.working_hours_desc')}{' '}
                                <span dir="ltr" className="font-medium tabular-nums text-text-primary">{supportInfo.working_hours}</span>.
                            </p>
                        </div>
                    </div>
                </div>
                {/* Contact Form */}
                <div className="lg:col-span-2">
                    <div className="overflow-hidden rounded-card border border-border bg-surface p-5 sm:p-6">
                        {success ? (
                            <div className="py-12 text-center">
                                <div className="mx-auto mb-5 flex h-16 w-16 items-center justify-center rounded-full bg-emerald-100 text-emerald-600 dark:bg-emerald-950/50 dark:text-emerald-400">
                                    <CheckCircle2 size={36} aria-hidden="true" />
                                </div>
                                <h3 className="mb-2 text-xl font-bold text-text-primary sm:text-2xl">{t('static.support.success_title')}</h3>
                                <p className="text-base text-text-secondary">{t('static.support.success_msg')}</p>
                                <Button
                                    type="button"
                                    variant="secondary"
                                    onClick={() => setSuccess(false)}
                                    className="mt-6"
                                >
                                    {t('static.support.send_another')}
                                </Button>
                            </div>
                        ) : (
                            <form onSubmit={handleSubmit} className="space-y-6">
                                <div className="flex items-center gap-3 border-b border-border pb-4">
                                    <div className="rounded-control bg-primary/10 p-2.5 text-primary">
                                        <Send size={20} aria-hidden="true" />
                                    </div>
                                    <h2 className="text-xl font-bold text-text-primary">{t('static.support.send_ticket')}</h2>
                                </div>
                                {error && (
                                    <div className="flex items-center gap-3 rounded-control border border-rose-200 bg-rose-50/70 p-4 text-sm font-bold text-rose-700 dark:border-rose-900/50 dark:bg-rose-950/20 dark:text-rose-300">
                                        <AlertCircle size={18} aria-hidden="true" />
                                        {error}
                                    </div>
                                )}
                                <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
                                    <div className="sm:col-span-2">
                                        <label htmlFor="support-subject" className="mb-2 block text-sm font-bold text-text-secondary">{t('static.support.subject')}</label>
                                        <input
                                            id="support-subject"
                                            type="text"
                                            required
                                            value={form.subject}
                                            onChange={(e) => setForm({ ...form, subject: e.target.value })}
                                            className="w-full rounded-control border border-border bg-surface px-4 py-3 text-base font-bold text-text-primary placeholder:font-normal placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                                            placeholder={t('static.support.subject_placeholder')}
                                        />
                                    </div>
                                    <div className="sm:col-span-2">
                                        <label htmlFor="support-message" className="mb-2 block text-sm font-bold text-text-secondary">{t('static.support.message')}</label>
                                        <textarea
                                            id="support-message"
                                            required
                                            rows="7"
                                            value={form.message}
                                            onChange={(e) => setForm({ ...form, message: e.target.value })}
                                            className="w-full resize-none rounded-control border border-border bg-surface px-4 py-3.5 text-base font-medium text-text-primary placeholder:font-normal placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                                            placeholder={t('static.support.message_placeholder')}
                                        />
                                    </div>
                                </div>
                                <div className="flex justify-end">
                                    <Button
                                        type="submit"
                                        variant="primary"
                                        icon={Send}
                                        isLoading={loading}
                                        className="w-full justify-center md:w-auto"
                                    >
                                        {t('static.support.submit')}
                                    </Button>
                                </div>
                            </form>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}

