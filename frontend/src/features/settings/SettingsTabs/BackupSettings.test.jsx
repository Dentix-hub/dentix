import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import BackupSettings from './BackupSettings';
import * as api from '@/api';

const { clearQueryCache } = vi.hoisted(() => ({ clearQueryCache: vi.fn() }));

vi.mock('@/lib/queryClient', () => ({
    queryClient: { clear: clearQueryCache },
}));

vi.mock('@/api', () => ({
    exportTenantBackup: vi.fn(),
    exportTenantBackupXlsx: vi.fn(),
    uploadBackup: vi.fn(),
    downloadClinicArchive: vi.fn(),
    previewClinicRestore: vi.fn(),
    confirmClinicRestore: vi.fn(),
    getClinicRestoreStatus: vi.fn(),
    purgeDeletedPatients: vi.fn(),
    getGoogleAuthUrl: vi.fn(),
    triggerManualBackup: vi.fn(),
    listDriveBackups: vi.fn(),
    previewDriveBackup: vi.fn(),
    disconnectGoogleDrive: vi.fn(),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => key,
    }),
}));

describe('BackupSettings - Excel Export', () => {
    const mockBackupStatus = { connected: false, loading: false };
    const mockCurrentUser = {
        tenant_id: 1,
        tenant: { name: 'Alpha Clinic', last_backup_at: null },
    };
    const mockSetMessage = vi.fn();
    const mockLoadUserInfo = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        api.getClinicRestoreStatus.mockResolvedValue({ data: { status: 'running' } });
        window.URL.createObjectURL = vi.fn(() => 'blob:http://localhost/dummy');
        window.URL.revokeObjectURL = vi.fn();
    });

    it.each([false, true])('confirms with current password when login 2FA enabled=%s', async (is2faEnabled) => {
        api.previewClinicRestore.mockResolvedValueOnce({ data: {
            operation_id: 'operation-1', confirmation: 'token', archive_digest: 'digest',
            counts: { patients: 2 }, backup_date: '2026-01-01', legacy_unverified: true, missing_sections: ['material_sessions'],
            explicit_file_floor: null, explicit_receipt_floor: null,
        } });
        api.confirmClinicRestore.mockResolvedValueOnce({ data: { operation_id: 'operation-1', status: 'confirmed' } });
        render(<BackupSettings backupStatus={mockBackupStatus} currentUser={{ ...mockCurrentUser, is_2fa_enabled: is2faEnabled }} setMessage={mockSetMessage} loadUserInfo={mockLoadUserInfo} />);
        const file = new File(['synthetic'], 'clinic.dentix', { type: 'application/octet-stream' });
        fireEvent.change(screen.getByLabelText('backup.restore_btn'), { target: { files: [file] } });
        expect(await screen.findByText('backup.legacy_unverified')).toBeInTheDocument();
        expect(api.confirmClinicRestore).not.toHaveBeenCalled();
        expect(screen.queryByLabelText('backup.confirm_otp')).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('backup.confirm_password'), { target: { value: 'synthetic-password' } });
        fireEvent.click(screen.getByRole('button', { name: 'backup.confirm_restore' }));
        await waitFor(() => expect(api.confirmClinicRestore).toHaveBeenCalledWith({
            operation_id: 'operation-1', confirmation: 'token', archive_digest: 'digest', password: 'synthetic-password',
        }));
        expect(await screen.findByText(/backup.operation_confirmed/)).toBeInTheDocument();
    });

    it('shows a queued backup until the operation reports completion', async () => {
        api.triggerManualBackup.mockResolvedValueOnce({ data: { operation_id: 'backup-1', status: 'queued' } });
        api.getClinicRestoreStatus.mockResolvedValueOnce({ data: { operation_id: 'backup-1', status: 'completed' } });
        render(<BackupSettings backupStatus={{ connected: true, loading: false }} currentUser={mockCurrentUser} setMessage={mockSetMessage} loadUserInfo={mockLoadUserInfo} />);
        fireEvent.click(screen.getByRole('button', { name: 'backup.backup_now' }));
        expect(await screen.findByText(/backup.operation_queued/)).toBeInTheDocument();
        expect(mockSetMessage).not.toHaveBeenCalledWith({ type: 'success', text: 'backup.backup_success' });
        fireEvent.click(screen.getByRole('button', { name: 'backup.refresh_status' }));
        await waitFor(() => expect(mockSetMessage).toHaveBeenCalledWith({ type: 'success', text: 'backup.backup_success' }));
    });

    it('renders the Export to Excel button', () => {
        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByTestId('export-excel-button');
        expect(btn).toBeInTheDocument();
        expect(btn).toHaveTextContent('backup.export_excel_btn');
    });

    it('triggers Excel export and displays loading and success messages', async () => {
        api.exportTenantBackupXlsx.mockResolvedValueOnce({
            data: new Uint8Array([1, 2, 3]),
            headers: {
                'content-disposition': 'attachment; filename="dentix-backup-alpha_clinic-2026-10-24.xlsx"',
            },
        });

        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByTestId('export-excel-button');
        fireEvent.click(btn);

        expect(mockSetMessage).toHaveBeenCalledWith({
            type: 'info',
            text: 'backup.export_excel_loading',
        });

        await waitFor(() => {
            expect(api.exportTenantBackupXlsx).toHaveBeenCalledTimes(1);
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'success',
                text: 'backup.export_excel_success',
            });
        });
    });

    it('handles export failure gracefully', async () => {
        api.exportTenantBackupXlsx.mockRejectedValueOnce({
            response: { data: { detail: 'Export error' } },
        });

        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByTestId('export-excel-button');
        fireEvent.click(btn);

        await waitFor(() => {
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'Export error',
            });
        });
    });

    it('unpacks Blob error responses to extract detail and status for JSON backup download', async () => {
        const errorBlob = new Blob([JSON.stringify({ detail: 'Tenant export crashed' })], {
            type: 'application/json',
        });
        api.exportTenantBackup.mockRejectedValueOnce({
            response: { status: 500, data: errorBlob },
        });

        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByText(/backup.download_btn/i);
        fireEvent.click(btn);

        await waitFor(() => {
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'Tenant export crashed',
            });
        });
    });

    it('unpacks Blob error responses for Excel backup export', async () => {
        const errorBlob = new Blob([JSON.stringify({ detail: 'Excel export crashed' })], {
            type: 'application/json',
        });
        api.exportTenantBackupXlsx.mockRejectedValueOnce({
            response: { status: 502, data: errorBlob },
        });

        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByTestId('export-excel-button');
        fireEvent.click(btn);

        await waitFor(() => {
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'Excel export crashed',
            });
        });
    });

    it('falls back to localized default message when Blob error response contains no detail', async () => {
        const errorBlob = new Blob(['not-json'], {
            type: 'text/plain',
        });
        api.exportTenantBackup.mockRejectedValueOnce({
            response: { status: 503, data: errorBlob },
        });

        render(
            <BackupSettings
                backupStatus={mockBackupStatus}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const btn = screen.getByText(/backup.download_btn/i);
        fireEvent.click(btn);

        await waitFor(() => {
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'not-json',
            });
        });
    });

    it('disables google connect button and displays unconfigured reason when google_configured is false', () => {
        render(
            <BackupSettings
                backupStatus={{
                    connected: false,
                    loading: false,
                    google_configured: false,
                    google_unconfigured_reason: 'إعدادات ربط Google غير مكتملة',
                }}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const connectBtn = screen.getByRole('button', { name: 'backup.connect_btn' });
        expect(connectBtn).toBeDisabled();
        expect(screen.getByText('إعدادات ربط Google غير مكتملة')).toBeInTheDocument();
    });

    it('extracts backend error detail safely when getGoogleAuthUrl fails', async () => {
        api.getGoogleAuthUrl.mockRejectedValueOnce({
            response: {
                status: 400,
                data: { detail: 'إعدادات ربط Google غير مكتملة' },
            },
        });

        render(
            <BackupSettings
                backupStatus={{ connected: false, loading: false, google_configured: true }}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const connectBtn = screen.getByRole('button', { name: 'backup.connect_btn' });
        fireEvent.click(connectBtn);

        await waitFor(() => {
            expect(mockSetMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'إعدادات ربط Google غير مكتملة',
            });
        });
    });

    it('disables encrypted download button and displays unconfigured reason when archive_configured is false', () => {
        render(
            <BackupSettings
                backupStatus={{
                    connected: false,
                    loading: false,
                    archive_configured: false,
                    archive_unconfigured_reason: 'مفتاح تشفير النسخ الاحتياطي غير صالح',
                }}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        const encryptedBtn = screen.getByText('backup.encrypted_download').closest('button');
        expect(encryptedBtn).toBeDisabled();
        expect(screen.getAllByText('مفتاح تشفير النسخ الاحتياطي غير صالح').length).toBeGreaterThan(0);
    });

    it('disables the restore upload when the backup archive is not configured', () => {
        render(
            <BackupSettings
                backupStatus={{
                    connected: false,
                    loading: false,
                    archive_configured: false,
                    archive_unconfigured_reason: 'Archive key missing',
                }}
                currentUser={mockCurrentUser}
                setMessage={mockSetMessage}
                loadUserInfo={mockLoadUserInfo}
            />
        );

        expect(screen.getByLabelText('backup.restore_btn')).toBeDisabled();
        expect(screen.getAllByText('Archive key missing').length).toBeGreaterThan(0);
    });

    it('opens the restore preview in a modal, polls every 2 seconds and clears cached clinic data on completion', async () => {
        const intervalSpy = vi.spyOn(window, 'setInterval');
        const clearIntervalSpy = vi.spyOn(window, 'clearInterval');
        api.previewClinicRestore.mockResolvedValueOnce({ data: {
            operation_id: 'operation-2', confirmation: 'token', archive_digest: 'digest',
            counts: { patients: 2, appointments: 3 }, backup_date: '2026-02-01',
            explicit_file_floor: null, explicit_receipt_floor: null,
        } });
        api.confirmClinicRestore.mockResolvedValueOnce({ data: { operation_id: 'operation-2', status: 'confirmed' } });
        api.getClinicRestoreStatus.mockResolvedValueOnce({ data: {
            operation_id: 'operation-2', status: 'completed', counts: { patients: 2, appointments: 3 },
        } });

        const { unmount } = render(
            <BackupSettings backupStatus={mockBackupStatus} currentUser={mockCurrentUser} setMessage={mockSetMessage} loadUserInfo={mockLoadUserInfo} />
        );
        const file = new File(['synthetic'], 'clinic.dentix', { type: 'application/octet-stream' });
        fireEvent.change(screen.getByLabelText('backup.restore_btn'), { target: { files: [file] } });

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('backup.restore_warning')).toBeInTheDocument();
        expect(within(dialog).getByText('backup.sections.patients: 2')).toBeInTheDocument();

        fireEvent.change(within(dialog).getByLabelText('backup.confirm_password'), { target: { value: 'synthetic-password' } });
        fireEvent.click(within(dialog).getByRole('button', { name: 'backup.confirm_restore' }));

        await waitFor(() => expect(api.confirmClinicRestore).toHaveBeenCalledTimes(1));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        const intervalCall = intervalSpy.mock.calls.find(([, delay]) => delay === 2000);
        expect(intervalCall).toBeTruthy();

        await act(async () => {
            intervalCall[0]();
            await Promise.resolve();
        });
        await waitFor(() => expect(clearQueryCache).toHaveBeenCalledTimes(1));
        expect(screen.getByText('backup.restore_completed_summary')).toBeInTheDocument();
        expect(screen.getByText('backup.sections.appointments: 3')).toBeInTheDocument();

        unmount();
        expect(clearIntervalSpy).toHaveBeenCalled();
    });
});

