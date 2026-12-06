import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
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
});
