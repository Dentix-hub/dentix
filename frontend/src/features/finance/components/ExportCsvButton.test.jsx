import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import ExportCsvButton from './ExportCsvButton';
import { toast } from '@/shared/ui';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

vi.mock('@/shared/ui', () => ({
    toast: {
        success: vi.fn(),
        error: vi.fn(),
    },
}));

describe('ExportCsvButton', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        URL.createObjectURL = vi.fn(() => 'blob:mock-url');
        URL.revokeObjectURL = vi.fn();
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    });

    it('shows a success toast after the CSV file is downloaded', async () => {
        const onExport = vi.fn().mockResolvedValue({
            data: new Blob(['a,b\n1,2'], { type: 'text/csv' }),
            headers: { 'content-disposition': 'attachment; filename="report.csv"' },
        });

        render(<ExportCsvButton onExport={onExport} />);
        fireEvent.click(screen.getByRole('button'));

        await waitFor(() => {
            expect(toast.success).toHaveBeenCalledTimes(1);
        });
        expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    });

    it('shows an inline error and no success toast when the export fails', async () => {
        const onExport = vi.fn().mockRejectedValue(new Error('export failed'));

        render(<ExportCsvButton onExport={onExport} />);
        fireEvent.click(screen.getByRole('button'));

        await waitFor(() => {
            expect(screen.getByRole('alert')).toBeInTheDocument();
        });
        expect(toast.success).not.toHaveBeenCalled();
    });
});
