import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import GeneralSettings from './GeneralSettings';
import * as api from '@/api';

vi.mock('@/api', () => ({
    updateProfile: vi.fn(),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => key,
    }),
}));

describe('<GeneralSettings />', () => {
    const currentUser = {
        id: 7,
        username: 'dr_sara',
        email: 'sara@clinic.test',
    };
    const loadUserInfo = vi.fn();
    const setMessage = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        api.updateProfile.mockResolvedValue({ data: { success: true } });
    });

    it('updates email without sending current_password when password is empty', async () => {
        const { container } = render(
            <GeneralSettings
                currentUser={currentUser}
                loadUserInfo={loadUserInfo}
                setMessage={setMessage}
            />
        );

        const usernameInput = container.querySelector('input[name="username"]');
        expect(usernameInput).toBeDisabled();
        expect(usernameInput).toHaveAttribute('readonly');

        const emailInput = container.querySelector('input[name="email"]');
        fireEvent.change(emailInput, { target: { value: 'updated@clinic.test' } });

        fireEvent.click(screen.getByRole('button', { name: 'settings.general.save' }));

        await waitFor(() => {
            expect(api.updateProfile).toHaveBeenCalledWith({
                email: 'updated@clinic.test',
                password: undefined,
            });
        });
        expect(api.updateProfile.mock.calls[0][0]).not.toHaveProperty('username');
        expect(api.updateProfile.mock.calls[0][0]).not.toHaveProperty('current_password');
        expect(loadUserInfo).toHaveBeenCalledOnce();
        expect(setMessage).toHaveBeenCalledWith({
            type: 'success',
            text: 'settings.general.success',
        });
    });

    it('sends email as null when email input is cleared', async () => {
        const { container } = render(
            <GeneralSettings
                currentUser={currentUser}
                loadUserInfo={loadUserInfo}
                setMessage={setMessage}
            />
        );

        const emailInput = container.querySelector('input[name="email"]');
        fireEvent.change(emailInput, { target: { value: '   ' } });
        fireEvent.click(screen.getByRole('button', { name: 'settings.general.save' }));

        await waitFor(() => {
            expect(api.updateProfile).toHaveBeenCalledWith({
                email: null,
                password: undefined,
            });
        });
        expect(api.updateProfile.mock.calls[0][0]).not.toHaveProperty('username');
    });

    it('blocks password change when current_password is empty', async () => {
        render(
            <GeneralSettings
                currentUser={currentUser}
                loadUserInfo={loadUserInfo}
                setMessage={setMessage}
            />
        );

        const newPasswordInput = screen.getByLabelText('settings.general.new_password');
        fireEvent.change(newPasswordInput, { target: { value: 'Valid#Pass89!XyZ' } });

        fireEvent.click(screen.getByRole('button', { name: 'settings.general.save' }));

        await waitFor(() => {
            expect(setMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'settings.general.current_password_required',
            });
        });
        expect(api.updateProfile).not.toHaveBeenCalled();
    });

    it('sends current_password and clears both password fields on success', async () => {
        render(
            <GeneralSettings
                currentUser={currentUser}
                loadUserInfo={loadUserInfo}
                setMessage={setMessage}
            />
        );

        const currentPasswordInput = screen.getByLabelText('settings.general.current_password');
        const newPasswordInput = screen.getByLabelText('settings.general.new_password');

        fireEvent.change(currentPasswordInput, { target: { value: 'OldPass123!' } });
        fireEvent.change(newPasswordInput, { target: { value: 'Valid#Pass89!XyZ' } });

        fireEvent.click(screen.getByRole('button', { name: 'settings.general.save' }));

        await waitFor(() => {
            expect(api.updateProfile).toHaveBeenCalledWith({
                email: 'sara@clinic.test',
                password: 'Valid#Pass89!XyZ',
                current_password: 'OldPass123!',
            });
        });
        expect(currentPasswordInput.value).toBe('');
        expect(newPasswordInput.value).toBe('');
        expect(loadUserInfo).toHaveBeenCalledOnce();
        expect(setMessage).toHaveBeenCalledWith({
            type: 'success',
            text: 'settings.general.success',
        });
    });

    it('surfaces server 403 detail when current_password is rejected', async () => {
        api.updateProfile.mockRejectedValueOnce({
            response: { data: { detail: 'Current password is incorrect' } },
        });

        render(
            <GeneralSettings
                currentUser={currentUser}
                loadUserInfo={loadUserInfo}
                setMessage={setMessage}
            />
        );

        fireEvent.change(screen.getByLabelText('settings.general.current_password'), {
            target: { value: 'WrongPass123!' },
        });
        fireEvent.change(screen.getByLabelText('settings.general.new_password'), {
            target: { value: 'Valid#Pass89!XyZ' },
        });

        fireEvent.click(screen.getByRole('button', { name: 'settings.general.save' }));

        await waitFor(() => {
            expect(setMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'Current password is incorrect',
            });
        });
    });
});
