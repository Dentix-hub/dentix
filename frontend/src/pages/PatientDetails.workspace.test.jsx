import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import PatientDetails from './PatientDetails';

const { mockDeleteTreatment, mockUsePatientTreatments, mockAuthState, mockSearchState } = vi.hoisted(() => ({
    mockDeleteTreatment: vi.fn(),
    mockUsePatientTreatments: vi.fn(),
    mockAuthState: { user: { role: 'super_admin' } },
    mockSearchState: { search: '' },
}));

vi.mock('../api', async (importOriginal) => ({
    ...(await importOriginal()),
    deleteTreatment: mockDeleteTreatment,
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, options) => {
            let res = typeof fallback === 'string' ? fallback : key;
            if (options && typeof options === 'object') {
                Object.entries(options).forEach(([k, v]) => {
                    res = res.replace(new RegExp(`{{${k}}}`, 'g'), v);
                });
            }
            return res;
        },
        i18n: { language: 'en' },
    }),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: mockAuthState.user }),
}));

vi.mock('@/store/auth.store', () => {
    const fn = (selector) => (selector ? selector({ user: mockAuthState.user }) : { user: mockAuthState.user });
    fn.getState = () => ({ user: mockAuthState.user });
    fn.subscribe = vi.fn();
    return { useAuthStore: fn };
});

vi.mock('react-router-dom', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useParams: () => ({ id: '123' }),
        useSearchParams: () => [new URLSearchParams(mockSearchState.search), vi.fn()],
        useNavigate: () => vi.fn(),
    };
});

vi.mock('@/shared/context/ProceduresContext', () => ({
    useProcedures: () => ({ procedures: [] }),
}));

vi.mock('@/features/patients/modals/EditPatientModal.jsx', () => ({
    default: () => null,
}));

vi.mock('@/features/clinical-chart/components/QuickTreatmentSheet', () => ({
    default: ({ isOpen, initialData }) => (
        isOpen ? <div data-testid="treatment-modal-tooth">{initialData?.tooth_number}</div> : null
    ),
}));

vi.mock('@/shared/ui/modals/PrescriptionModal', () => ({
    default: () => null,
}));

vi.mock('@/shared/ui/modals/PaymentModal', () => ({
    default: () => null,
}));

const mockUseTreatmentOperations = vi.fn(() => ({
    handleSaveTreatment: vi.fn(),
}));

vi.mock('@/features/patients/hooks/useTreatmentOperations', () => ({
    useTreatmentOperations: (...args) => mockUseTreatmentOperations(...args),
}));

const mockUsePatientClinicalWorkspace = vi.fn();
const mockUsePatientTeeth = vi.fn();

vi.mock('@/hooks/usePatientDetails', () => ({
    usePatient: () => ({
        data: { id: 123, name: 'Alice Patient', default_price_list_id: null },
        isLoading: false,
    }),
    usePatientTeeth: (...args) => {
        mockUsePatientTeeth(...args);
        return {
            data: {},
            isLoading: false,
            refetch: vi.fn(),
        };
    },
    usePatientClinicalWorkspace: (...args) => mockUsePatientClinicalWorkspace(...args),
    usePatientTreatments: (...args) => mockUsePatientTreatments(...args),
    usePatientPayments: () => ({
        data: [],
        isLoading: false,
    }),
    usePatientAttachments: () => ({
        data: [],
        isLoading: false,
        refetch: vi.fn(),
    }),
    usePatientLabOrders: () => ({
        data: [],
        isLoading: false,
        refetch: vi.fn(),
    }),
    usePatientClinicalAttachmentLinks: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useCreateClinicalAttachmentLink: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useDeleteClinicalAttachmentLink: () => ({ mutateAsync: vi.fn(), isPending: false }),
    usePatientCareSessions: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useCreatePayment: () => ({ mutate: vi.fn() }),
    useVoidPayment: () => ({ mutateAsync: vi.fn() }),
    useDeletePayment: () => ({ mutate: vi.fn() }),
    useTenantFeatures: () => ({ data: [], isLoading: false }),
    usePatientClinicalPlans: () => ({ data: [], isLoading: false }),
    useActiveCareSession: () => ({ data: null, isLoading: false, refetch: vi.fn() }),
    useResumableCareSession: () => ({ data: { has_resumable: false, items: [] }, isLoading: false, refetch: vi.fn() }),
    useStartCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useFinishCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useTransitionCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUpdateCareSessionStep: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useApplyCareSessionTemplate: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useRecordCareObservation: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));


const renderPatientDetails = () => {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <PatientDetails />
            </MemoryRouter>
        </QueryClientProvider>,
    );
};

