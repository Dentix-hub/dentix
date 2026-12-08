import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SubscriptionSettings from './SubscriptionSettings';
import * as settingsApi from '@/api/settings';

vi.mock('@/api/settings', () => ({
    getTenantEntitlements: vi.fn(),
}));

const mockLanguage = vi.hoisted(() => ({ current: 'en' }));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, opts) => {
            if (key === 'settings.subscription.seats_usage') {
                return `${opts?.used} / ${opts?.limit} active`;
            }
            if (key === 'settings.subscription.ai_quota_usage') {
                return `${opts?.remaining} / ${opts?.limit} remaining today`;
            }
            return key;
        },
        i18n: { language: mockLanguage.current },
    }),
}));

describe('<SubscriptionSettings /> (PR-16)', () => {
    const currentUser = {
        id: 1,
        tenant: {
            id: 5,
            name: 'Nile Dental Center',
            plan: 'basic',
            subscription_status: 'active',
            subscription_end_date: '2028-01-15T00:00:00Z',
        },
    };

    beforeEach(() => {
        vi.clearAllMocks();
        mockLanguage.current = 'en';
    });

    it('fetches and renders entitlements plan name, seats, AI quota, and sellable capabilities', async () => {
        settingsApi.getTenantEntitlements.mockResolvedValueOnce({
            data: {
                data: {
                    tenant_id: 5,
                    tenant_name: 'Nile Dental Center Pro',
                    plan_name: 'growth',
                    plan_display_name_en: 'Growth Plan',
                    plan_display_name_ar: 'باقة النمو',
                    effective_subscription_status: 'active',
                    subscription_end_date: '2028-01-15T00:00:00Z',
                    is_in_grace: false,
                    capacities: {
                        seats: { used: 4, limit: 10, remaining: 6, is_exhausted: false },
                        ai: { is_enabled: true, daily_limit: 50, remaining_quota: 42 },
                    },
                    capabilities: {
                        LABORATORIES: {
                            key: 'LABORATORIES',
                            display_name_en: 'Dental Labs',
                            display_name_ar: 'المعامل',
                            is_sellable: true,
                            effective_allowed: true,
                        },
                        AI_ASSISTANT: {
                            key: 'AI_ASSISTANT',
                            display_name_en: 'AI Assistant',
                            display_name_ar: 'المساعد الذكي',
                            is_sellable: true,
                            effective_allowed: false,
                        },
                        INTERNAL_FLAG: {
                            key: 'INTERNAL_FLAG',
                            display_name_en: 'Internal Only',
                            display_name_ar: 'داخلي',
                            is_sellable: false,
                            effective_allowed: true,
                        },
                    },
                },
            },
        });

        render(<SubscriptionSettings currentUser={currentUser} />);

        expect(await screen.findByText('Growth Plan')).toBeInTheDocument();
        expect(screen.getByText('Nile Dental Center Pro')).toBeInTheDocument();
        expect(screen.getByText('4 / 10 active')).toBeInTheDocument();
        expect(screen.getByText('42 / 50 remaining today')).toBeInTheDocument();
        expect(screen.getByText('Dental Labs')).toBeInTheDocument();
        expect(screen.getByText('AI Assistant')).toBeInTheDocument();
        expect(screen.queryByText('Internal Only')).not.toBeInTheDocument();
    });

    it('falls back cleanly to currentUser.tenant metadata when getTenantEntitlements rejects', async () => {
        settingsApi.getTenantEntitlements.mockRejectedValueOnce(new Error('Network down'));

        render(<SubscriptionSettings currentUser={currentUser} />);

        await waitFor(() => {
            expect(settingsApi.getTenantEntitlements).toHaveBeenCalledOnce();
        });
        expect(screen.getByText('Nile Dental Center')).toBeInTheDocument();
        expect(screen.getByText('basic')).toBeInTheDocument();
        expect(screen.queryByText('settings.subscription.capacities_title')).not.toBeInTheDocument();
    });
});
