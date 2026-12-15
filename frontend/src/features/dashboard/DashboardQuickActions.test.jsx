import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import DashboardQuickActions from './DashboardQuickActions';

const mockPermissions = vi.hoisted(() => ({
    canEditModule: vi.fn(),
    canViewModule: vi.fn(),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key) => key }),
}));

vi.mock('@/auth/usePermissions', () => ({
    usePermissions: () => mockPermissions,
}));

function renderActions() {
    return render(
        <MemoryRouter>
            <DashboardQuickActions onAddPatient={vi.fn()} />
        </MemoryRouter>,
    );
}

describe('DashboardQuickActions permissions', () => {
    beforeEach(() => {
        mockPermissions.canEditModule.mockReset();
        mockPermissions.canViewModule.mockReset();
    });

    it('shows expense and analytics actions when both modules are authorized', () => {
        mockPermissions.canEditModule.mockImplementation((key) => key === 'finance');
        mockPermissions.canViewModule.mockImplementation((key) => key === 'reports');

        renderActions();

        expect(screen.getByRole('button', { name: 'dashboard.actions.add_expense' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.view_analytics' })).toBeInTheDocument();
    });

    it('hides expense and analytics actions for read-only finance without reports', () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        mockPermissions.canViewModule.mockReturnValue(false);

        renderActions();

        expect(screen.queryByRole('button', { name: 'dashboard.actions.add_expense' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'dashboard.actions.view_analytics' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.add_patient' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.new_appointment' })).toBeInTheDocument();
    });

    it('keeps analytics visible when reports are viewable even if finance is read-only', () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        mockPermissions.canViewModule.mockImplementation((key) => key === 'reports');

        renderActions();

        expect(screen.queryByRole('button', { name: 'dashboard.actions.add_expense' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.view_analytics' })).toBeInTheDocument();
    });
});
