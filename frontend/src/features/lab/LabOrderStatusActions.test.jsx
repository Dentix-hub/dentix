import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import LabOrderStatusActions from './LabOrderStatusActions';
import LabOrderStatusBadge from './LabOrderStatusBadge';
import LabPerformanceCard from './LabPerformanceCard';

const t = (key, fallbackOrOptions, maybeOptions) => {
    const opts = typeof fallbackOrOptions === 'object' ? fallbackOrOptions : maybeOptions;
    let str = typeof fallbackOrOptions === 'string' ? fallbackOrOptions : (opts?.defaultValue || key);
    if (opts && typeof opts === 'object') {
        Object.keys(opts).forEach((k) => {
            if (k !== 'defaultValue') {
                str = str.replace(`{{${k}}}`, String(opts[k]));
            }
        });
    }
    return str;
};

describe('LabOrderStatusActions', () => {
    it('renders nothing in immediate mode and dropdown fallback in form mode when allowed_next_states is null', () => {
        const order = { id: 1, status: 'pending', allowed_next_states: null };
        const { container } = render(
            <LabOrderStatusActions order={order} mode="immediate" onTransition={vi.fn()} t={t} />,
        );
        expect(container.innerHTML).toBe('');

        const onSelectChange = vi.fn();
        render(
            <LabOrderStatusActions
                order={order}
                mode="form"
                selectId="fallback-select"
                value="pending"
                onSelectChange={onSelectChange}
                t={t}
            />,
        );
        const select = screen.getByRole('combobox');
        expect(select).toHaveAttribute('id', 'fallback-select');
        expect(select.querySelectorAll('option')).toHaveLength(6);
        fireEvent.change(select, { target: { value: 'in_progress' } });
        expect(onSelectChange).toHaveBeenCalledWith({
            status: 'in_progress',
            status_reason: '',
            is_revision: false,
        });
    });

    it('fires regular immediate transitions without prompting for a reason', async () => {
        const onTransition = vi.fn().mockResolvedValue(undefined);
        render(
            <LabOrderStatusActions
                order={{
                    id: 10,
                    status: 'pending',
                    allowed_next_states: ['in_progress', 'completed', 'cancelled'],
                }}
                mode="immediate"
                onTransition={onTransition}
                t={t}
            />,
        );

        fireEvent.click(screen.getByRole('button', { name: 'إرسال للمعمل' }));
        await waitFor(() => {
            expect(onTransition).toHaveBeenCalledWith({
                status: 'in_progress',
                is_revision: false,
            });
        });
        expect(screen.queryByRole('textbox')).toBeNull();
    });

    it('splits try_in -> in_progress into finish (no reason) and needs modification (reason required)', async () => {
        const onTransition = vi.fn().mockResolvedValue(undefined);
        render(
            <LabOrderStatusActions
                order={{
                    id: 20,
                    status: 'try_in',
                    allowed_next_states: ['in_progress', 'completed', 'cancelled'],
                }}
                mode="immediate"
                onTransition={onTransition}
                t={t}
            />,
        );

        fireEvent.click(screen.getByRole('button', { name: 'إرجاع للاستكمال' }));
        await waitFor(() => {
            expect(onTransition).toHaveBeenCalledWith({
                status: 'in_progress',
                is_revision: false,
            });
        });

        onTransition.mockClear();
        fireEvent.click(screen.getByRole('button', { name: 'إرجاع للتعديل' }));
        const input = screen.getByRole('textbox');
        const confirmBtn = screen.getByRole('button', { name: 'تأكيد' });
        expect(confirmBtn).toBeDisabled();

        fireEvent.change(input, { target: { value: 'shade too dark' } });
        expect(confirmBtn).not.toBeDisabled();
        fireEvent.click(confirmBtn);
        await waitFor(() => {
            expect(onTransition).toHaveBeenCalledWith({
                status: 'in_progress',
                status_reason: 'shade too dark',
                is_revision: true,
            });
        });
    });

    it('requires a reason for completed -> in_progress in immediate mode', async () => {
        const onTransition = vi.fn().mockResolvedValue(undefined);
        render(
            <LabOrderStatusActions
                order={{
                    id: 30,
                    status: 'completed',
                    allowed_next_states: ['delivered', 'in_progress', 'cancelled'],
                }}
                mode="immediate"
                onTransition={onTransition}
                t={t}
            />,
        );

        fireEvent.click(screen.getByRole('button', { name: 'إرجاع للمعمل' }));
        const input = screen.getByRole('textbox');
        const confirmBtn = screen.getByRole('button', { name: 'تأكيد' });
        expect(confirmBtn).toBeDisabled();

        fireEvent.change(input, { target: { value: '   ' } });
        expect(confirmBtn).toBeDisabled();

        fireEvent.change(input, { target: { value: 'open margin' } });
        fireEvent.click(confirmBtn);
        await waitFor(() => {
            expect(onTransition).toHaveBeenCalledWith({
                status: 'in_progress',
                status_reason: 'open margin',
                is_revision: true,
            });
        });
    });

    it('shows terminal-state notice in form mode when allowed_next_states is empty', () => {
        render(
            <LabOrderStatusActions
                order={{ id: 40, status: 'delivered', allowed_next_states: [] }}
                mode="form"
                t={t}
            />,
        );
        expect(screen.getByTestId('lab-fsm-terminal-notice')).toBeInTheDocument();
    });

    it('keeps immediate actions collapsed behind toggle when collapsible=true, collapses after transition, and closes on Escape', async () => {
        const onTransition = vi.fn().mockResolvedValue(undefined);
        render(
            <LabOrderStatusActions
                order={{
                    id: 50,
                    status: 'in_progress',
                    allowed_next_states: ['try_in', 'completed', 'cancelled'],
                }}
                mode="immediate"
                compact
                collapsible
                onTransition={onTransition}
                t={t}
            />,
        );

        const toggleBtn = screen.getByTestId('lab-fsm-toggle-50');
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
        expect(screen.queryByRole('button', { name: 'بروفة' })).toBeNull();

        fireEvent.click(toggleBtn);
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByText('نقل إلى:')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'بروفة' })).toBeInTheDocument();

        // Escape closes the tray
        fireEvent.keyDown(screen.getByTestId('lab-fsm-actions-50'), { key: 'Escape' });
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
        expect(screen.queryByRole('button', { name: 'بروفة' })).toBeNull();

        // Re-open and trigger transition -> collapses after resolving
        fireEvent.click(toggleBtn);
        fireEvent.click(screen.getByRole('button', { name: 'بروفة' }));
        await waitFor(() => {
            expect(onTransition).toHaveBeenCalledWith({
                status: 'try_in',
                is_revision: false,
            });
        });
        await waitFor(() => {
            expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
        });
        expect(screen.queryByRole('button', { name: 'بروفة' })).toBeNull();
    });

    it('renders section label when showSectionLabel=true in immediate mode', () => {
        render(
            <LabOrderStatusActions
                order={{
                    id: 60,
                    status: 'pending',
                    allowed_next_states: ['in_progress', 'cancelled'],
                }}
                mode="immediate"
                showSectionLabel
                onTransition={vi.fn()}
                t={t}
            />,
        );
        expect(screen.getByText('نقل إلى:')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'إرسال للمعمل' })).toBeInTheDocument();
    });

    it('shows current status badge header in form mode when FSM is active', () => {
        render(
            <LabOrderStatusActions
                order={{
                    id: 70,
                    status: 'in_progress',
                    allowed_next_states: ['try_in', 'completed'],
                }}
                mode="form"
                value="in_progress"
                onSelectChange={vi.fn()}
                t={t}
            />,
        );
        expect(screen.getByText('الحالة الحالية:')).toBeInTheDocument();
        expect(screen.getByText('جاري')).toBeInTheDocument();
    });
});

