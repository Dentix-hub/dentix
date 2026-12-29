import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import EditPatientModal from '@/features/patients/modals/EditPatientModal';

let mockRole = 'doctor';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

vi.mock('@/store/auth.store', () => ({
    useAuthStore: (selector) => selector({ user: { role: mockRole } }),
}));

vi.mock('@/api', () => ({
    getDoctors: vi.fn().mockResolvedValue({ data: [] }),
    getPriceLists: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('@/shared/ui/PriceListSelector', () => ({
    default: ({ value, onChange }) => (
        <select
            data-testid="price-list-selector"
            value={value === null || value === undefined ? '' : String(value)}
            onChange={(e) => {
                const v = e.target.value;
                onChange(v ? Number.parseInt(v, 10) : null);
            }}
        >
            <option value="">Default</option>
        </select>
    ),
}));

describe('EditPatientModal PR-09 (T-027)', () => {
    let queryClient;

    beforeEach(() => {
        vi.clearAllMocks();
        mockRole = 'doctor';
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
    });

    const renderModal = (props) =>
        render(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} />
            </QueryClientProvider>,
        );

    it('sends version and preserves unsaved edits when server returns 409 conflict', async () => {
        const conflictErr = new Error('Patient record was modified by another user.');
        conflictErr.response = {
            status: 409,
            data: {
                detail: {
                    code: 'patient_version_conflict',
                    message: 'Patient record was modified by another user.',
                },
            },
        };
        const onSave = vi.fn().mockRejectedValue(conflictErr);

        const { rerender } = renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        const phoneInput = screen.getByDisplayValue('01011111111');
        fireEvent.change(phoneInput, { target: { value: '01099999999' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onSave.mock.calls[0][0].version).toBe(2);
        expect(onSave.mock.calls[0][0].phone).toBe('01099999999');

        await waitFor(() => {
            expect(screen.getByRole('alert')).toBeInTheDocument();
        });

        // Rerendering with updated initialData prop must NOT wipe unsaved user edits while modal stays open.
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={onSave}
                    initialData={{
                        id: 10,
                        version: 3,
                        name: 'Ali',
                        phone: '01011111111',
                        medical_history: 'Updated allergy',
                    }}
                />
            </QueryClientProvider>,
        );
        expect(screen.getByDisplayValue('01099999999')).toBeInTheDocument();
    });

    it('hides medical_history and omits it from payload for receptionist role', async () => {
        mockRole = 'receptionist';
        const onSave = vi.fn().mockResolvedValue({});

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        expect(screen.queryByLabelText('patients.form.medical_history')).not.toBeInTheDocument();

        fireEvent.change(screen.getByDisplayValue('01011111111'), {
            target: { value: '01088888888' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        const payload = onSave.mock.calls[0][0];
        expect(payload).toEqual({
            version: 2,
            phone: '01088888888',
        });
        expect('medical_history' in payload).toBe(false);
    });

    it('pins original version on background refetch and requires explicit reload review on 409', async () => {
        const conflictErr = new Error('Conflict');
        conflictErr.response = {
            status: 409,
            data: {
                detail: {
                    code: 'patient_version_conflict',
                    message: 'Patient record was modified by another user.',
                    current_version: 3,
                },
            },
        };
        const onSave = vi.fn()
            .mockRejectedValueOnce(conflictErr)
            .mockResolvedValueOnce({});
        const onReloadLatest = vi.fn().mockResolvedValue({
            data: {
                id: 10,
                version: 3,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Severe Penicillin allergy',
            },
        });

        const { rerender } = renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            onReloadLatest,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        fireEvent.change(screen.getByLabelText('patients.form.medical_history'), {
            target: { value: 'Draft latex allergy' },
        });

        // Background refetch updates initialData to v3; dirty input AND original version=2 must remain pinned.
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={onSave}
                    onReloadLatest={onReloadLatest}
                    initialData={{
                        id: 10,
                        version: 3,
                        name: 'Ali',
                        phone: '01011111111',
                        medical_history: 'Severe Penicillin allergy',
                    }}
                />
            </QueryClientProvider>,
        );

        expect(screen.getByLabelText('patients.form.medical_history')).toHaveValue('Draft latex allergy');
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onSave.mock.calls[0][0]).toEqual({
            medical_history: 'Draft latex allergy',
            version: 2,
        });

        // Conflict banner and explicit reload button shown; no auto-retry.
        await waitFor(() => {
            expect(screen.getByTestId('patient-version-conflict-banner')).toBeInTheDocument();
        });
        expect(screen.getByLabelText('patients.form.medical_history')).toHaveValue('Draft latex allergy');

        fireEvent.click(screen.getByTestId('patient-conflict-reload-btn'));
        await waitFor(() => {
            expect(screen.getByTestId('patient-conflict-draft-review')).toBeInTheDocument();
        });
        expect(onReloadLatest).toHaveBeenCalledTimes(1);
        expect(onSave).toHaveBeenCalledTimes(1);
        expect(screen.getByLabelText('patients.form.medical_history')).toHaveValue('Severe Penicillin allergy');
        expect(screen.getByTestId('patient-conflict-draft-review')).toHaveTextContent('Draft latex allergy');

        // Explicit subsequent phone edit sends dirty-only payload with newly reloaded version 3.
        fireEvent.change(screen.getByDisplayValue('01011111111'), {
            target: { value: '01077776666' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(2);
        });
        expect(onSave.mock.calls[1][0]).toEqual({
            phone: '01077776666',
            version: 3,
        });
    });

    it('preserves intentional clear of medical_history for clinical role', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: {
                id: 10,
                version: 4,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        fireEvent.change(screen.getByLabelText('patients.form.medical_history'), {
            target: { value: '' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onSave.mock.calls[0][0]).toEqual({
            medical_history: '',
            version: 4,
        });
    });

    it('omits untouched medical_history and sends no request when nothing changed', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();
        renderModal({
            isOpen: true,
            onClose,
            onSave,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        await waitFor(() => {
            expect(onClose).toHaveBeenCalledTimes(1);
        });
        expect(onSave).not.toHaveBeenCalled();
    });

    it.each(['reopen', 'switch', 'typing'])(
        'guards active draft and baseline during deferred reload (%s)',
        async (mode) => {
            const { act } = await import('@testing-library/react');
            let finish;
            const pending = new Promise((resolve) => {
                finish = resolve;
            });
            const patient = {
                id: 10,
                version: 1,
                name: 'First',
                phone: '01011111111',
                medical_history: 'A history',
            };
            const onSave = vi.fn().mockRejectedValue({
                response: {
                    status: 409,
                    data: {
                        detail: {
                            code: 'patient_version_conflict',
                            current_version: 2,
                        },
                    },
                },
            });
            const props = {
                isOpen: true,
                initialData: patient,
                onClose: vi.fn(),
                onReloadLatest: () => pending,
                onSave,
            };

            const { rerender } = renderModal(props);
            fireEvent.change(screen.getByDisplayValue(patient.phone), {
                target: { value: '01099999999' },
            });
            fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
            fireEvent.click(await screen.findByTestId('patient-conflict-reload-btn'));

            const renderProps = (p) =>
                rerender(
                    <QueryClientProvider client={queryClient}>
                        <EditPatientModal {...p} />
                    </QueryClientProvider>,
                );

            if (mode === 'reopen') {
                renderProps({ ...props, isOpen: false });
                renderProps(props);
            }
            if (mode === 'switch') {
                renderProps({
                    ...props,
                    initialData: { id: 11, name: 'Second', phone: '01022222222', version: 2 },
                });
            }

            const input = screen.getByDisplayValue(
                mode === 'switch' ? '01022222222' : mode === 'reopen' ? patient.phone : '01099999999',
            );

            if (mode === 'typing') {
                // UX defense-in-depth: controls are locked while reload is pending.
                expect(input).toBeDisabled();
                expect(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' })).toBeDisabled();
            } else {
                // Reopened / switched modal must NOT have a stuck loading flag.
                expect(input).not.toBeDisabled();
            }

            // Defense-in-depth: even a synthetic change fired during pending reload must win over stale completion.
            fireEvent.change(input, { target: { value: '01033333333' } });

            await act(async () => {
                finish({
                    data: {
                        ...patient,
                        phone: '01044444444',
                        medical_history: 'Stale reloaded history',
                        version: 2,
                    },
                });
                await pending;
            });

            expect(input.value).toBe('01033333333');
            expect(screen.queryByTestId('patient-conflict-draft-review')).not.toBeInTheDocument();

            // Verify baseline version was NOT overwritten by the stale reload.
            onSave.mockResolvedValueOnce({});
            fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
            await waitFor(() => {
                expect(onSave).toHaveBeenCalledTimes(2);
            });
            expect(onSave.mock.calls[1][0]).toEqual({
                phone: '01033333333',
                version: mode === 'switch' ? 2 : 1,
            });
        },
    );

    it('ignores rejected deferred reload after reopen without setting error on the new session', async () => {
        const { act } = await import('@testing-library/react');
        let rejectPending;
        const pending = new Promise((_, reject) => {
            rejectPending = reject;
        });
        const patient = { id: 10, version: 1, name: 'First', phone: '01011111111' };
        const props = {
            isOpen: true,
            initialData: patient,
            onClose: vi.fn(),
            onReloadLatest: () => pending,
            onSave: vi.fn().mockRejectedValue({
                response: { status: 409, data: { detail: { code: 'patient_version_conflict', current_version: 2 } } },
            }),
        };

        const { rerender } = renderModal(props);
        fireEvent.change(screen.getByDisplayValue('01011111111'), { target: { value: '01099999999' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        fireEvent.click(await screen.findByTestId('patient-conflict-reload-btn'));

        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} isOpen={false} />
            </QueryClientProvider>,
        );
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} isOpen={true} />
            </QueryClientProvider>,
        );

        await act(async () => {
            rejectPending(new Error('Obsolete reload error'));
            await pending.catch(() => {});
        });

        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.getByDisplayValue('01011111111')).not.toBeDisabled();
    });

    it.each([
        ['wrong patient id', { id: 999, version: 2, name: 'Wrong', phone: '01055555555', medical_history: 'Wrong allergy' }],
        ['missing version', { id: 10, name: 'Ali', phone: '01055555555', medical_history: 'Updated allergy' }],
        ['malformed payload', null],
    ])('rejects %s reload payload without overwriting draft or baseline', async (_label, badPayload) => {
        const onSave = vi.fn().mockRejectedValueOnce({
            response: { status: 409, data: { detail: { code: 'patient_version_conflict', current_version: 2 } } },
        }).mockResolvedValueOnce({});
        const onReloadLatest = vi.fn().mockResolvedValue({ data: badPayload });

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            onReloadLatest,
            initialData: {
                id: 10,
                version: 1,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        fireEvent.change(screen.getByLabelText('patients.form.medical_history'), {
            target: { value: 'Draft latex allergy' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        fireEvent.click(await screen.findByTestId('patient-conflict-reload-btn'));

        await waitFor(() => {
            expect(
                screen.getByText('Could not verify the reloaded patient record. Your draft and original version were kept unchanged.'),
            ).toBeInTheDocument();
        });
        expect(screen.getByLabelText('patients.form.medical_history')).toHaveValue('Draft latex allergy');
        expect(screen.getByTestId('patient-version-conflict-banner')).toBeInTheDocument();
        expect(screen.queryByTestId('patient-conflict-draft-review')).not.toBeInTheDocument();

        // Original baseline version=1 must remain pinned.
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(2);
        });
        expect(onSave.mock.calls[1][0]).toEqual({
            medical_history: 'Draft latex allergy',
            version: 1,
        });
    });

    it('preserves unresolved prior draft across a second conflict and second reload', async () => {
        const make409 = (ver) => ({
            response: { status: 409, data: { detail: { code: 'patient_version_conflict', current_version: ver } } },
        });
        const onSave = vi.fn()
            .mockRejectedValueOnce(make409(2))
            .mockRejectedValueOnce(make409(3));
        const onReloadLatest = vi.fn()
            .mockResolvedValueOnce({
                data: { id: 10, version: 2, name: 'Ali', phone: '01011111111', medical_history: 'Server v2 allergy' },
            })
            .mockResolvedValueOnce({
                data: { id: 10, version: 3, name: 'Ali', phone: '01088887777', medical_history: 'Server v3 allergy' },
            });

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            onReloadLatest,
            initialData: { id: 10, version: 1, name: 'Ali', phone: '01011111111', medical_history: '' },
        });

        fireEvent.change(screen.getByLabelText('patients.form.medical_history'), { target: { value: 'Draft latex allergy' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        fireEvent.click(await screen.findByTestId('patient-conflict-reload-btn'));
        await waitFor(() => {
            expect(screen.getByTestId('patient-conflict-draft-review')).toHaveTextContent('Draft latex allergy');
        });

        fireEvent.change(screen.getByDisplayValue('01011111111'), { target: { value: '01099990000' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        fireEvent.click(await screen.findByTestId('patient-conflict-reload-btn'));

        await waitFor(() => {
            expect(screen.getByLabelText('patients.form.medical_history')).toHaveValue('Server v3 allergy');
        });
        const review = screen.getByTestId('patient-conflict-draft-review');
        expect(review).toHaveTextContent('Draft latex allergy');
        expect(review).toHaveTextContent('01099990000');
    });

    it('ignores delayed save resolution after close/reopen same id or patient switch', async () => {
        const { act } = await import('@testing-library/react');
        let finishSave;
        const slowSave = new Promise((resolve) => {
            finishSave = resolve;
        });
        const onSave = vi.fn().mockReturnValueOnce(slowSave);
        const props = {
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: { id: 10, version: 1, name: 'First', phone: '01011111111', medical_history: 'Allergy' },
        };
        const { rerender } = renderModal(props);
        fireEvent.change(screen.getByDisplayValue('01011111111'), { target: { value: '01099999999' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        expect(onSave).toHaveBeenCalledTimes(1);

        // Close and reopen same patient ID while save is still in flight.
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} isOpen={false} />
            </QueryClientProvider>,
        );
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} isOpen={true} />
            </QueryClientProvider>,
        );
        expect(screen.getByDisplayValue('01011111111')).not.toBeDisabled();

        // Resolving obsolete save must not mutate the reopened modal or leave flags stuck.
        await act(async () => {
            finishSave({});
            await slowSave;
        });
        expect(screen.getByDisplayValue('01011111111')).not.toBeDisabled();
    });

    it('prevents reload and submit from racing each other while a save is pending', async () => {
        const { act } = await import('@testing-library/react');
        let finishSecondSave;
        const secondSave = new Promise((resolve) => {
            finishSecondSave = resolve;
        });
        const onSave = vi.fn()
            .mockRejectedValueOnce({
                response: { status: 409, data: { detail: { code: 'patient_version_conflict', current_version: 2 } } },
            })
            .mockReturnValueOnce(secondSave);
        const onReloadLatest = vi.fn().mockResolvedValue({
            data: { id: 10, version: 2, name: 'Ali', phone: '01011111111' },
        });

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            onReloadLatest,
            initialData: { id: 10, version: 1, name: 'Ali', phone: '01011111111' },
        });

        fireEvent.change(screen.getByDisplayValue('01011111111'), { target: { value: '01099999999' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        const reloadBtn = await screen.findByTestId('patient-conflict-reload-btn');

        // Start a second save; reload button must be disabled and clicking it must be ignored.
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));
        expect(reloadBtn).toBeDisabled();
        fireEvent.click(reloadBtn);
        expect(onReloadLatest).not.toHaveBeenCalled();

        await act(async () => {
            finishSecondSave({});
            await secondSave;
        });
    });
});
