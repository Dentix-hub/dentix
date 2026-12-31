import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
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

function CurrentPath() {
    return <output>{useLocation().pathname}</output>;
}

function openMenu() {
    const more = screen.getByRole('button', { name: 'common.more_actions' });
    fireEvent.keyDown(more, { key: 'Enter' });
    expect(more).toHaveAttribute('aria-expanded', 'true');
}

function renderActions(onAddPatient = vi.fn()) {
    return render(
        <MemoryRouter>
            <DashboardQuickActions onAddPatient={onAddPatient} />
            <CurrentPath />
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
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
        openMenu();

        expect(screen.getByRole('menuitem', { name: 'dashboard.actions.add_expense' })).toBeInTheDocument();
        expect(screen.getByRole('menuitem', { name: 'dashboard.actions.view_analytics' })).toBeInTheDocument();
    });

    it('hides expense and analytics actions for read-only finance without reports', () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        mockPermissions.canViewModule.mockReturnValue(false);

        renderActions();
        expect(screen.queryByRole('button', { name: 'common.more_actions' })).not.toBeInTheDocument();

        expect(screen.queryByRole('button', { name: 'dashboard.actions.add_expense' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'dashboard.actions.view_analytics' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.add_patient' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'dashboard.actions.new_appointment' })).toBeInTheDocument();
    });

    it('keeps analytics visible when reports are viewable even if finance is read-only', () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        mockPermissions.canViewModule.mockImplementation((key) => key === 'reports');

        renderActions();
        openMenu();

        expect(screen.queryByRole('menuitem', { name: 'dashboard.actions.add_expense' })).not.toBeInTheDocument();
        expect(screen.getByRole('menuitem', { name: 'dashboard.actions.view_analytics' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('menuitem', { name: 'dashboard.actions.view_analytics' }));
        expect(screen.getByRole('status')).toHaveTextContent('/finance/reports');
    });

    it('keeps expense entry available without granting access to analytics', () => {
        mockPermissions.canEditModule.mockImplementation((key) => key === 'finance');
        mockPermissions.canViewModule.mockReturnValue(false);

        renderActions();
        openMenu();

        expect(screen.queryByRole('menuitem', { name: 'dashboard.actions.view_analytics' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('menuitem', { name: 'dashboard.actions.add_expense' }));
        expect(screen.getByRole('status')).toHaveTextContent('/finance/cash-movements/expenses');
    });

    it('keeps the patient and appointment actions directly accessible', () => {
        const onAddPatient = vi.fn();
        renderActions(onAddPatient);
        fireEvent.click(screen.getByRole('button', { name: 'dashboard.actions.add_patient' }));
        expect(onAddPatient).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole('button', { name: 'dashboard.actions.new_appointment' }));
        expect(screen.getByRole('status')).toHaveTextContent('/appointments');
    });
});