describe('LabOrderStatusBadge', () => {
    it('renders distinct labels for all 6 statuses and normalizes legacy aliases', () => {
        const cases = [
            ['pending', 'معلق'],
            ['in_progress', 'جاري'],
            ['try_in', 'تجربة'],
            ['completed', 'مكتمل'],
            ['delivered', 'تم التسليم'],
            ['cancelled', 'ملغي'],
            ['sent', 'جاري'],
            ['sent_to_lab', 'جاري'],
            ['ready', 'مكتمل'],
            ['received', 'مكتمل'],
        ];

        cases.forEach(([status, expected], idx) => {
            render(<LabOrderStatusBadge status={status} testId={`badge-${idx}`} t={t} />);
            expect(screen.getByTestId(`badge-${idx}`)).toHaveTextContent(expected);
        });
    });
});

describe('LabPerformanceCard', () => {
    it('renders delay days, revision rate, counts, and historic note', () => {
        render(
            <LabPerformanceCard
                performance={{
                    average_delay_days: 1.5,
                    delay_sample_size: 4,
                    revision_rate: 0.25,
                    revised_orders_count: 1,
                    non_cancelled_orders_count: 4,
                }}
                variant="detailed"
                t={t}
            />,
        );
        expect(screen.getByText('1.5 يوم')).toBeInTheDocument();
        expect(screen.getByText('25%')).toBeInTheDocument();
        expect(screen.getByText('(1/4)')).toBeInTheDocument();
        expect(screen.getByText(/الطلبات القديمة قبل تفعيل المتابعة/)).toBeInTheDocument();
    });

    it('renders unavailable fallback when there is no delay or order data', () => {
        render(
            <LabPerformanceCard
                performance={{
                    average_delay_days: null,
                    delay_sample_size: 0,
                    revision_rate: 0,
                    revised_orders_count: 0,
                    non_cancelled_orders_count: 0,
                }}
                variant="compact"
                t={t}
            />,
        );
        expect(screen.getAllByText('غير متاح')).toHaveLength(2);
    });
});
