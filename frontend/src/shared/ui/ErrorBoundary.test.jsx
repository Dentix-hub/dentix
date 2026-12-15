import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ErrorBoundary from './ErrorBoundary';

function Boom({ shouldThrow }) {
    if (shouldThrow) throw new Error('boom');
    return <p>safe content</p>;
}

describe('ErrorBoundary resetKey', () => {
    const originalError = console.error;
    beforeEach(() => {
        console.error = vi.fn();
    });
    afterEach(() => {
        console.error = originalError;
    });

    it('clears the error state when resetKey changes (route change)', () => {
        const { rerender } = render(
            <ErrorBoundary resetKey="/patients">
                <Boom shouldThrow />
            </ErrorBoundary>
        );
        expect(screen.getByText('حدث خطأ غير متوقع')).toBeInTheDocument();

        rerender(
            <ErrorBoundary resetKey="/appointments">
                <Boom shouldThrow={false} />
            </ErrorBoundary>
        );
        expect(screen.getByText('safe content')).toBeInTheDocument();
    });

    it('offers a retry button that clears the error state', async () => {
        const { rerender } = render(
            <ErrorBoundary resetKey="/patients">
                <Boom shouldThrow />
            </ErrorBoundary>
        );
        expect(screen.getByRole('button', { name: 'إعادة المحاولة' })).toBeInTheDocument();

        rerender(
            <ErrorBoundary resetKey="/patients">
                <Boom shouldThrow={false} />
            </ErrorBoundary>
        );
        fireEvent.click(screen.getByRole('button', { name: 'إعادة المحاولة' }));
        expect(await screen.findByText('safe content')).toBeInTheDocument();
    });
});
