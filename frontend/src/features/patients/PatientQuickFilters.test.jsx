import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import PatientQuickFilters from './PatientQuickFilters';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key) => key }),
}));

describe('PatientQuickFilters archived tab', () => {
    it('renders the archived tab for every role and emits the archived scope', () => {
        const onScopeChange = vi.fn();
        render(<PatientQuickFilters scope="all" onScopeChange={onScopeChange} isDoctor />);

        const tab = screen.getByRole('button', { name: 'patients.scope_archived' });
        expect(tab).toHaveAttribute('aria-pressed', 'false');
        fireEvent.click(tab);
        expect(onScopeChange).toHaveBeenCalledWith('archived');
    });

    it('marks the archived tab active when selected', () => {
        render(<PatientQuickFilters scope="archived" onScopeChange={vi.fn()} isDoctor={false} />);

        expect(screen.getByRole('button', { name: 'patients.scope_archived' })).toHaveAttribute('aria-pressed', 'true');
    });
});
