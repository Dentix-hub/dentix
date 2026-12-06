/**
 * Dentix confirmation dialog. Preserves the historical synchronous confirm API
 * while consuming canonical dialog and button primitives.
 */
import { useRef, useState } from 'react';
import Modal from './Modal';
import Button from './Button';

export default function ConfirmDialog({
    isOpen,
    onClose,
    onCancel,
    onConfirm,
    title = 'تأكيد',
    message = 'هل أنت متأكد؟',
    confirmText = 'تأكيد',
    cancelText = 'إلغاء',
    variant = 'danger',
    isLoading = false,
}) {
    const [pending, setPending] = useState(false);
    const pendingRef = useRef(false);
    const busy = Boolean(isLoading || pending);
    const handleClose = onClose || onCancel || (() => {});
    const safeClose = () => {
        if (!busy && !pendingRef.current) handleClose();
    };
    const confirmVariant = variant === 'danger' ? 'danger' : 'primary';

    const handleConfirm = async () => {
        if (busy || pendingRef.current) return;
        const result = onConfirm?.();
        if (result && typeof result.then === 'function') {
            pendingRef.current = true;
            setPending(true);
            try {
                await result;
                pendingRef.current = false;
                setPending(false);
                handleClose();
            } catch {
                pendingRef.current = false;
                setPending(false);
                // Caller owns error presentation; keep dialog open so user can retry or cancel.
            }
            return;
        }
        handleClose();
    };

    return (
        <Modal isOpen={isOpen} onClose={safeClose} title={title} maxWidth="max-w-sm">
            <div className="space-y-5">
                <p className="text-type-body text-text-secondary">{message}</p>
                <div className="flex justify-end gap-3">
                    <Button variant="ghost" onClick={safeClose} disabled={busy}>
                        {cancelText}
                    </Button>
                    <Button
                        variant={confirmVariant}
                        isLoading={busy}
                        disabled={busy}
                        onClick={handleConfirm}
                    >
                        {confirmText}
                    </Button>
                </div>
            </div>
        </Modal>
    );
}

export { ConfirmDialog as DentixConfirmDialog };
