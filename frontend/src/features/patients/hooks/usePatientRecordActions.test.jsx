import { renderHook, act } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { usePatientRecordActions } from './usePatientRecordActions';
import { toast } from '@/shared/ui';
import { uploadAttachment, createPrescription } from '@/api';

vi.mock('@/api', () => ({
    updatePatient: vi.fn(),
    deleteTreatment: vi.fn(),
    uploadAttachment: vi.fn(),
    deleteAttachment: vi.fn(),
    createPrescription: vi.fn(),
    updatePatientClinicalWorkItem: vi.fn(),
}));

vi.mock('@/shared/ui', () => ({
    toast: {
        success: vi.fn(),
        error: vi.fn(),
        info: vi.fn(),
    },
}));

describe('usePatientRecordActions - handleFileUpload', () => {
    let refetchAttachments;
    const t = (key) => key;

    beforeEach(() => {
        vi.clearAllMocks();
        refetchAttachments = vi.fn();
    });

    const createHook = (patientId = 42) => {
        return renderHook(() =>
            usePatientRecordActions({
                id: patientId,
                patient: { id: patientId, name: 'Test Patient' },
                navigate: vi.fn(),
                t,
                refetchPatient: vi.fn(),
                refetchAttachments,
                refetchHistory: vi.fn(),
                refetchWorkspace: vi.fn(),
                createPaymentMutate: vi.fn(),
                deletePaymentMutate: vi.fn(),
                setIsEditPatientOpen: vi.fn(),
                setIsPaymentModalOpen: vi.fn(),
                setIsTreatmentSheetOpen: vi.fn(),
                setIsRxModalOpen: vi.fn(),
                setEditingTreatmentId: vi.fn(),
                setNewTreatment: vi.fn(),
                getInitialTreatment: vi.fn(),
            })
        );
    };

    it('uploads file, triggers refetch, and clears input value on success', async () => {
        uploadAttachment.mockResolvedValueOnce({ id: 10, filename: 'xray.png' });
        const { result } = createHook(42);

        const mockFile = new File(['dummy content'], 'xray.png', { type: 'image/png' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'C:\\fakepath\\xray.png',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(uploadAttachment).toHaveBeenCalledWith(42, mockFile);
        expect(refetchAttachments).toHaveBeenCalledTimes(1);
        expect(mockEvent.target.value).toBe('');
        expect(toast.error).not.toHaveBeenCalled();
    });

    it('displays backend detail string on 400 validation error (e.g. file size exceeded)', async () => {
        const serverError = {
            response: {
                status: 400,
                data: { detail: 'حجم الملف (12 MB) يتجاوز الحد الأقصى (10 MB)' },
            },
        };
        uploadAttachment.mockRejectedValueOnce(serverError);
        const { result } = createHook(42);

        const mockFile = new File(['too large'], 'large.png', { type: 'image/png' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'C:\\fakepath\\large.png',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(toast.error).toHaveBeenCalledWith('حجم الملف (12 MB) يتجاوز الحد الأقصى (10 MB)');
        expect(mockEvent.target.value).toBe('');
    });

    it('displays first error msg when detail is an array (e.g. FastAPI 422)', async () => {
        const validationError = {
            response: {
                status: 422,
                data: {
                    detail: [{ loc: ['body', 'file'], msg: 'Field required', type: 'value_error' }],
                },
            },
        };
        uploadAttachment.mockRejectedValueOnce(validationError);
        const { result } = createHook(42);

        const mockFile = new File(['content'], 'file.pdf', { type: 'application/pdf' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'file.pdf',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(toast.error).toHaveBeenCalledWith('Field required');
        expect(mockEvent.target.value).toBe('');
    });

    it('displays response message when present and detail is omitted', async () => {
        const errorWithMessage = {
            response: {
                status: 400,
                data: { message: 'نوع الملف غير مدعوم' },
            },
        };
        uploadAttachment.mockRejectedValueOnce(errorWithMessage);
        const { result } = createHook(42);

        const mockFile = new File(['content'], 'file.xyz', { type: 'application/octet-stream' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'file.xyz',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(toast.error).toHaveBeenCalledWith('نوع الملف غير مدعوم');
    });

    it('falls back to translated upload_fail when server provides no specific message', async () => {
        uploadAttachment.mockRejectedValueOnce(new Error('Network Error'));
        const { result } = createHook(42);

        const mockFile = new File(['content'], 'test.png', { type: 'image/png' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'test.png',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(toast.error).toHaveBeenCalledWith('patient_details.alerts.upload_fail');
        expect(mockEvent.target.value).toBe('');
    });

    it('does nothing when no file is selected', async () => {
        const { result } = createHook(42);
        const mockEvent = { target: { files: [] } };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(uploadAttachment).not.toHaveBeenCalled();
        expect(toast.error).not.toHaveBeenCalled();
    });
});

describe('usePatientRecordActions - offline-created patient (temp id)', () => {
    const t = (key) => key;
    const TEMP_ID = 'offline:q-p1';

    beforeEach(() => {
        vi.clearAllMocks();
        vi.spyOn(window, 'confirm').mockReturnValue(true);
        vi.spyOn(window, 'open').mockReturnValue(null);
    });

    const createHook = (patientId) => {
        const createPaymentMutate = vi.fn().mockResolvedValue({ data: { id: 1 } });
        const deletePaymentMutate = vi.fn().mockResolvedValue({});
        const hook = renderHook(() =>
            usePatientRecordActions({
                id: patientId,
                patient: { id: patientId, name: 'Offline Patient' },
                navigate: vi.fn(),
                t,
                refetchPatient: vi.fn(),
                refetchAttachments: vi.fn(),
                refetchHistory: vi.fn(),
                refetchWorkspace: vi.fn(),
                createPaymentMutate,
                deletePaymentMutate,
                setIsEditPatientOpen: vi.fn(),
                setIsPaymentModalOpen: vi.fn(),
                setIsTreatmentSheetOpen: vi.fn(),
                setIsRxModalOpen: vi.fn(),
                setEditingTreatmentId: vi.fn(),
                setNewTreatment: vi.fn(),
                getInitialTreatment: vi.fn(),
            })
        );
        return { ...hook, createPaymentMutate, deletePaymentMutate };
    };

    it('handleSavePayment keeps the temp id (no parseInt NaN)', async () => {
        const { result, createPaymentMutate } = createHook(TEMP_ID);
        await act(async () => {
            await result.current.handleSavePayment({ amount: 100 });
        });
        expect(createPaymentMutate).toHaveBeenCalledWith({ amount: 100, patient_id: TEMP_ID });
        // parseInt('offline:q-p1', 10) is NaN — the old code sent null.
        expect(createPaymentMutate.mock.calls[0][0].patient_id).not.toBeNull();
        expect(Number.isNaN(createPaymentMutate.mock.calls[0][0].patient_id)).toBe(false);
    });

    it('handleSavePayment still sends an int for a real patient id', async () => {
        const { result, createPaymentMutate } = createHook(42);
        await act(async () => {
            await result.current.handleSavePayment({ amount: 100 });
        });
        expect(createPaymentMutate).toHaveBeenCalledWith({ amount: 100, patient_id: 42 });
    });

    it('handleDeletePayment keeps the temp id', async () => {
        const { result, deletePaymentMutate } = createHook(TEMP_ID);
        await act(async () => {
            await result.current.handleDeletePayment(7);
        });
        expect(deletePaymentMutate).toHaveBeenCalledWith({ paymentId: 7, patientId: TEMP_ID });
    });

    it('handleSaveRx keeps the temp id', async () => {
        createPrescription.mockResolvedValueOnce({ data: { id: 99 } });
        const { result } = createHook(TEMP_ID);
        await act(async () => {
            await result.current.handlePrintRx({ drugs: [{ name: 'x' }], notes: '' });
        });
        expect(createPrescription).toHaveBeenCalledWith(expect.objectContaining({ patient_id: TEMP_ID }));
    });
});
