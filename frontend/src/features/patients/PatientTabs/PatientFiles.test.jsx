import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi, beforeEach } from 'vitest';

import PatientFiles from './PatientFiles';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key) => key, i18n: { language: 'ar' } }),
}));
vi.mock('@/api', () => ({ getDriveImageStatus: vi.fn() }));
vi.mock('@/features/clinical-attachments/components/ProtectedImage', () => ({ default: () => null }));
vi.mock('@/hooks/usePatientDetails', () => ({
    usePatientClinicalAttachmentLinks: () => ({ data: [], refetch: vi.fn() }),
    useCreateClinicalAttachmentLink: () => ({ mutateAsync: vi.fn() }),
    useDeleteClinicalAttachmentLink: () => ({ mutateAsync: vi.fn() }),
}));
vi.mock('@/features/clinical-attachments', () => ({
    buildAttachmentUrl: (path) => `/files/${path}`,
    getPurposeLabel: (purpose) => purpose,
    DiagnosticImageLightbox: () => null,
    LinkClinicalAttachmentModal: () => null,
}));

const attachment = {
    id: 1,
    filename: 'panorama-xray.png',
    file_path: 'tenant/file.png',
    file_type: 'application/pdf',
    storage_status: 'ready',
    created_at: '2026-01-01T00:00:00Z',
};

describe('PatientFiles', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders a skeleton instead of a fake empty state while loading', () => {
        render(<PatientFiles attachments={[]} loading />);

        expect(screen.getByTestId('patient-files-skeleton')).toBeInTheDocument();
        expect(screen.queryByText('patientDetails.files.empty')).not.toBeInTheDocument();
    });

    it('renders an error state with a working retry button', () => {
        const reloadAttachments = vi.fn();
        render(<PatientFiles attachments={[]} isError reloadAttachments={reloadAttachments} />);

        expect(screen.getByText('patientDetails.files.load_error')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /patientDetails\.files\.retry/ }));
        expect(reloadAttachments).toHaveBeenCalledTimes(1);
        expect(screen.queryByText('patientDetails.files.empty')).not.toBeInTheDocument();
    });

    it('renders filenames left-to-right and constrains the upload picker to supported types', () => {
        const { container } = render(<PatientFiles attachments={[attachment]} />);

        const filenameNodes = screen.getAllByText('panorama-xray.png');
        expect(filenameNodes.length).toBeGreaterThan(0);
        filenameNodes.forEach((node) => expect(node).toHaveAttribute('dir', 'ltr'));

        const fileInput = container.querySelector('input[type="file"]');
        expect(fileInput.getAttribute('accept')).toContain('.pdf');
        expect(fileInput.getAttribute('accept')).toContain('.dcm');
        expect(screen.getByText('patientDetails.files.upload_hint')).toBeInTheDocument();
    });
});
