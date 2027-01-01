import { describe, expect, it, vi } from 'vitest';
import {
    isCommercialDenial,
    isProviderCapacityError,
    safeVisibleDetail,
    visibleAssistantErrorMessage,
} from './safeAssistantErrors';

const t = (key, options) => options?.defaultValue || key;
const tKey = (key) => key;
const err = (status, detail, extra = {}) => ({
    response: { status, data: { detail, ...extra } },
});

describe('safeVisibleDetail', () => {
    it('keeps fixed public outcomes from the legacy contract', () => {
        expect(safeVisibleDetail('Book failed with a slot conflict')).toBe('Book failed with a slot conflict');
        expect(safeVisibleDetail('تعذر حجز الموعد لوجود تعارض مع موعد آخر في نفس التوقيت.')).toContain('تعارض');
    });

    it('drops technical details and patient values', () => {
        expect(safeVisibleDetail('Traceback: File "/app/ai/service.py", line 12\nOPENAI_API_KEY=sk-x')).toBe(null);
        expect(safeVisibleDetail('patient 1001 owes 250.50 EGP, file #1234567')).toBe(null);
        expect(safeVisibleDetail('Error: connection to postgres://user:pass@db failed')).toBe(null);
        expect(safeVisibleDetail('x'.repeat(300))).toBe(null);
        expect(safeVisibleDetail('Nadia Clinic owes 125 EGP.')).toBe(null);
        expect(safeVisibleDetail(undefined)).toBe(null);
    });
});

describe('quota vs provider capacity', () => {
    it('distinguishes a clinic quota gate from temporary provider capacity', () => {
        expect(isCommercialDenial(err(403, 'Daily quota exhausted for this clinic'))).toBe(true);
        expect(isCommercialDenial(err(403, 'Patient access is no longer available'))).toBe(false);
        expect(isProviderCapacityError(err(429, 'Provider temporarily unavailable'))).toBe(false);
        expect(isProviderCapacityError(err(503, 'Connection closed'))).toBe(false);
        expect(isProviderCapacityError(err(503, 'request failed', { error_code: 'provider_capacity_unavailable' }))).toBe(true);
        expect(isProviderCapacityError(err(403, 'Daily quota exhausted'))).toBe(false);
    });

    it('shows only safe, translated outcomes to the user', () => {
        expect(visibleAssistantErrorMessage(err(429, 'provider capacity', { error: 'provider_capacity_unavailable' }), t))
            .toBe('Provider temporarily unavailable. Please try again shortly.');
        expect(visibleAssistantErrorMessage(err(403, 'Daily quota exhausted'), t))
            .toContain('Daily quota fully consumed');
        expect(visibleAssistantErrorMessage(err(409, 'Traceback: /app/x.py line 1'), t))
            .toBe('ai_chat.chat.connection_error');
        expect(visibleAssistantErrorMessage(err(409, 'Book failed with a slot conflict'), t))
            .toBe('Book failed with a slot conflict');
    });

    it('keeps quota, capacity and an uncertain acknowledgement distinct', () => {
        expect(visibleAssistantErrorMessage(err(429, 'Daily quota exhausted'), t))
            .toContain('Daily quota fully consumed');
        expect(visibleAssistantErrorMessage(err(503, 'Nadia Clinic payment for 125 EGP', {
            data: { state: 'uncertain' },
        }), t)).toBe('ai_chat.action_draft.states.uncertain');
        expect(visibleAssistantErrorMessage(err(503, 'temporarily unavailable'), tKey))
            .toBe('ai_chat.errors.service_unavailable');
    });

    it('translates privacy, provider, restore and denied outcomes explicitly', () => {
        expect(visibleAssistantErrorMessage(err(403, 'private', { error: 'ai_egress_denied' }), tKey))
            .toBe('ai_chat.errors.ai_egress_denied');
        expect(visibleAssistantErrorMessage(err(403, 'private', { error_code: 'provider_denied' }), tKey))
            .toBe('ai_chat.errors.provider_denied');
        expect(visibleAssistantErrorMessage(err(409, 'private', { error: 'ASSISTANT_RESTORE_GATE_CLOSED' }), tKey))
            .toBe('ai_chat.errors.restore_gate_closed');
        expect(visibleAssistantErrorMessage(err(403, 'private', { request_status: 'denied' }), tKey))
            .toBe('ai_chat.errors.request_denied');
        expect(visibleAssistantErrorMessage(err(503, 'Connection closed'), tKey))
            .toBe('ai_chat.errors.service_unavailable');
    });

    it('distinguishes a provider request rejection from loss of connectivity', () => {
        expect(visibleAssistantErrorMessage({ error: 'provider_http_error', message: 'private' }, tKey))
            .toBe('ai_chat.errors.provider_denied');
    });

    it('uses an injected translator without leaking technical text', () => {
        const translator = vi.fn((key) => `translated:${key}`);
        expect(visibleAssistantErrorMessage({ request_status: 'capacity_blocked', message: 'private' }, translator)).toBe('translated:ai_chat.provider_capacity_unavailable');
        expect(translator).toHaveBeenCalled();
    });
});