describe('PatientDetails Clinical Workspace Tab', () => {
    beforeEach(() => {
        mockAuthState.user = { role: 'super_admin' };
        mockSearchState.search = '';
        Object.defineProperty(window.HTMLElement.prototype, 'scrollIntoView', {
            configurable: true,
            value: vi.fn(),
        });
        mockDeleteTreatment.mockReset();
        mockUsePatientTreatments.mockReturnValue({
            data: [],
            isLoading: false,
            refetch: vi.fn(),
        });
    });

    it('renders loading skeleton when workspace snapshot is loading', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: null,
            isLoading: true,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        const { container } = renderPatientDetails();

        // Skeleton animation should be present, chart renderer absent
        const skeleton = container.querySelector('.animate-pulse');
        expect(skeleton).toBeInTheDocument();
        expect(container.querySelector('svg[data-layer="crown"]')).toBeNull();
    });

    it('renders error state with retry button and calls refetch on retry click', () => {
        const refetch = vi.fn();
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: null,
            isLoading: false,
            isError: true,
            error: { response: { data: { detail: 'Workspace service unavailable' } } },
            refetch,
        });

        renderPatientDetails();

        const errorBanner = screen.getByTestId('clinical-workspace-error');
        expect(errorBanner).toBeInTheDocument();
        expect(screen.getByText('Failed to load clinical workspace')).toBeInTheDocument();
        expect(screen.getByText('Workspace service unavailable')).toBeInTheDocument();

        const retryButton = screen.getByRole('button', { name: /Retry/i });
        fireEvent.click(retryButton);
        expect(refetch).toHaveBeenCalledTimes(1);
    });

    it('renders read mode badge, domain coverage tags, fallback banner, and empty state', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: {
                    teeth: 'COMPLETE',
                    treatments: 'PARTIAL',
                    sessions: 'UNCOVERED',
                },
                warnings: [],
                teeth: {},
                work_items: [],
                generated_at: '2026-09-08T12:00:00Z',
                effective_at: '2026-09-08T12:00:00Z',
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();

        // Read mode badge
        const readModeBadge = screen.getByTestId('clinical-workspace-read-mode');
        expect(readModeBadge).toBeInTheDocument();
        expect(readModeBadge.textContent).toBe('VNEXT_PRIMARY');

        // Coverage tags
        const coverageContainer = screen.getByTestId('clinical-workspace-coverage');
        expect(coverageContainer).toBeInTheDocument();
        expect(coverageContainer.textContent).toContain('teeth:COMPLETE');
        expect(coverageContainer.textContent).toContain('treatments:PARTIAL');
        expect(coverageContainer.textContent).toContain('sessions:UNCOVERED');

        // Fallback notice banner (treatments is PARTIAL)
        const fallbackBanner = screen.getByTestId('clinical-workspace-fallback-banner');
        expect(fallbackBanner).toBeInTheDocument();
        expect(fallbackBanner.textContent).toContain('عرض السجلات السريرية بمساهمة السجلات القديمة.');

        // Empty state banner
        const emptyBanner = screen.getByTestId('clinical-workspace-empty');
        expect(emptyBanner).toBeInTheDocument();
        expect(emptyBanner.textContent).toContain('لم يتم تسجيل أي إجراءات أو ملاحظات سريرية لهذا المريض حتى الآن.');
    });

    it('renders clinical warnings panel when unclassified warnings are present', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'SHADOW',
                coverage: {
                    teeth: 'COMPLETE',
                    treatments: 'COMPLETE',
                    sessions: 'COMPLETE',
                },
                warnings: [
                    {
                        code: 'UNSUPPORTED_CLINICAL_CODE',
                        message: "Unsupported legacy procedure 'Complete Denture' preserved as unclassified warning.",
                        source_kind: 'treatment',
                        source_id: 88,
                    },
                ],
                teeth: {
                    '16': {
                        tooth_key: '16',
                        procedures: [
                            {
                                visual_id: 've-16-rest',
                                code: 'REST_COMPOSITE',
                                phase: 'completed',
                                targets: [{ kind: 'tooth', tooth_key: '16' }],
                            },
                        ],
                    },
                },
                work_items: [],
                generated_at: '2026-09-08T12:00:00Z',
                effective_at: '2026-09-08T12:00:00Z',
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        const { container } = renderPatientDetails();

        // Read mode badge: SHADOW
        const readModeBadge = screen.getByTestId('clinical-workspace-read-mode');
        expect(readModeBadge.textContent).toBe('SHADOW');

        // Warnings panel
        const warningsPanel = screen.getByTestId('clinical-workspace-warnings');
        expect(warningsPanel).toBeInTheDocument();
        expect(warningsPanel.textContent).not.toContain('[UNSUPPORTED_CLINICAL_CODE]');
        expect(warningsPanel.textContent).not.toContain("Unsupported legacy procedure 'Complete Denture'");
        expect(container.querySelector('[data-code="UNSUPPORTED_CLINICAL_CODE"]')).toBeInTheDocument();

        // Chart renderer renders the 32 teeth
        const crowns = container.querySelectorAll('svg[data-layer="crown"]');
        expect(crowns).toHaveLength(32);
    });

    it('renders simplified Arabic warning summary and hides coverage/codes for non-admin', () => {
        mockAuthState.user = { role: 'doctor' };
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'SHADOW',
                coverage: {
                    teeth: 'COMPLETE',
                    treatments: 'COMPLETE',
                    sessions: 'COMPLETE',
                },
                warnings: [
                    {
                        code: 'UNSUPPORTED_CLINICAL_CODE',
                        message: "Unsupported legacy procedure 'Complete Denture' preserved as unclassified warning.",
                        source_kind: 'treatment',
                        source_id: 88,
                    },
                ],
                teeth: {},
                work_items: [],
                generated_at: '2026-09-08T12:00:00Z',
                effective_at: '2026-09-08T12:00:00Z',
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();

        const warningsPanel = screen.getByTestId('clinical-workspace-warnings');
        expect(warningsPanel).toBeInTheDocument();
        expect(warningsPanel.textContent).toContain('1 سجلات قديمة تحتاج مراجعة');
        expect(warningsPanel.textContent).not.toContain('[UNSUPPORTED_CLINICAL_CODE]');
        expect(screen.queryByTestId('clinical-workspace-coverage')).not.toBeInTheDocument();
        expect(screen.queryByTestId('clinical-workspace-fallback-banner')).not.toBeInTheDocument();
    });

    it('renders LEGACY_ONLY read mode correctly', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'LEGACY_ONLY',
                coverage: {
                    teeth: 'UNCOVERED',
                    treatments: 'UNCOVERED',
                    sessions: 'UNCOVERED',
                },
                warnings: [],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();

        const readModeBadge = screen.getByTestId('clinical-workspace-read-mode');
        expect(readModeBadge.textContent).toBe('LEGACY_ONLY');
    });

    it.each(['admin', 'doctor', null])(
        'does not render read-mode badge or migration diagnostics for non-super_admin role: %s',
        (role) => {
            mockAuthState.user = role ? { role } : null;
            mockUsePatientClinicalWorkspace.mockReturnValue({
                data: {
                    schema_version: 1,
                    projection_id: 'cws-snap-123',
                    patient_id: 123,
                    tenant_id: 1,
                    read_mode: 'VNEXT_PRIMARY',
                    coverage: {
                        teeth: 'COMPLETE',
                        treatments: 'PARTIAL',
                        sessions: 'UNCOVERED',
                    },
                    warnings: [
                        {
                            code: 'FALLBACK_DATA_ACTIVE',
                            message: 'Clinical chart is displaying records using legacy fallback.',
                        },
                    ],
                    teeth: {},
                    work_items: [],
                },
                isLoading: false,
                isError: false,
                error: null,
                refetch: vi.fn(),
            });

            renderPatientDetails();

            // Read mode badge MUST NOT render for non-super_admin
            expect(screen.queryByTestId('clinical-workspace-read-mode')).not.toBeInTheDocument();

            // Coverage and fallback banner MUST NOT render for non-super_admin
            expect(screen.queryByTestId('clinical-workspace-coverage')).not.toBeInTheDocument();
            expect(screen.queryByTestId('clinical-workspace-fallback-banner')).not.toBeInTheDocument();
        }
    );

    it('opens treatment entry with the renderer FDI tooth unchanged', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: { teeth: 'COMPLETE', treatments: 'PARTIAL', sessions: 'UNCOVERED' },
                warnings: [],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        const { container } = renderPatientDetails();
        const tooth16 = container.querySelector('svg[data-layer="crown"][data-tooth-key="16"]');
        expect(tooth16).not.toBeNull();

        fireEvent.click(tooth16);
        fireEvent.click(screen.getByTestId('record-treatment-button'));

        expect(screen.getByTestId('treatment-modal-tooth')).toHaveTextContent('UR6');
    });

    it('refreshes history and clinical workspace after deleting a treatment', async () => {
        const refetchWorkspace = vi.fn().mockResolvedValue({});
        const refetchHistory = vi.fn().mockResolvedValue({});
        mockDeleteTreatment.mockResolvedValue({});
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: { teeth: 'COMPLETE', treatments: 'PARTIAL', sessions: 'UNCOVERED' },
                warnings: [],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: refetchWorkspace,
        });
        mockUsePatientTreatments.mockReturnValue({
            data: [{
                id: 77,
                date: '2026-01-01T00:00:00Z',
                tooth_number: 16,
                diagnosis: 'Caries',
                procedure: 'Root canal',
                status: 'Done',
            }],
            isLoading: false,
            refetch: refetchHistory,
        });
        const confirmSpy = vi.spyOn(window, 'confirm');

        renderPatientDetails();
        fireEvent.click(screen.getByText('patients.tabs.history'));
        const procedure = await screen.findByText('Root canal');
        const rowButtons = within(procedure.closest('tr')).getAllByRole('button');
        fireEvent.click(rowButtons[1]);

        expect(await screen.findByText('patient_details.alerts.delete_treatment_confirm')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

        await waitFor(() => {
            expect(mockDeleteTreatment).toHaveBeenCalledWith(77);
            expect(refetchHistory).toHaveBeenCalledTimes(1);
            expect(refetchWorkspace).toHaveBeenCalledTimes(1);
        });
        expect(confirmSpy).not.toHaveBeenCalled();
        confirmSpy.mockRestore();
    });

    it('passes refetchWorkspace to useTreatmentOperations on mount', () => {
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: null,
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();

        expect(mockUseTreatmentOperations).toHaveBeenCalledWith(
            expect.objectContaining({
                refetchWorkspace: expect.any(Function),
            })
        );
    });

    it('does not render removed timeline tab and falls back ?tab=timeline deep link to chart', () => {
        mockSearchState.search = '?tab=timeline';
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-123',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: { teeth: 'COMPLETE', treatments: 'COMPLETE', sessions: 'COMPLETE' },
                warnings: [],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();

        expect(screen.queryByText('patients.tabs.timeline')).not.toBeInTheDocument();
        expect(screen.queryByText('الجدول الزمني')).not.toBeInTheDocument();
        expect(screen.getByTestId('clinical-workspace-read-mode')).toBeInTheDocument();
    });

    it('skips legacy usePatientTeeth fetch when VNEXT_PRIMARY teeth coverage is COMPLETE without fallback warnings', () => {
        mockUsePatientTeeth.mockClear();
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-complete',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: { teeth: 'COMPLETE', treatments: 'COMPLETE', sessions: 'COMPLETE' },
                warnings: [],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });

        renderPatientDetails();
        expect(mockUsePatientTeeth).toHaveBeenLastCalledWith('123', false);

        // FALLBACK_DATA_ACTIVE warning must re-enable legacy teeth fetch
        mockUsePatientTeeth.mockClear();
        mockUsePatientClinicalWorkspace.mockReturnValue({
            data: {
                schema_version: 1,
                projection_id: 'cws-snap-fallback',
                patient_id: 123,
                tenant_id: 1,
                read_mode: 'VNEXT_PRIMARY',
                coverage: { teeth: 'COMPLETE', treatments: 'COMPLETE', sessions: 'COMPLETE' },
                warnings: [{ code: 'FALLBACK_DATA_ACTIVE', message: 'Fallback active' }],
                teeth: {},
                work_items: [],
            },
            isLoading: false,
            isError: false,
            error: null,
            refetch: vi.fn(),
        });
        renderPatientDetails();
        expect(mockUsePatientTeeth).toHaveBeenLastCalledWith('123', true);
    });
});
