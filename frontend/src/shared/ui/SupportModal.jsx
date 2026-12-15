import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Send, Smartphone, AlertCircle, CheckCircle2 } from 'lucide-react';
import { submitFeedback } from '@/api';
import DentixDialog from './DentixDialog';
import Input from './Input';
import Button from './Button';

export default function SupportModal({ isOpen, onClose }) {
    const { t, i18n } = useTranslation();
    const isRtl = Boolean(i18n?.language?.startsWith('ar'));
    const messageId = useId();
    const [loading, setLoading] = useState(false);
    const [success, setSuccess] = useState(false);
    const [form, setForm] = useState({ subject: '', message: '', priority: 'normal' });
    const [error, setError] = useState('');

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
                onClose?.();
            }, 3000);
        } catch {
            setError(t('static.support.error_send', 'فشل إرسال الرسالة، يرجى المحاولة لاحقاً.'));
        } finally {
            setLoading(false);
        }
    };

    return (
        <DentixDialog
            open={Boolean(isOpen)}
            onOpenChange={(nextOpen) => {
                if (!nextOpen) onClose?.();
            }}
            title={t('static.support.contact_direct', 'تواصل معنا')}
            size="2xl"
            closeLabel={t('common.close', 'إغلاق')}
        >
            <div dir={isRtl ? 'rtl' : 'ltr'} className="space-y-5">
                {success ? (
                    <div className="py-10 text-center space-y-3">
                        <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300">
                            <CheckCircle2 size={28} aria-hidden="true" />
                        </div>
                        <h3 className="text-lg font-bold text-text-primary">
                            {t('static.support.success_title', 'تم الإرسال بنجاح!')}
                        </h3>
                        <p className="text-sm text-text-secondary">
                            {t('static.support.success_msg', 'شكراً لتواصلك معنا. سنقوم بمراجعة طلبك والرد عليك قريباً.')}
                        </p>
                    </div>
                ) : (
                    <form onSubmit={handleSubmit} className="space-y-5">
                        {error && (
                            <div
                                role="alert"
                                className="flex items-center gap-2.5 rounded-card border border-red-200 bg-red-50 p-3.5 text-sm font-medium text-red-900 dark:border-red-800 dark:bg-red-950/40 dark:text-red-200"
                            >
                                <AlertCircle size={18} className="shrink-0" aria-hidden="true" />
                                <span>{error}</span>
                            </div>
                        )}

                        <Input
                            label={t('static.support.subject', 'الموضوع')}
                            type="text"
                            required
                            value={form.subject}
                            onChange={(e) => setForm({ ...form, subject: e.target.value })}
                            placeholder={t('static.support.subject_placeholder', 'مثلاً: مشكلة في الحجوزات')}
                        />

                        <div className="space-y-1.5">
                            <label htmlFor={messageId} className="block text-type-label text-text-secondary">
                                {t('static.support.message', 'تفاصيل المشكلة')}
                                <span className="ms-1 text-danger" aria-hidden="true">*</span>
                            </label>
                            <textarea
                                id={messageId}
                                required
                                rows={6}
                                value={form.message}
                                onChange={(e) => setForm({ ...form, message: e.target.value })}
                                className="w-full rounded-control border border-border bg-input px-3 py-2.5 text-sm text-text-primary outline-none transition-colors duration-fast placeholder:text-text-muted hover:border-border-strong focus:border-focus focus:ring-1 focus:ring-focus"
                                placeholder={t('static.support.message_placeholder', 'اشرح لنا المشكلة بالتفصيل...')}
                            />
                        </div>

                        <div className="flex flex-col gap-3 pt-1 sm:flex-row">
                            <Button
                                type="submit"
                                variant="primary"
                                isLoading={loading}
                                icon={Send}
                                className="w-full sm:flex-1"
                            >
                                {t('static.support.submit', 'إرسال التذكرة')}
                            </Button>

                            <a
                                href="https://wa.me/201201301415"
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex min-h-11 items-center justify-center gap-2 rounded-control border border-border bg-surface-subtle px-5 py-2.5 text-sm font-bold text-text-primary transition-colors duration-fast hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
                            >
                                <Smartphone size={16} aria-hidden="true" />
                                {t('static.support.whatsapp', 'واتساب')}
                            </a>
                        </div>
                    </form>
                )}
            </div>
        </DentixDialog>
    );
}