describe('BackupSettings - restore start numbers', () => {
    const backupStatus = { connected: false, loading: false, archive_configured: true };
    const currentUser = {
        tenant_id: 1,
        tenant: { name: 'Alpha Clinic', last_backup_at: null },
    };
    const setMessage = vi.fn();
    const loadUserInfo = vi.fn();
    const previewData = {
        operation_id: 'operation-start',
        confirmation: 'token',
        archive_digest: 'digest',
        counts: { patients: 1 },
        backup_date: '2026-01-01',
        explicit_file_floor: null,
        explicit_receipt_floor: null,
    };

    beforeEach(() => {
        vi.clearAllMocks();
        api.getClinicRestoreStatus.mockResolvedValue({ data: { status: 'running' } });
    });

    const renderBackup = () => render(
        <BackupSettings
            backupStatus={backupStatus}
            currentUser={currentUser}
            setMessage={setMessage}
            loadUserInfo={loadUserInfo}
        />
    );

    const uploadFile = (name = 'clinic.dentix', content = 'raw-archive-body') => {
        const file = new File([content], name, { type: 'application/octet-stream' });
        fireEvent.change(screen.getByLabelText('backup.restore_btn'), { target: { files: [file] } });
        return file;
    };

    it('passes normalized Arabic and Persian start numbers to preview and shows requested values', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...previewData, explicit_file_floor: 700, explicit_receipt_floor: 800 },
        });
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '٧٠٠' } });
        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: '۸۰۰' } });
        const file = uploadFile();

        await waitFor(() => expect(api.previewClinicRestore).toHaveBeenCalledTimes(1));
        expect(api.previewClinicRestore).toHaveBeenCalledWith(file, {
            explicit_file_floor: 700,
            explicit_receipt_floor: 800,
        });
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByTestId('restore-requested-file-start')).toHaveTextContent('700');
        expect(within(dialog).getByTestId('restore-requested-receipt-start')).toHaveTextContent('800');
        expect(within(dialog).getByText('backup.restore_next_may_be_higher')).toBeInTheDocument();
    });

    it('keeps preview defaults when start inputs are blank', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({ data: previewData });
        renderBackup();

        const file = uploadFile();

        await waitFor(() => expect(api.previewClinicRestore).toHaveBeenCalledTimes(1));
        expect(api.previewClinicRestore).toHaveBeenCalledWith(file);
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).queryByTestId('restore-requested-file-start')).not.toBeInTheDocument();
        expect(within(dialog).queryByTestId('restore-requested-receipt-start')).not.toBeInTheDocument();
    });

    it('accepts the minimum and maximum positive start numbers', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...previewData, explicit_file_floor: 1, explicit_receipt_floor: 2147483647 },
        });
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '1' } });
        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: '٢١٤٧٤٨٣٦٤٧' } });
        const file = uploadFile();

        await waitFor(() => expect(api.previewClinicRestore).toHaveBeenCalledTimes(1));
        expect(api.previewClinicRestore).toHaveBeenCalledWith(file, {
            explicit_file_floor: 1,
            explicit_receipt_floor: 2147483647,
        });
    });

    it.each(['0', '2147483648', '-1', '1.5', 'abc', '١٢abc'])('rejects invalid start number %s without calling preview', async (value) => {
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value } });
        expect(await screen.findByText('backup.restore_start_number_invalid')).toBeInTheDocument();

        uploadFile();

        expect(api.previewClinicRestore).not.toHaveBeenCalled();
        expect(setMessage).toHaveBeenCalledWith({
            type: 'error',
            text: 'backup.restore_start_number_invalid',
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('clears an open preview when start inputs change and ignores stale in-flight previews', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...previewData, explicit_file_floor: 700, explicit_receipt_floor: null },
        });
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '700' } });
        uploadFile();

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByTestId('restore-requested-file-start')).toHaveTextContent('700');

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '750' } });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

        let resolveStale;
        const stalePromise = new Promise((resolve) => {
            resolveStale = resolve;
        });
        api.previewClinicRestore.mockReturnValueOnce(stalePromise);
        uploadFile();

        await waitFor(() => expect(api.previewClinicRestore).toHaveBeenCalledTimes(2));
        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '760' } });
        await act(async () => {
            resolveStale({
                data: {
                    ...previewData,
                    operation_id: 'stale-operation',
                    explicit_file_floor: 750,
                    explicit_receipt_floor: null,
                },
            });
            await stalePromise;
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('keeps password confirmation safety and does not send start params to confirm', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...previewData, explicit_file_floor: 700, explicit_receipt_floor: null },
        });
        api.confirmClinicRestore.mockResolvedValueOnce({ data: { operation_id: 'operation-start', status: 'confirmed' } });
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '700' } });
        uploadFile();

        const dialog = await screen.findByRole('dialog');
        const confirmButton = within(dialog).getByRole('button', { name: 'backup.confirm_restore' });
        expect(confirmButton).toBeDisabled();
        fireEvent.change(within(dialog).getByLabelText('backup.confirm_password'), { target: { value: 'synthetic-password' } });
        expect(confirmButton).not.toBeDisabled();
        fireEvent.click(confirmButton);

        await waitFor(() => expect(api.confirmClinicRestore).toHaveBeenCalledWith({
            operation_id: 'operation-start',
            confirmation: 'token',
            archive_digest: 'digest',
            password: 'synthetic-password',
        }));
    });

    it.each(['0', 'abc'])('rejects invalid payment receipt start number %s without calling preview', async (value) => {
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value } });
        expect(await screen.findByText('backup.restore_start_number_invalid')).toBeInTheDocument();

        uploadFile();

        expect(api.previewClinicRestore).not.toHaveBeenCalled();
        expect(setMessage).toHaveBeenCalledWith({
            type: 'error',
            text: 'backup.restore_start_number_invalid',
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('sends only payment receipt start number when patient file start is blank', async () => {
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...previewData, explicit_file_floor: null, explicit_receipt_floor: 850 },
        });
        renderBackup();

        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: '850' } });
        const file = uploadFile();

        await waitFor(() => expect(api.previewClinicRestore).toHaveBeenCalledTimes(1));
        expect(api.previewClinicRestore).toHaveBeenCalledWith(file, {
            explicit_receipt_floor: 850,
        });
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).queryByTestId('restore-requested-file-start')).not.toBeInTheDocument();
        expect(within(dialog).getByTestId('restore-requested-receipt-start')).toHaveTextContent('850');
    });
});

