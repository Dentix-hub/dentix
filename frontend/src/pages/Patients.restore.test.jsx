import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import Patients from './Patients';

const { restore, invalidateQueries, canEditModule, directoryState } = vi.hoisted(() => ({
    restore: vi.fn(),
    invalidateQueries: vi.fn(),
    canEditModule: vi.fn(() => true),
    directoryState: { args: null },
}));

const patients = [{ id: 7, name: 'Archived Patient', file_number: 'ARC-7' }];

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: { role: 'admin' } }),
}));

vi.mock('@/auth/usePermissions', () => ({
    usePermissions: () => ({ canEditModule }),
}));

vi.mock('@/api/patients', () => ({
    restorePatient: restore,
}));

vi.mock('@/lib/queryClient', () => ({
    queryClient: { invalidateQueries },
    queryKeys: { patients: ['patients'], dashboardStats: ['dashboard', 'stats'] },
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => options?.name ? `${key}: ${options.name}` : key,
        i18n: { language: 'en', dir: () => 'ltr' },
    }),
}));

vi.mock('@/hooks/usePatients', () => ({
    useDeletePatient: () => ({ mutateAsync: vi.fn() }),
    usePatientDirectory: (args) => {
        directoryState.args = args;
        return { data: { pages: [{ items: patients }] }, refetch: vi.fn() };
    },
    useRecentPatients: () => ({ data: [], refetch: vi.fn() }),
}));

vi.mock('@/features/patients/modals/PatientModal.jsx', () => ({ default: () => null }));

describe('Patients archived directory restore', () => {
    beforeEach(() => {
        restore.mockReset();
        invalidateQueries.mockReset();
        canEditModule.mockReturnValue(true);
    });

    it('loads the archived scope and restores a patient after confirmation', async () => {
        restore.mockResolvedValueOnce({ data: { id: 7 } });
        render(<MemoryRouter initialEntries={['/patients?scope=archived']}><Patients /></MemoryRouter>);

        expect(directoryState.args.scope).toBe('archived');
        expect(screen.getByRole('button', { name: 'patients.scope_archived' })).toHaveAttribute('aria-pressed', 'true');

        fireEvent.click(screen.getAllByRole('button', { name: 'patients.restore_patient' })[0]);
        const dialog = screen.getByRole('dialog');
        expect(within(dialog).getByText('patients.restore_confirm: Archived Patient')).toBeInTheDocument();

        await act(async () => {
            fireEvent.click(within(dialog).getByRole('button', { name: 'common.confirm' }));
        });

        expect(restore).toHaveBeenCalledWith(7);
        await waitFor(() => expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['patients'] }));
        expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['dashboard', 'stats'] });
    });

    it('hides the restore action without patients edit permission', () => {
        canEditModule.mockReturnValue(false);
        render(<MemoryRouter initialEntries={['/patients?scope=archived']}><Patients /></MemoryRouter>);

        expect(screen.queryAllByRole('button', { name: 'patients.restore_patient' })).toHaveLength(0);
        expect(restore).not.toHaveBeenCalled();
    });
});
