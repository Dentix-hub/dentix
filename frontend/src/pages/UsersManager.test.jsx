import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import UsersManager from './UsersManager';
import { getUsers } from '../api';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => key,
    }),
}));

vi.mock('../api', () => ({
    getUsers: vi.fn(),
    registerUser: vi.fn(),
    updateUser: vi.fn(),
    deleteUser: vi.fn(),
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: {
            success: vi.fn(),
            error: vi.fn(),
            info: vi.fn(),
        },
    };
});

describe('UsersManager (PR-12)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('shows loading state then error card and reloads on retry click', async () => {
        let rejectFirst;
        getUsers.mockImplementationOnce(
            () =>
                new Promise((_, reject) => {
                    rejectFirst = reject;
                })
        );

        render(<UsersManager />);
        expect(screen.getByText('users.loading')).toBeInTheDocument();

        rejectFirst(new Error('Server error'));
        expect(await screen.findByText('users.load_error')).toBeInTheDocument();

        getUsers.mockResolvedValueOnce({
            data: [{ id: 1, username: 'dr_ali', role: 'doctor' }],
        });
        fireEvent.click(screen.getByRole('button', { name: 'common.retry' }));

        await waitFor(() => {
            expect(screen.getByText('dr_ali')).toBeInTheDocument();
        });
    });

    it('renders empty state when no users exist', async () => {
        getUsers.mockResolvedValueOnce({ data: [] });

        render(<UsersManager />);

        expect(await screen.findByText('users.empty')).toBeInTheDocument();
    });

    it('renders 3-state module permission controls in the user modal', async () => {
        getUsers.mockResolvedValueOnce({
            data: [{ id: 1, username: 'dr_ali', role: 'doctor' }],
        });

        render(<UsersManager />);
        await screen.findByText('dr_ali');

        fireEvent.click(screen.getByRole('button', { name: 'users.add_new' }));

        const moduleGroups = screen.getAllByRole('radiogroup');
        expect(moduleGroups).toHaveLength(8);

        const clinicalGroup = screen.getByRole('radiogroup', { name: 'users.modules.clinical' });
        expect(within(clinicalGroup).getByRole('radio', { name: 'users.access_levels.write' })).toHaveAttribute('aria-checked', 'true');

        const financeGroup = screen.getByRole('radiogroup', { name: 'users.modules.finance' });
        const financeWrite = within(financeGroup).getByRole('radio', { name: 'users.access_levels.write' });
        expect(financeWrite).toHaveAttribute('aria-checked', 'false');
        fireEvent.click(financeWrite);
        expect(financeWrite).toHaveAttribute('aria-checked', 'true');
    });

    it('loads additional clinic users when initial page fills the 100-item bound', async () => {
        const firstPage = Array.from({ length: 100 }, (_, idx) => ({
            id: idx + 1,
            username: `clinic_user_${idx + 1}`,
            role: 'doctor',
        }));
        getUsers
            .mockResolvedValueOnce({ data: firstPage })
            .mockResolvedValueOnce({
                data: [{ id: 101, username: 'clinic_user_101', role: 'doctor' }],
            });

        render(<UsersManager />);

        expect(await screen.findByText('clinic_user_1')).toBeInTheDocument();
        const loadMoreBtn = screen.getByRole('button', { name: 'common.load_more' });
        fireEvent.click(loadMoreBtn);

        await waitFor(() => {
            expect(getUsers).toHaveBeenCalledWith({ skip: 100, limit: 100 });
            expect(screen.getByText('clinic_user_101')).toBeInTheDocument();
        });
        expect(screen.queryByRole('button', { name: 'common.load_more' })).not.toBeInTheDocument();
    }, 15000);
});
