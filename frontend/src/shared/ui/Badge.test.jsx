import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import Badge from './Badge';

describe('Dentix shared Badge public contract', () => {
    it('renders children with default variant and size classes', () => {
        render(<Badge>Active</Badge>);
        const badge = screen.getByText('Active');

        expect(badge).toBeInTheDocument();
        expect(badge.tagName).toBe('SPAN');
        expect(badge).toHaveClass(
            'inline-flex',
            'items-center',
            'justify-center',
            'font-bold',
            'rounded-full',
            'bg-slate-100',
            'text-slate-800',
            'dark:bg-slate-800',
            'dark:text-slate-200',
            'px-2.5',
            'py-0.5',
            'text-xs',
        );
    });

    it('renders non-default variants with expected WCAG AA styles', () => {
        const variantCases = [
            {
                variant: 'neutral',
                expectedClasses: ['bg-slate-100', 'text-slate-800', 'border', 'border-slate-200'],
            },
            {
                variant: 'primary',
                expectedClasses: ['bg-primary-50', 'text-primary-800', 'border', 'border-primary-200'],
            },
            {
                variant: 'success',
                expectedClasses: ['bg-emerald-50', 'text-emerald-800', 'dark:text-emerald-300', 'border', 'border-emerald-200'],
            },
            {
                variant: 'warning',
                expectedClasses: ['bg-amber-50', 'text-amber-900', 'dark:text-amber-300', 'border', 'border-amber-200'],
            },
            {
                variant: 'danger',
                expectedClasses: ['bg-red-50', 'text-red-800', 'dark:text-red-300', 'border', 'border-red-200'],
            },
            {
                variant: 'info',
                expectedClasses: ['bg-blue-50', 'text-blue-800', 'dark:text-blue-300', 'border', 'border-blue-200'],
            },
        ];

        for (const { variant, expectedClasses } of variantCases) {
            const { unmount } = render(<Badge variant={variant}>{variant}</Badge>);
            const badge = screen.getByText(variant);
            expect(badge).toHaveClass(...expectedClasses);
            unmount();
        }
    });

    it('applies xs and sm size classes floored at 12px and safely falls back on unknown props', () => {
        const { rerender } = render(<Badge size="xs">XS Badge</Badge>);
        expect(screen.getByText('XS Badge')).toHaveClass('px-2', 'py-0.5', 'text-xs');

        rerender(<Badge size="sm">Small Badge</Badge>);
        expect(screen.getByText('Small Badge')).toHaveClass('px-2.5', 'py-0.5', 'text-xs');

        rerender(<Badge variant="unknown-variant" size="unknown-size">Fallback Badge</Badge>);
        const fallbackBadge = screen.getByText('Fallback Badge');
        expect(fallbackBadge.className).not.toContain('undefined');
        expect(fallbackBadge).toHaveClass('bg-slate-100', 'px-2.5', 'text-xs');
    });

    it('applies lg size classes', () => {
        render(<Badge size="lg">Large Badge</Badge>);
        const badge = screen.getByText('Large Badge');
        expect(badge).toHaveClass('px-3', 'py-1', 'text-sm');
    });

    it('appends custom className extension without overriding base styles', () => {
        render(<Badge className="custom-badge-extra shadow-md">Custom Class</Badge>);
        const badge = screen.getByText('Custom Class');
        expect(badge).toHaveClass('custom-badge-extra', 'shadow-md');
        expect(badge).toHaveClass('inline-flex', 'items-center', 'justify-center', 'font-bold', 'rounded-full');
    });
});
