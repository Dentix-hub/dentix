import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import ConfirmDialog from './ConfirmDialog';

describe('Shared Admin Feedback Primitives (ConfirmDialog) MS-31', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders dialog with message and buttons when open', () => {
        const onConfirm = vi.fn();
        const onClose = vi.fn();

        render(
            <ConfirmDialog
                isOpen={true}
                title="تأكيد الحذف"
                message="هل أنت متأكد من المتابعة؟"
                confirmText="حذف نهائي"
                cancelText="إلغاء"
                variant="danger"
                onConfirm={onConfirm}
                onClose={onClose}
            />
        );

        expect(screen.getByText('تأكيد الحذف')).toBeInTheDocument();
        expect(screen.getByText('هل أنت متأكد من المتابعة؟')).toBeInTheDocument();

        // Click cancel triggers onClose
        const cancelBtn = screen.getByRole('button', { name: 'إلغاء' });
        fireEvent.click(cancelBtn);
        expect(onClose).toHaveBeenCalled();

        // Click confirm triggers onConfirm and onClose
        const confirmBtn = screen.getByRole('button', { name: 'حذف نهائي' });
        fireEvent.click(confirmBtn);
        expect(onConfirm).toHaveBeenCalled();
    });

    it('handles onCancel fallback when onClose is not explicitly provided', () => {
        const onConfirm = vi.fn();
        const onCancel = vi.fn();

        render(
            <ConfirmDialog
                isOpen={true}
                title="تعطيل العنصر"
                message="سيتم إيقاف الخدمة مؤقتاً"
                confirmText="تعطيل"
                cancelText="تراجع"
                variant="warning"
                onConfirm={onConfirm}
                onCancel={onCancel}
            />
        );

        const cancelBtn = screen.getByRole('button', { name: 'تراجع' });
        fireEvent.click(cancelBtn);
        expect(onCancel).toHaveBeenCalled();
    });

    it('does not render content when isOpen is false', () => {
        render(
            <ConfirmDialog
                isOpen={false}
                title="تأكيد"
                message="مخفي"
                onConfirm={vi.fn()}
                onClose={vi.fn()}
            />
        );

        expect(screen.queryByText('مخفي')).not.toBeInTheDocument();
    });

    it('awaits async onConfirm, prevents double submit/cancel while pending, then closes on resolve', async () => {
        let resolveConfirm;
        const onConfirm = vi.fn(
            () =>
                new Promise((resolve) => {
                    resolveConfirm = resolve;
                })
        );
        const onClose = vi.fn();

        render(
            <ConfirmDialog
                isOpen={true}
                title="تأكيد الحذف"
                message="هل أنت متأكد؟"
                confirmText="حذف"
                cancelText="إلغاء"
                onConfirm={onConfirm}
                onClose={onClose}
            />
        );

        const confirmBtn = screen.getByRole('button', { name: 'حذف' });
        const cancelBtn = screen.getByRole('button', { name: 'إلغاء' });

        fireEvent.click(confirmBtn);
        expect(onConfirm).toHaveBeenCalledTimes(1);
        expect(onClose).not.toHaveBeenCalled();

        await waitFor(() => {
            expect(confirmBtn).toBeDisabled();
            expect(cancelBtn).toBeDisabled();
        });

        fireEvent.click(confirmBtn);
        fireEvent.click(cancelBtn);
        expect(onConfirm).toHaveBeenCalledTimes(1);
        expect(onClose).not.toHaveBeenCalled();

        resolveConfirm();
        await waitFor(() => {
            expect(onClose).toHaveBeenCalledTimes(1);
        });
    });

    it('keeps dialog open and re-enables buttons when async onConfirm rejects', async () => {
        let rejectConfirm;
        const onConfirm = vi.fn(
            () =>
                new Promise((_, reject) => {
                    rejectConfirm = reject;
                })
        );
        const onClose = vi.fn();

        render(
            <ConfirmDialog
                isOpen={true}
                title="تأكيد الحذف"
                message="هل أنت متأكد؟"
                confirmText="حذف"
                cancelText="إلغاء"
                onConfirm={onConfirm}
                onClose={onClose}
            />
        );

        const confirmBtn = screen.getByRole('button', { name: 'حذف' });
        const cancelBtn = screen.getByRole('button', { name: 'إلغاء' });

        fireEvent.click(confirmBtn);
        await waitFor(() => {
            expect(confirmBtn).toBeDisabled();
            expect(cancelBtn).toBeDisabled();
        });

        rejectConfirm(new Error('Request failed'));
        await waitFor(() => {
            expect(confirmBtn).not.toBeDisabled();
            expect(cancelBtn).not.toBeDisabled();
        });
        expect(onClose).not.toHaveBeenCalled();
    });
});
