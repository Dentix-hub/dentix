import { renderHook, act } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { usePatientRecordActions } from './usePatientRecordActions';
import { toast } from '@/shared/ui';
import { updatePatient, uploadAttachment } from '@/api';

const mockDeleteTreatment = vi.fn();
const mockUpdatePatientClinicalWorkItem = vi.fn();

vi.mock('@/api', () => ({
    updatePatient: vi.fn(),
    deleteTreatment: (...args) => mockDeleteTreatment(...args),
    uploadAttachment: vi.fn(),
    deleteAttachment: vi.fn(),
    createPrescription: vi.fn(),
    updatePatientClinicalWorkItem: (...args) => mockUpdatePatientClinicalWorkItem(...args),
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

    it('displays detail.message when detail is a structured object (e.g. Google Drive required 503)', async () => {
        const structuredError = {
            response: {
                status: 503,
                data: {
                    detail: {
                        code: 'google_drive_storage_required',
                        message: 'يرجى ربط Google Drive للعيادة قبل رفع الملفات.',
                    },
                    message: 'Request error',
                },
            },
        };
        uploadAttachment.mockRejectedValueOnce(structuredError);
        const { result } = createHook(42);

        const mockFile = new File(['content'], 'xray.png', { type: 'image/png' });
        const mockEvent = {
            target: {
                files: [mockFile],
                value: 'xray.png',
            },
        };

        await act(async () => {
            await result.current.handleFileUpload(mockEvent);
        });

        expect(toast.error).toHaveBeenCalledWith('يرجى ربط Google Drive للعيادة قبل رفع الملفات.');
        expect(mockEvent.target.value).toBe('');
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

describe('usePatientRecordActions.handleRemoveWorkItemOrTreatment', () => {
    let queryClient;
    let refetchHistory;
    let refetchWorkspace;

    const createWrapper = () => {
        const Wrapper = ({ children }) => (
            <QueryClientProvider client={queryClient}>
                {children}
            </QueryClientProvider>
        );
        Wrapper.displayName = 'QueryClientWrapper';
        return Wrapper;
    };

    const renderActionsHook = () =>
        renderHook(
            () =>
                usePatientRecordActions({
                    id: '101',
                    patient: { id: 101 },
                    navigate: vi.fn(),
                    t: (_k, fallback) => (typeof fallback === 'string' ? fallback : _k),
                    refetchPatient: vi.fn(),
                    refetchAttachments: vi.fn(),
                    refetchHistory,
                    refetchWorkspace,
                    createPaymentMutate: vi.fn(),
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen: vi.fn(),
                    setIsPaymentModalOpen: vi.fn(),
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: () => ({}),
                }),
            { wrapper: createWrapper() },
        );

    beforeEach(() => {
        vi.clearAllMocks();
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        refetchHistory = vi.fn().mockResolvedValue({});
        refetchWorkspace = vi.fn().mockResolvedValue({});
        mockDeleteTreatment.mockResolvedValue({});
        mockUpdatePatientClinicalWorkItem.mockResolvedValue({});
    });

    it('calls deleteTreatment with treatmentId for an enriched work_item linked to a treatment', async () => {
        const { result } = renderActionsHook();
        await act(async () => {
            await result.current.handleRemoveWorkItemOrTreatment({
                id: 12,
                sourceType: 'work_item',
                workItemId: 12,
                treatmentId: 55,
            });
        });

        expect(mockDeleteTreatment).toHaveBeenCalledWith(55);
        expect(mockUpdatePatientClinicalWorkItem).not.toHaveBeenCalled();
        expect(refetchHistory).toHaveBeenCalledTimes(1);
        expect(refetchWorkspace).toHaveBeenCalledTimes(1);
        expect(toast.success).toHaveBeenCalledTimes(1);
    });

    it('shows error toast and does not fake success for ve-* visual-only items', async () => {
        const { result } = renderActionsHook();
        await act(async () => {
            await result.current.handleRemoveWorkItemOrTreatment({
                id: 've-legacy-ts-99',
                sourceType: 'visual_finding',
            });
        });

        expect(mockDeleteTreatment).not.toHaveBeenCalled();
        expect(mockUpdatePatientClinicalWorkItem).not.toHaveBeenCalled();
        expect(toast.error).toHaveBeenCalledTimes(1);
        expect(toast.success).not.toHaveBeenCalled();
    });

    it('cancels unlinked native work items via updatePatientClinicalWorkItem', async () => {
        const { result } = renderActionsHook();
        await act(async () => {
            await result.current.handleRemoveWorkItemOrTreatment({
                id: 77,
                sourceType: 'work_item',
                workItemId: 77,
            });
        });

        expect(mockUpdatePatientClinicalWorkItem).toHaveBeenCalledWith('101', 77, { status: 'cancelled' });
        expect(mockDeleteTreatment).not.toHaveBeenCalled();
        expect(toast.success).toHaveBeenCalledTimes(1);
    });
});

describe('usePatientRecordActions.handleSavePatient', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('rethrows 409 conflict error, keeps edit modal open, and formats structured detail', async () => {
        const conflictErr = new Error('Request failed with status code 409');
        conflictErr.response = {
            status: 409,
            data: {
                detail: {
                    code: 'patient_version_conflict',
                    message: 'Patient record was modified by another user. Reload and review before saving.',
                    current_version: 3,
                },
            },
        };
        updatePatient.mockRejectedValueOnce(conflictErr);
        const setIsEditPatientOpen = vi.fn();
        const refetchPatient = vi.fn();

        const { result } = renderHook(() =>
            usePatientRecordActions({
                id: '101',
                patient: { id: 101, version: 2 },
                navigate: vi.fn(),
                t: (k) => k,
                refetchPatient,
                refetchAttachments: vi.fn(),
                refetchHistory: vi.fn(),
                refetchWorkspace: vi.fn(),
                createPaymentMutate: vi.fn(),
                deletePaymentMutate: vi.fn(),
                setIsEditPatientOpen,
                setIsPaymentModalOpen: vi.fn(),
                setIsTreatmentSheetOpen: vi.fn(),
                setIsRxModalOpen: vi.fn(),
                setEditingTreatmentId: vi.fn(),
                setNewTreatment: vi.fn(),
                getInitialTreatment: () => ({}),
            }),
        );

        await expect(
            result.current.handleSavePatient({ phone: '01099998888', version: 2 }),
        ).rejects.toBe(conflictErr);

        expect(setIsEditPatientOpen).not.toHaveBeenCalled();
        expect(refetchPatient).not.toHaveBeenCalled();
        expect(toast.error).toHaveBeenCalledWith(
            'common.error: Patient record was modified by another user. Reload and review before saving.',
        );
    });

    it('does not close a newly reopened modal for the same patient when a slow save resolves', async () => {
        let resolveSave;
        const slowPromise = new Promise((resolve) => {
            resolveSave = resolve;
        });
        updatePatient.mockReturnValueOnce(slowPromise);

        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        queryClient.setQueryData(['patient', '101'], { id: 101, version: 1, phone: '01011111111' });
        const setIsEditPatientOpen = vi.fn();
        const refetchPatient = vi.fn().mockResolvedValue({});
        const editModalSessionTokenRef = { current: 1 };

        const wrapper = ({ children }) => (
            <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
        );
        const { result } = renderHook(
            () =>
                usePatientRecordActions({
                    id: '101',
                    patient: { id: 101, version: 1 },
                    navigate: vi.fn(),
                    t: (k) => k,
                    refetchPatient,
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate: vi.fn(),
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen,
                    editModalSessionTokenRef,
                    setIsPaymentModalOpen: vi.fn(),
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: () => ({}),
                }),
            { wrapper },
        );

        let savePromise;
        act(() => {
            savePromise = result.current.handleSavePatient({ phone: '01099998888', version: 1 });
        });

        // User closes and reopens EditPatientModal for the same patient while PUT is in flight.
        editModalSessionTokenRef.current = 3;

        await act(async () => {
            resolveSave({ data: { id: 101, version: 2, phone: '01099998888' } });
            await savePromise;
        });

        expect(setIsEditPatientOpen).not.toHaveBeenCalled();
        expect(queryClient.getQueryData(['patient', '101'])).toEqual({
            id: 101,
            version: 2,
            phone: '01099998888',
        });
    });

    it('updates only originating patient cache and never closes or refetches switched patient B', async () => {
        let resolveSave;
        const slowPromise = new Promise((resolve) => {
            resolveSave = resolve;
        });
        updatePatient.mockReturnValueOnce(slowPromise);

        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        queryClient.setQueryData(['patient', '101'], { id: 101, version: 1, phone: '01011111111' });
        queryClient.setQueryData(['patient', '102'], { id: 102, version: 5, name: 'Patient B' });
        const setIsEditPatientOpen = vi.fn();
        const refetchPatient = vi.fn().mockResolvedValue({});
        const editModalSessionTokenRef = { current: 1 };

        const wrapper = ({ children }) => (
            <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
        );
        const { result, rerender } = renderHook(
            ({ patientId }) =>
                usePatientRecordActions({
                    id: patientId,
                    patient: { id: Number(patientId), version: 1 },
                    navigate: vi.fn(),
                    t: (k) => k,
                    refetchPatient,
                    refetchAttachments: vi.fn(),
                    refetchHistory: vi.fn(),
                    refetchWorkspace: vi.fn(),
                    createPaymentMutate: vi.fn(),
                    deletePaymentMutate: vi.fn(),
                    setIsEditPatientOpen,
                    editModalSessionTokenRef,
                    setIsPaymentModalOpen: vi.fn(),
                    setIsTreatmentSheetOpen: vi.fn(),
                    setIsRxModalOpen: vi.fn(),
                    setEditingTreatmentId: vi.fn(),
                    setNewTreatment: vi.fn(),
                    getInitialTreatment: () => ({}),
                }),
            { wrapper, initialProps: { patientId: '101' } },
        );

        let savePromise;
        act(() => {
            savePromise = result.current.handleSavePatient({ phone: '01077776666', version: 1 });
        });

        // Switch active patient A(101) -> B(102) while save for A is still in flight.
        editModalSessionTokenRef.current = 2;
        rerender({ patientId: '102' });

        await act(async () => {
            resolveSave({ data: { id: 101, version: 2, phone: '01077776666' } });
            await savePromise;
        });

        expect(setIsEditPatientOpen).not.toHaveBeenCalled();
        expect(refetchPatient).not.toHaveBeenCalled();
        expect(queryClient.getQueryData(['patient', '101'])).toEqual({
            id: 101,
            version: 2,
            phone: '01077776666',
        });
        expect(queryClient.getQueryData(['patient', '102'])).toEqual({
            id: 102,
            version: 5,
            name: 'Patient B',
        });
    });
});
