import { describe, expect, it, vi } from 'vitest';

const { rawToast } = vi.hoisted(() => {
    const toast = vi.fn();
    toast.error = vi.fn();
    toast.success = vi.fn();
    toast.info = vi.fn();
    toast.loading = vi.fn();
    return { rawToast: toast };
});

vi.mock('react-hot-toast', () => ({
    Toaster: () => null,
    toast: rawToast,
}));

import { toast } from './ToastProvider';

describe('toast message safety (React Error #31 guard)', () => {
    it('coerces a FastAPI 422 Pydantic array into a string instead of throwing', () => {
        const validationDetails = [
            {
                loc: ['body', 'amount'],
                msg: 'Input should be greater than 0',
                type: 'greater_than',
            },
        ];

        expect(() => toast.error(validationDetails)).not.toThrow();
        expect(rawToast.error).toHaveBeenCalledWith('Input should be greater than 0', undefined);
    });

    it('coerces nested 422 detail objects', () => {
        expect(() => toast.success({ detail: [{ msg: 'Field required' }] })).not.toThrow();
        expect(rawToast.success).toHaveBeenCalledWith('Field required', undefined);
    });

    it('passes React elements through unchanged', () => {
        const element = <span>custom</span>;
        toast(element);
        expect(rawToast).toHaveBeenCalledWith(element, undefined);
    });
});
