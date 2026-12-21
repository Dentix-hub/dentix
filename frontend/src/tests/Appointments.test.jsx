/**
 * Appointments Page Tests
 * Verifies page rendering and modal interactions against the current hook architecture.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import Appointments from '@/pages/Appointments';
import { toast } from '@/shared/ui';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => fallback || key,
        i18n: { language: 'ar', changeLanguage: vi.fn() },
    }),
}));

const searchParamsState = vi.hoisted(() => ({
    current: new URLSearchParams(),
    setSearchParams: vi.fn((updater) => {
        if (typeof updater === 'function') {
            searchParamsState.current = updater(searchParamsState.current);
        } else {
            searchParamsState.current = new URLSearchParams(updater);
        }
    }),
}));

vi.mock('react-router-dom', () => ({
    useSearchParams: () => [searchParamsState.current, searchParamsState.setSearchParams],
}));

vi.mock('@/features/appointments/FollowUpDashboard', () => ({
    default: () => <div data-testid="follow-up-dashboard" />,
}));

const mockDoctors = vi.hoisted(() => [
    { id: 10, name: 'Dr. Smith' },
]);

vi.mock('@tanstack/react-query', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useQuery: () => ({ data: mockDoctors, isLoading: false }),
        useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    };
});

vi.mock('@/api/admin', () => ({
    getDoctors: vi.fn(() => Promise.resolve({ data: [...mockDoctors] })),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({
        user: { id: 1, role: 'admin', tenant_id: 1 },
    }),
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: {
            loading: vi.fn().mockReturnValue('toast-id'),
            success: vi.fn(),
            error: vi.fn(),
        },
    };
});

// Keep this page test focused on Dentix behavior rather than FullCalendar internals.
// The real calendar owns observers/listeners/timers that are irrelevant to these unit assertions.
// The adapter contract (onEventClick receives the appointment) is exercised here; the
// actual FullCalendar click/tap path is covered by the focused Playwright spec.
vi.mock('@/shared/ui/WeeklyCalendar', () => ({
    default: ({ appointments = [], onEventClick }) => (
        <div data-testid="weekly-calendar">
            {appointments.map((appt) => (
                <button
                    key={appt.id}
                    type="button"
                    data-testid={`calendar-event-${appt.id}`}
                    onClick={() => onEventClick?.(appt)}
                >
                    {appt.patient_name}
                </button>
            ))}
        </div>
    ),
}));

const mockAlertsState = vi.hoisted(() => ({
    current: new Map(),
}));

vi.mock('@/hooks/useUpcomingLabAlerts', () => ({
    useUpcomingLabAlerts: () => ({
        alertsByAppointmentId: mockAlertsState.current,
        alerts: [],
    }),
}));

const mockAppointments = [
    { id: 1, patient_id: 101, patient_name: 'Patient A', doctor_name: 'Dr. Smith', status: 'Scheduled', date_time: '2026-02-10T10:00:00', notes: 'Checkup' },
    { id: 2, patient_id: 102, patient_name: 'Patient B', doctor_name: 'Dr. Jones', status: 'Completed', date_time: '2026-02-10T11:00:00', notes: 'Filling' }
];

const mockUpdateMutateAsync = vi.fn();
const mockRefetch = vi.fn();

vi.mock('@/hooks/useAppointments', () => ({
    useAppointments: () => ({
        data: mockAppointments,
        appointments: mockAppointments,
        isLoading: false,
        error: null,
        refetch: mockRefetch,
    }),
    useUpdateAppointmentStatus: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUpdateAppointment: () => ({ mutateAsync: mockUpdateMutateAsync, isPending: false }),
    useNextVisitRequests: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useScheduleNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useCancelNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock('@/hooks/usePatients', () => ({
    usePatients: () => ({
        data: [
            { id: 101, name: 'Patient A' },
            { id: 102, name: 'Patient B' },
        ],
        patients: [
            { id: 101, name: 'Patient A' },
            { id: 102, name: 'Patient B' },
        ],
        isLoading: false,
        refetch: vi.fn()
    }),
    useSearchPatients: () => ({
        data: [],
        isLoading: false,
        isFetching: false,
        isError: false,
        error: null,
    }),
    useCreatePatient: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

describe('Appointments Page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        searchParamsState.current = new URLSearchParams();
        mockAlertsState.current = new Map();
        mockUpdateMutateAsync.mockResolvedValue({ data: { success: true } });
    });

    it('renders the appointments page and calendar view', () => {
        render(<Appointments />);
        expect(screen.getByRole('heading', { name: 'appointments.title', level: 1 })).toBeInTheDocument();
        expect(screen.getByTestId('weekly-calendar')).toBeInTheDocument();
    });

    it('opens the new appointment flow', () => {
        render(<Appointments />);
        fireEvent.click(screen.getByText('appointments.new_booking'));
        expect(screen.getByText('appointments.form.title')).toBeInTheDocument();
    });

    it('switches to list view and opens edit appointment modal', async () => {
        render(<Appointments />);
        // Switch to list view
        const listButton = screen.getByTitle('appointments.view.list');
        fireEvent.click(listButton);

        // Find Edit buttons
        const editButtons = screen.getAllByLabelText('appointments.actions.edit');
        expect(editButtons.length).toBeGreaterThan(0);
        fireEvent.click(editButtons[0]);

        // Edit modal should open
        expect(screen.getByText('appointments.edit_form.title')).toBeInTheDocument();

        // Submit edit
        const saveButton = screen.getByText('appointments.edit_form.save_btn');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(mockUpdateMutateAsync).toHaveBeenCalledWith(
                expect.objectContaining({
                    id: 1,
                    data: expect.objectContaining({
                        duration_minutes: 30,
                    }),
                })
            );
        });
    });

    it('opens the matching edit modal for each calendar event and closes without mutating', async () => {
        render(<Appointments />);

        fireEvent.click(screen.getByTestId('calendar-event-1'));
        let dialog = screen.getByRole('dialog');
        expect(within(dialog).getByText('appointments.edit_form.title')).toBeInTheDocument();
        expect(within(dialog).getByText('Patient A')).toBeInTheDocument();
        expect(within(dialog).getByDisplayValue('Checkup')).toBeInTheDocument();
        fireEvent.click(within(dialog).getByText('appointments.edit_form.cancel_btn'));
        await waitFor(() => {
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        });

        fireEvent.click(screen.getByTestId('calendar-event-2'));
        dialog = screen.getByRole('dialog');
        expect(within(dialog).getByText('appointments.edit_form.title')).toBeInTheDocument();
        expect(within(dialog).getByText('Patient B')).toBeInTheDocument();
        expect(within(dialog).getByDisplayValue('Filling')).toBeInTheDocument();
        fireEvent.click(within(dialog).getByText('appointments.edit_form.cancel_btn'));
        await waitFor(() => {
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        });

        expect(mockUpdateMutateAsync).not.toHaveBeenCalled();
    });

    it('saves a calendar-opened appointment exactly once for the selected record', async () => {
        render(<Appointments />);

        fireEvent.click(screen.getByTestId('calendar-event-2'));
        const dialog = screen.getByRole('dialog');
        fireEvent.change(within(dialog).getByDisplayValue('Filling'), {
            target: { value: 'Filling updated from calendar' },
        });
        fireEvent.click(within(dialog).getByText('appointments.edit_form.save_btn'));

        await waitFor(() => {
            expect(mockUpdateMutateAsync).toHaveBeenCalledTimes(1);
        });
        expect(mockUpdateMutateAsync).toHaveBeenCalledWith({
            id: 2,
            data: {
                date_time: '2026-02-10T11:00:00',
                duration_minutes: 30,
                doctor_id: null,
                notes: 'Filling updated from calendar',
            },
        });
        await waitFor(() => {
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        });
        expect(mockRefetch).toHaveBeenCalled();
    });

    it('opens postpone modal and postpones appointment', async () => {
        render(<Appointments />);
        const listButton = screen.getByTitle('appointments.view.list');
        fireEvent.click(listButton);

        const postponeButtons = screen.getAllByLabelText('appointments.actions.postpone');
        expect(postponeButtons.length).toBeGreaterThan(0);
        fireEvent.click(postponeButtons[0]);

        expect(screen.getByText('appointments.postpone.title')).toBeInTheDocument();

        const confirmButton = screen.getByText('appointments.postpone.confirm_btn');
        fireEvent.click(confirmButton);

        await waitFor(() => {
            expect(mockUpdateMutateAsync).toHaveBeenCalledWith({
                id: 1,
                data: {
                    status: 'Postponed',
                },
            });
        });
    });

    it('displays 409 conflict detail in toast on update conflict', async () => {
        const conflictError = {
            response: {
                status: 409,
                data: { detail: 'Appointment conflict: Another appointment is already scheduled at this time' },
            },
        };
        mockUpdateMutateAsync.mockRejectedValueOnce(conflictError);

        render(<Appointments />);
        const listButton = screen.getByTitle('appointments.view.list');
        fireEvent.click(listButton);

        const editButtons = screen.getAllByLabelText('appointments.actions.edit');
        fireEvent.click(editButtons[0]);

        const saveButton = screen.getByText('appointments.edit_form.save_btn');
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(toast.error).toHaveBeenCalledWith(
                'Appointment conflict: Another appointment is already scheduled at this time',
                expect.anything()
            );
        });
    });

    it('renders full_name doctor options from /api/v1/users/doctors in edit modal', async () => {
        mockDoctors.splice(0, mockDoctors.length, { id: 25, full_name: 'د. عمر عادل' });
        try {
            render(<Appointments />);
            fireEvent.click(screen.getByTestId('calendar-event-1'));
            const dialog = screen.getByRole('dialog');
            expect(
                await within(dialog).findByRole('option', { name: 'د. عمر عادل' })
            ).toBeInTheDocument();
        } finally {
            mockDoctors.splice(0, mockDoctors.length, { id: 10, name: 'Dr. Smith' });
        }
    });

    it('supports ?view= deep links for list, board, and follow-ups', () => {
        searchParamsState.current = new URLSearchParams('view=board');
        const { unmount } = render(<Appointments />);
        expect(screen.queryByTestId('weekly-calendar')).not.toBeInTheDocument();
        expect(screen.getByText('Patient A')).toBeInTheDocument();
        unmount();

        searchParamsState.current = new URLSearchParams('view=list');
        const { unmount: unmountList } = render(<Appointments />);
        expect(screen.getAllByLabelText('appointments.actions.edit').length).toBeGreaterThan(0);
        unmountList();

        searchParamsState.current = new URLSearchParams('view=follow-ups');
        render(<Appointments />);
        expect(screen.getByTestId('follow-up-dashboard')).toBeInTheDocument();
        expect(screen.queryByTestId('reception-next-visit-queue')).not.toBeInTheDocument();
    });

    it('updates ?view= when switching views while preserving unrelated query params', () => {
        searchParamsState.current = new URLSearchParams('filter=today');
        render(<Appointments />);

        fireEvent.click(screen.getByTitle('appointments.view.board'));

        expect(searchParamsState.setSearchParams).toHaveBeenCalled();
        expect(searchParamsState.current.get('view')).toBe('board');
        expect(searchParamsState.current.get('filter')).toBe('today');
    });

    it('opens modal on ?view=list&action=new and strips action while preserving view=list', async () => {
        searchParamsState.current = new URLSearchParams('view=list&action=new');
        render(<Appointments />);

        expect(screen.getByText('appointments.form.title')).toBeInTheDocument();
        await waitFor(() => {
            expect(searchParamsState.setSearchParams).toHaveBeenCalled();
        });
        expect(searchParamsState.current.get('action')).toBeNull();
        expect(searchParamsState.current.get('view')).toBe('list');
    });

    it('renders Confirmed appointments with late-lab badge inside the Scheduled Board column', () => {
        mockAppointments.push({
            id: 239,
            patient_id: 101,
            patient_name: 'Patient A',
            doctor_name: 'Dr. Smith',
            status: 'Confirmed',
            date_time: '2026-12-21T11:00:00',
            notes: 'QA late-lab badge test',
        });
        mockAlertsState.current = new Map([
            [239, [{ order_id: 24, work_type: 'Crown', status: 'in_progress', laboratory_name: 'Lab X' }]],
        ]);
        try {
            searchParamsState.current = new URLSearchParams('view=board');
            render(<Appointments />);
            expect(screen.getByText('#239')).toBeInTheDocument();
            expect(screen.getByText('QA late-lab badge test')).toBeInTheDocument();
            expect(screen.getByTestId('late-lab-work-badge')).toBeInTheDocument();
            const card = screen.getByText('#239').closest('article');
            const statusSelect = within(card).getByLabelText('appointments.table.change_status');
            expect(statusSelect).toHaveValue('Confirmed');
        } finally {
            mockAppointments.pop();
        }
    });

    it('includes Confirmed in list status filter and filters matching appointments', () => {
        mockAppointments.push({
            id: 240,
            patient_id: 101,
            patient_name: 'Patient A',
            doctor_name: 'Dr. Smith',
            status: 'Confirmed',
            date_time: '2026-12-22T10:00:00',
            notes: 'Confirmed list filter test',
        });
        try {
            searchParamsState.current = new URLSearchParams('view=list');
            render(<Appointments />);

            const statusFilter = screen.getByLabelText('appointments.table.status');
            const confirmedOption = within(statusFilter).getByRole('option', { name: 'Confirmed' });
            expect(confirmedOption).toHaveValue('Confirmed');

            fireEvent.change(statusFilter, { target: { value: 'Confirmed' } });

            expect(screen.getAllByText('Confirmed list filter test').length).toBeGreaterThan(0);
            expect(screen.queryByText('Filling')).not.toBeInTheDocument();
        } finally {
            mockAppointments.pop();
        }
    });
});
