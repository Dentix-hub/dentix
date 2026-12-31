import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { I18nextProvider, initReactI18next } from 'react-i18next';
import i18next from 'i18next';
import { api } from '@/api';
import en from '@/locales/en/translation.json';
import ar from '@/locales/ar/translation.json';
import IntegrationDiagnostics from './IntegrationDiagnostics';

vi.mock('@/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }));

const endpoint = '/api/v1/admin/system/diagnostics/2';
const clinics = [{ id: 2, name: 'East' }, { id: 3, name: 'West' }];
const report = {
    tenant_id: 2, drive: { connection: { ready: true } }, ai: { provider_key: { ready: true } }, errors: [],
};
const at = '2026-12-30T00:00:00Z';

async function open(lang = 'en') {
    const i18n = i18next.createInstance();
    await i18n.use(initReactI18next).init({ lng: lang, resources: { en: { translation: en }, ar: { translation: ar } } });
    render(<I18nextProvider i18n={i18n}><QueryClientProvider client={new QueryClient()}>
        <IntegrationDiagnostics tenants={clinics} />
    </QueryClientProvider></I18nextProvider>);
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
}

describe('Super admin diagnostics', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        api.get.mockResolvedValue({ data: report });
    });

    it('never sends automatically, displays the real result and forgets it on clinic change', async () => {
        api.post.mockResolvedValue({ data: { ok: true, reason: 'ok', at } });
        await open();
        const test = await screen.findByText('Send test message');
        expect(api.post).not.toHaveBeenCalled();
        fireEvent.click(test);
        expect(await screen.findByText(/Provider returned the expected reply/)).toBeInTheDocument();
        expect(api.post).toHaveBeenCalledExactlyOnceWith(endpoint + '/ai');
        api.get.mockResolvedValue({ data: { ...report, tenant_id: 3 } });
        fireEvent.change(screen.getByRole('combobox'), { target: { value: '3' } });
        await screen.findByText('Checks for clinic #3');
        expect(screen.queryByText(/Provider returned/)).not.toBeInTheDocument();
    });

    it('translates errors and blocks tests with missing requirements in Arabic', async () => {
        api.get.mockResolvedValue({ data: { ...report,
            drive: { installation: { ready: false, reason: 'installation_missing' } },
            ai: { provider_profile_integrity: { ready: false, reason: 'provider_profile_expired' } },
            errors: [{ service: 'drive', reason: 'oauth_exchange', at }],
        } });
        await open('ar');
        expect(await screen.findByText(/DENTIX_INSTALLATION_ID/)).toBeInTheDocument();
        expect(screen.getByText(/انتهت صلاحية ملف المزوّد/)).toBeInTheDocument();
        expect(screen.getByText(/فشل تبادل رمز/)).toBeInTheDocument();
        expect(screen.getByText('إرسال رسالة اختبار')).toBeDisabled();
        expect(screen.getByText('اختبار اتصال Drive')).toBeDisabled();
    });

    it('does not retry or display transport details', async () => {
        api.post.mockRejectedValue(new Error('SECRET'));
        await open();
        fireEvent.click(await screen.findByText('Test Drive connection'));
        expect(await screen.findByText(/Could not confirm/)).toBeInTheDocument();
        expect(api.post).toHaveBeenCalledExactlyOnceWith(endpoint + '/drive');
        expect(screen.queryByText(/SECRET/)).not.toBeInTheDocument();
    });

    it('does not show a late probe result on another clinic', async () => {
        let finish;
        api.post.mockReturnValue(new Promise(resolve => { finish = resolve; }));
        await open();
        fireEvent.click(await screen.findByText('Send test message'));
        await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
        expect(screen.getByText('Refresh settings')).toBeDisabled();
        api.get.mockResolvedValue({ data: { ...report, tenant_id: 3 } });
        fireEvent.change(screen.getByRole('combobox'), { target: { value: '3' } });
        await screen.findByText('Checks for clinic #3');
        finish({ data: { ok: true, reason: 'ok', at } });
        await screen.findByText('Send test message');
        expect(screen.queryByText(/Provider returned/)).not.toBeInTheDocument();
    });

    it('discards a report for the wrong clinic', async () => {
        api.get.mockResolvedValue({ data: { ...report, tenant_id: 3 } });
        await open();
        await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Could not load'));
        expect(screen.queryByText('Test Drive connection')).not.toBeInTheDocument();
    });
});