describe('BackupSettings - Drive parity and server-echoed start guards', () => {
    const connectedBackupStatus = { connected: true, loading: false, archive_configured: true };
    const currentUser = {
        tenant_id: 1,
        tenant: { name: 'Alpha Clinic', last_backup_at: null },
    };
    const setMessage = vi.fn();
    const loadUserInfo = vi.fn();
    const driveFile = { id: 'drive-file-1', name: 'clinic.dentix', date: '2026-03-01', size: '12 KB' };
    const basePreview = {
        operation_id: 'operation-parity',
        confirmation: 'token',
        archive_digest: 'digest',
        counts: { patients: 1 },
        backup_date: '2026-03-01',
        explicit_file_floor: null,
        explicit_receipt_floor: null,
    };

    beforeEach(() => {
        vi.clearAllMocks();
        api.getClinicRestoreStatus.mockResolvedValue({ data: { status: 'running' } });
        api.listDriveBackups.mockResolvedValue({
            data: { files: [driveFile], next_page_token: null },
        });
    });

    const renderConnected = () => render(
        <BackupSettings
            backupStatus={connectedBackupStatus}
            currentUser={currentUser}
            setMessage={setMessage}
            loadUserInfo={loadUserInfo}
        />
    );

    const loadDriveList = async () => {
        fireEvent.click(screen.getByRole('button', { name: 'backup.list_drive' }));
        return await screen.findByRole('button', { name: 'backup.preview_title' });
    };

    const uploadLocalFile = (name = 'clinic.dentix', content = 'raw-archive-body') => {
        const file = new File([content], name, { type: 'application/octet-stream' });
        fireEvent.change(screen.getByLabelText('backup.restore_btn'), { target: { files: [file] } });
        return file;
    };

    const triggerProviderPreview = async (provider) => {
        if (provider === 'drive') {
            const drivePreviewBtn = await loadDriveList();
            fireEvent.click(drivePreviewBtn);
            return drivePreviewBtn;
        }
        uploadLocalFile();
        return screen.getByLabelText('backup.restore_btn');
    };

    it('renders restore start controls in a shared section available to both Drive and local workflows', () => {
        renderConnected();
        const sharedSection = screen.getByTestId('restore-start-numbers-section');
        expect(sharedSection).toBeInTheDocument();
        expect(within(sharedSection).getByTestId('restore-patient-file-start-input')).toBeEnabled();
        expect(within(sharedSection).getByTestId('restore-payment-receipt-start-input')).toBeEnabled();
    });

    it('passes normalized Arabic and Persian start numbers to Drive preview and keeps confirm free of start params', async () => {
        api.previewDriveBackup.mockResolvedValueOnce({
            data: { ...basePreview, explicit_file_floor: 700, explicit_receipt_floor: 800 },
        });
        api.confirmClinicRestore.mockResolvedValueOnce({
            data: { operation_id: 'operation-parity', status: 'confirmed' },
        });
        renderConnected();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '٧٠٠' } });
        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: '۸۰۰' } });
        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);

        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(1));
        expect(api.previewDriveBackup).toHaveBeenCalledWith('drive-file-1', {
            explicit_file_floor: 700,
            explicit_receipt_floor: 800,
        });

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByTestId('restore-requested-file-start')).toHaveTextContent('700');
        expect(within(dialog).getByTestId('restore-requested-receipt-start')).toHaveTextContent('800');
        expect(within(dialog).getByText('backup.restore_next_may_be_higher')).toBeInTheDocument();

        const confirmBtn = within(dialog).getByRole('button', { name: 'backup.confirm_restore' });
        expect(confirmBtn).toBeDisabled();
        fireEvent.change(within(dialog).getByLabelText('backup.confirm_password'), { target: { value: 'synthetic-password' } });
        fireEvent.click(confirmBtn);

        await waitFor(() => expect(api.confirmClinicRestore).toHaveBeenCalledWith({
            operation_id: 'operation-parity',
            confirmation: 'token',
            archive_digest: 'digest',
            password: 'synthetic-password',
        }));
    });

    it('keeps Drive preview defaults when start inputs are blank', async () => {
        api.previewDriveBackup.mockResolvedValueOnce({
            data: { ...basePreview, explicit_file_floor: null, explicit_receipt_floor: null },
        });
        renderConnected();

        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);

        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(1));
        expect(api.previewDriveBackup).toHaveBeenCalledWith('drive-file-1');
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).queryByTestId('restore-requested-file-start')).not.toBeInTheDocument();
        expect(within(dialog).queryByTestId('restore-requested-receipt-start')).not.toBeInTheDocument();
    });

    it('sends only payment receipt start number to Drive preview when patient file start is blank', async () => {
        api.previewDriveBackup.mockResolvedValueOnce({
            data: { ...basePreview, explicit_file_floor: null, explicit_receipt_floor: 850 },
        });
        renderConnected();

        fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: '850' } });
        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);

        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(1));
        expect(api.previewDriveBackup).toHaveBeenCalledWith('drive-file-1', {
            explicit_receipt_floor: 850,
        });
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).queryByTestId('restore-requested-file-start')).not.toBeInTheDocument();
        expect(within(dialog).getByTestId('restore-requested-receipt-start')).toHaveTextContent('850');
    });

    it.each([
        ['backup.patient_file_start_label', '0'],
        ['backup.patient_file_start_label', '2147483648'],
        ['backup.patient_file_start_label', '-1'],
        ['backup.patient_file_start_label', 'abc'],
        ['backup.payment_receipt_start_label', '0'],
        ['backup.payment_receipt_start_label', 'abc'],
    ])('rejects invalid %s value %s without calling previewDriveBackup', async (label, value) => {
        renderConnected();

        fireEvent.change(screen.getByLabelText(label), { target: { value } });
        expect(await screen.findByText('backup.restore_start_number_invalid')).toBeInTheDocument();

        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);

        expect(api.previewDriveBackup).not.toHaveBeenCalled();
        expect(setMessage).toHaveBeenCalledWith({
            type: 'error',
            text: 'backup.restore_start_number_invalid',
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    const mismatchCases = [
        {
            name: 'server omits start fields when starts were requested',
            fileInput: '700',
            receiptInput: '800',
            responseData: {
                operation_id: 'operation-mismatch-omit',
                confirmation: 'token',
                archive_digest: 'digest',
                counts: { patients: 1 },
                backup_date: '2026-03-01',
            },
        },
        {
            name: 'server echoes null for a requested start',
            fileInput: '700',
            receiptInput: '800',
            responseData: {
                ...basePreview,
                explicit_file_floor: null,
                explicit_receipt_floor: 800,
            },
        },
        {
            name: 'server changes a requested start value',
            fileInput: '700',
            receiptInput: '800',
            responseData: {
                ...basePreview,
                explicit_file_floor: 700,
                explicit_receipt_floor: 900,
            },
        },
        {
            name: 'server returns an unexpected non-null start when inputs were blank',
            fileInput: '',
            receiptInput: '',
            responseData: {
                ...basePreview,
                explicit_file_floor: 500,
                explicit_receipt_floor: null,
            },
        },
    ];

    describe.each(['local', 'drive'])('false confirmation prevention (%s)', (provider) => {
        it.each(mismatchCases)('blocks confirmation when $name', async ({ fileInput, receiptInput, responseData }) => {
            const previewFn = provider === 'drive' ? api.previewDriveBackup : api.previewClinicRestore;
            previewFn.mockResolvedValueOnce({ data: responseData });
            renderConnected();

            if (fileInput) {
                fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: fileInput } });
            }
            if (receiptInput) {
                fireEvent.change(screen.getByLabelText('backup.payment_receipt_start_label'), { target: { value: receiptInput } });
            }

            const trigger = await triggerProviderPreview(provider);

            await waitFor(() => expect(previewFn).toHaveBeenCalledTimes(1));
            await waitFor(() => expect(setMessage).toHaveBeenCalledWith({
                type: 'error',
                text: 'backup.restore_start_numbers_mismatch',
            }));
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
            expect(screen.queryByTestId('restore-requested-file-start')).not.toBeInTheDocument();
            expect(screen.queryByTestId('restore-requested-receipt-start')).not.toBeInTheDocument();
            expect(api.confirmClinicRestore).not.toHaveBeenCalled();
            expect(trigger).not.toBeDisabled();
        });
    });

    it('clears typed password and ignores stale Drive resolve/reject responses when start inputs change', async () => {
        api.previewDriveBackup.mockResolvedValueOnce({
            data: { ...basePreview, explicit_file_floor: 700, explicit_receipt_floor: null },
        });
        renderConnected();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '700' } });
        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);

        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText('backup.confirm_password'), { target: { value: 'typed-secret' } });
        expect(within(dialog).getByLabelText('backup.confirm_password')).toHaveValue('typed-secret');

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '750' } });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

        api.previewDriveBackup.mockResolvedValueOnce({
            data: { ...basePreview, operation_id: 'op-750', explicit_file_floor: 750, explicit_receipt_floor: null },
        });
        fireEvent.click(drivePreviewBtn);
        const reopenedDialog = await screen.findByRole('dialog');
        expect(within(reopenedDialog).getByLabelText('backup.confirm_password')).toHaveValue('');

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '750' } });
        fireEvent.click(within(reopenedDialog).getByRole('button', { name: 'backup.cancel_restore' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

        let resolveStale;
        const staleResolvePromise = new Promise((resolve) => {
            resolveStale = resolve;
        });
        api.previewDriveBackup.mockReturnValueOnce(staleResolvePromise);
        fireEvent.click(drivePreviewBtn);
        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(3));

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '760' } });
        expect(drivePreviewBtn).not.toBeDisabled();
        await act(async () => {
            resolveStale({
                data: { ...basePreview, operation_id: 'stale-resolve', explicit_file_floor: 750, explicit_receipt_floor: null },
            });
            await staleResolvePromise;
        });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

        setMessage.mockClear();
        let rejectStale;
        const staleRejectPromise = new Promise((_, reject) => {
            rejectStale = reject;
        });
        api.previewDriveBackup.mockReturnValueOnce(staleRejectPromise);
        fireEvent.click(drivePreviewBtn);
        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(4));

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '770' } });
        await act(async () => {
            rejectStale({ response: { status: 500, data: { detail: 'Stale error' } } });
            try {
                await staleRejectPromise;
            } catch {
                // expected stale rejection
            }
        });
        expect(setMessage).not.toHaveBeenCalled();
    });

    it('guards against cross-provider stale Drive response overwriting a newer local preview', async () => {
        let resolveStaleDrive;
        const staleDrivePromise = new Promise((resolve) => {
            resolveStaleDrive = resolve;
        });
        api.previewDriveBackup.mockReturnValueOnce(staleDrivePromise);
        api.previewClinicRestore.mockResolvedValueOnce({
            data: { ...basePreview, operation_id: 'local-op', explicit_file_floor: 710, explicit_receipt_floor: null },
        });
        renderConnected();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '700' } });
        const drivePreviewBtn = await loadDriveList();
        fireEvent.click(drivePreviewBtn);
        await waitFor(() => expect(api.previewDriveBackup).toHaveBeenCalledTimes(1));

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '710' } });
        uploadLocalFile();

        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByTestId('restore-requested-file-start')).toHaveTextContent('710');

        await act(async () => {
            resolveStaleDrive({
                data: { ...basePreview, operation_id: 'stale-drive-op', explicit_file_floor: 700, explicit_receipt_floor: null },
            });
            await staleDrivePromise;
        });

        expect(within(screen.getByRole('dialog')).getByTestId('restore-requested-file-start')).toHaveTextContent('710');
    });

    it.each(['local', 'drive'])('handles RBAC 403 rejection cleanly on %s preview', async (provider) => {
        const previewFn = provider === 'drive' ? api.previewDriveBackup : api.previewClinicRestore;
        previewFn.mockRejectedValueOnce({
            response: { status: 403, data: { detail: 'Forbidden' } },
        });
        renderConnected();

        fireEvent.change(screen.getByLabelText('backup.patient_file_start_label'), { target: { value: '700' } });
        const trigger = await triggerProviderPreview(provider);

        await waitFor(() => expect(previewFn).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(setMessage).toHaveBeenCalledWith({
            type: 'error',
            text: 'Forbidden',
        }));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(api.confirmClinicRestore).not.toHaveBeenCalled();
        expect(trigger).not.toBeDisabled();
    });
});
