/**
 * T030 — shared, gated launcher used by the patient chart and appointment
 * context. It never renders a panel: it only opens the single Layout-owned
 * panel and hands it the element that must receive focus on close.
 */
import { useRef } from 'react';
import { Bot } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useTenantStore } from '@/store/tenant.store';
import { useAssistantOwnerKey, useAssistantPanelStore } from './assistantPanel.store';

export default function AssistantLauncherButton({ context, label, className = '', testId }) {
    const { t } = useTranslation();
    const features = useTenantStore((state) => state.features);
    const isAllowed = !!features?.AI_ASSISTANT;
    const ownerKey = useAssistantOwnerKey();
    const openPanel = useAssistantPanelStore((state) => state.open);
    const buttonRef = useRef(null);

    if (!isAllowed) return null;

    return (
        <button
            ref={buttonRef}
            type="button"
            data-testid={testId}
            aria-label={label || t('ai_chat.open_context', 'Open assistant for this context')}
            onClick={() => openPanel({ context, ownerKey, returnFocus: buttonRef })}
            className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-control border border-border bg-surface-subtle px-3 py-2 text-sm font-medium text-text-primary transition-colors duration-fast hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 ${className}`}
        >
            <Bot size={16} className="shrink-0" aria-hidden="true" />
            <span>{label || t('ai_chat.assist_here', 'Assistant')}</span>
        </button>
    );
}
