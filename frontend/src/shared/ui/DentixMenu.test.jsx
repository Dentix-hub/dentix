import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import Button from './Button';
import DentixMenu, { DentixMenuItem } from './DentixMenu';

describe('DentixMenu with Button asChild trigger', () => {
    it('forwards refs through Button so clicking opens the Radix dropdown menu and invokes onSelect', () => {
        const onSelect = vi.fn();
        render(
            <DentixMenu
                trigger={
                    <Button type="button" variant="secondary" size="sm" data-testid="btn-adjustments">
                        Adjustments
                    </Button>
                }
            >
                <DentixMenuItem data-testid="item-discount" onSelect={onSelect}>
                    General Discount
                </DentixMenuItem>
            </DentixMenu>,
        );

        const trigger = screen.getByTestId('btn-adjustments');
        expect(trigger).toHaveAttribute('aria-expanded', 'false');

        fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false });
        fireEvent.click(trigger);

        expect(trigger).toHaveAttribute('aria-expanded', 'true');
        const item = screen.getByRole('menuitem', { name: 'General Discount' });
        expect(item).toBeVisible();

        fireEvent.click(item);
        expect(onSelect).toHaveBeenCalledTimes(1);
    });
});
