import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import PrescriptionModal from './PrescriptionModal';
import * as api from '@/api';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

vi.mock('@/api', () => ({
    getSavedMedications: vi.fn(),
    evaluateMedicalAlerts: vi.fn(),
    confirmMedicalAlert: vi.fn(),
}));

describe('PrescriptionModal live medical alert evaluation', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.clearAllMocks();
        api.getSavedMedications.mockResolvedValue({ data: [] });
        api.evaluateMedicalAlerts.mockImplementation(async (payload) => {
            if (payload.drug_names?.some((n) => n.includes('بروفين'))) {
                return {
                    data: {
                        enabled: true,
                        alerts: [
                            {
                                alert_key: 'pregnancy_restricted_drug',
                                severity: 'CONFIRM',
                                procedure_ref: 'rx:nsaids',
                                title_key: 'medical_alerts.rules.pregnancy_restricted_drug.title',
                                message_key: 'medical_alerts.rules.pregnancy_restricted_drug.message',
                                matched_drug_classes: ['nsaids'],
                            },
                        ],
                    },
                };
            }
            return {
                data: {
                    enabled: true,
                    alerts: [
                        {
                            alert_key: 'pregnancy_rx_review',
                            severity: 'BANNER',
                            procedure_ref: 'rx:pregnancy_review',
                            title_key: 'medical_alerts.rules.pregnancy_rx_review.title',
                            message_key: 'medical_alerts.rules.pregnancy_rx_review.message',
                        },
                    ],
                },
            };
        });
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it('debounces live evaluation when typing a restricted drug for a pregnant patient before Print', async () => {
        render(
            <PrescriptionModal
                isOpen
                onClose={vi.fn()}
                onPrint={vi.fn()}
                patient={{
                    id: 765,
                    name: 'Test Patient',
                    medical_alert: { has_alert: true, kinds: ['pregnancy'] },
                }}
            />
        );

        await act(async () => {
            await Promise.resolve();
        });

        expect(api.evaluateMedicalAlerts).toHaveBeenCalledWith({
            patient_id: 765,
            context: 'prescription',
            drug_names: [],
        });

        const drugInput = screen.getByLabelText('الدواء');
        fireEvent.change(drugInput, { target: { value: 'بروفين 600' } });

        await act(async () => {
            vi.advanceTimersByTime(350);
            await Promise.resolve();
        });

        expect(api.evaluateMedicalAlerts).toHaveBeenLastCalledWith({
            patient_id: 765,
            context: 'prescription',
            drug_names: ['بروفين 600'],
        });
        expect(screen.getByTestId('medical-alert-safety-banner')).toBeInTheDocument();
        expect(screen.getAllByText('pregnancy_restricted_drug').length).toBeGreaterThanOrEqual(1);
        expect(screen.getByText('يتطلب تأكيداً قبل الحفظ')).toBeInTheDocument();
    });
});
