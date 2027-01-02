import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { ArrowLeft, MapPin, Phone, Printer, X } from 'lucide-react';
import './printDocument.css';

export function PrintDocument({ children, kind, isRtl, reviewNotice }) {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const popup = Boolean(window.opener);
    const autoPrint = !reviewNotice;
    useEffect(() => {
        if (!autoPrint) return;
        let cancelled = false;
        // Allow layout to request the bundled fonts before opening the dialog.
        const frame = requestAnimationFrame(async () => {
            await document.fonts?.ready;
            if (!cancelled) window.print();
        });
        return () => {
            cancelled = true;
            cancelAnimationFrame(frame);
        };
    }, [autoPrint]);

    return (
        <main className={`print-light-surface dark:text-slate-900 print-preview print-${kind}`} dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="print-toolbar">
                <button type="button" onClick={() => popup ? window.close() : navigate(-1)}>
                    {popup ? <X size={17} /> : <ArrowLeft size={17} className="rtl:rotate-180" />}
                    {t(popup ? 'print_rx.close_window' : 'print_rx.back_to_patient')}
                </button>
                <button type="button" onClick={() => window.print()}>
                    <Printer size={17} /> {t(autoPrint ? 'print_rx.reprint' : 'print_rx.manual_print')}
                </button>
            </div>
            {reviewNotice && <div role="alert" className="print-review">{reviewNotice}</div>}
            <article className="print-paper">{children}</article>
        </main>
    );
}

export function Letterhead({ name, subtitle, title, reference, children }) {
    return (
        <header className="doc-heading">
            <div className="doc-heading-inner">
                <div className="doc-masthead">
                    <div className="doc-identity">
                        <svg aria-hidden="true" viewBox="0 0 48 48" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round">
                            <path d="M24 7C15 3 6 6 6 17c0 6 4 9 5 15 1 5 3 11 6 11 4 0 2-16 7-16s3 16 7 16c3 0 5-6 6-11 1-6 5-9 5-15C42 6 33 3 24 7Z" />
                            <path d="M17 6c5 0 7 5 13 5M14 13c-2 2-2 5-1 7" />
                        </svg>
                        <div>
                            {name && <h1><bdi>{name}</bdi></h1>}
                            {subtitle && <p><bdi>{subtitle}</bdi></p>}
                        </div>
                    </div>
                    <div className="doc-title">
                        <h2>{title}</h2>
                        {reference}
                    </div>
                </div>
                <dl className="doc-patient">{children}</dl>
            </div>
        </header>
    );
}

export function ContactLine({ phone, address }) {
    if (!phone && !address) return null;
    return (
        <footer className="doc-contact">
            {address && <span><MapPin size={15} aria-hidden="true" /><bdi>{address}</bdi></span>}
            {phone && <span><Phone size={15} aria-hidden="true" /><bdi dir="ltr">{phone}</bdi></span>}
        </footer>
    );
}
