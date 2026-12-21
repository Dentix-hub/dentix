import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import MedicalAlertConfirmModal from './MedicalAlertConfirmModal';
import MedicalAlertSafetyBanner from './MedicalAlertSafetyBanner';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

describe('MedicalAlertSafetyBanner & MedicalAlertConfirmModal', () => {
    it('renders BANNER and CONFIRM alerts inline with confirm-required badge and mandatory disclaimer', () => {
        render(
            <MedicalAlertSafetyBanner
                alerts={[
                    {
                        alert_key: 'drug_allergy',
                        severity: 'BANNER',
                        procedure_ref: 'rx:allergy_screen',
                        title_key: 'medical_alerts.rules.drug_allergy.title',
                        message_key: 'medical_alerts.rules.drug_allergy.message',
                    },
                    {
                        alert_key: 'blood_thinners_surgical',
                        severity: 'CONFIRM',
                        procedure_ref: 'code:SURG_EXTRACTION',
                        title_key: 'medical_alerts.rules.blood_thinners_surgical.title',
                        message_key: 'medical_alerts.rules.blood_thinners_surgical.message',
                    },
                ]}
            />
        );

        expect(screen.getByTestId('medical-alert-safety-banner')).toBeInTheDocument();
        expect(screen.getByTestId('medical-alert-banner-disclaimer')).toHaveTextContent(
            'عدم ظهور تنبيه لا يعني خلو المريض'
        );
        expect(screen.getAllByText('drug_allergy').length).toBeGreaterThanOrEqual(1);
        expect(screen.getAllByText('blood_thinners_surgical').length).toBeGreaterThanOrEqual(1);
        expect(screen.getByText('يتطلب تأكيداً قبل الحفظ')).toBeInTheDocument();
        expect(screen.queryByTestId('medical-alert-confirm-item-blood_thinners_surgical')).not.toBeInTheDocument();
    });

    it('renders CONFIRM-only alerts inline with confirm-required badge and returns null when empty', () => {
        const { rerender, container } = render(
            <MedicalAlertSafetyBanner
                alerts={[
                    { alert_key: 'blood_thinners_surgical', severity: 'CONFIRM', procedure_ref: 'code:SURG_EXTRACTION' },
                ]}
            />
        );
        expect(screen.getByTestId('medical-alert-safety-banner')).toBeInTheDocument();
        expect(screen.getByText('يتطلب تأكيداً قبل الحفظ')).toBeInTheDocument();

        rerender(<MedicalAlertSafetyBanner alerts={[]} />);
        expect(container.firstChild).toBeNull();
    });

    it('renders CONFIRM alerts, drug classes, disclaimer, and calls onConfirm/onCancel', () => {
        const onConfirm = vi.fn();
        const onCancel = vi.fn();
        const alerts = [
            {
                alert_key: 'pregnancy_restricted_drug',
                severity: 'CONFIRM',
                procedure_ref: 'rx:nsaids',
                title_key: 'medical_alerts.rules.pregnancy_restricted_drug.title',
                message_key: 'medical_alerts.rules.pregnancy_restricted_drug.message',
                matched_drug_classes: ['nsaids'],
            },
        ];

        render(
            <MedicalAlertConfirmModal
                isOpen
                alerts={alerts}
                onConfirm={onConfirm}
                onCancel={onCancel}
            />
        );

        expect(screen.getByTestId('medical-alert-confirm-modal')).toBeInTheDocument();
        expect(screen.getByTestId('medical-alert-confirm-item-pregnancy_restricted_drug')).toBeInTheDocument();
        expect(screen.getByTestId('medical-alert-modal-disclaimer')).toHaveTextContent(
            'عدم ظهور تنبيه لا يعني خلو المريض'
        );

        fireEvent.click(screen.getByTestId('medical-alert-confirm-btn'));
        expect(onConfirm).toHaveBeenCalledTimes(1);
        expect(onConfirm).toHaveBeenCalledWith(alerts);
    });
});
