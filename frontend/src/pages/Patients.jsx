import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '@/auth/useAuth';
import { usePermissions } from '@/auth/usePermissions';
import { ConfirmDialog, toast } from '@/shared/ui';
import { useDeletePatient, usePatientDirectory, useRecentPatients } from '@/hooks/usePatients';
import { restorePatient } from '@/api/patients';
import { queryClient, queryKeys } from '@/lib/queryClient';
import { forgetRecentPatientId, getRecentPatientIds } from '@/features/patients/recentPatients';
import PatientTable from '@/features/patients/PatientTable';
import PatientFilters from '@/features/patients/PatientFilters';
import PatientQuickFilters from '@/features/patients/PatientQuickFilters';
import PatientQuickActions from '@/features/patients/PatientQuickActions';
import PatientModal from '@/features/patients/modals/PatientModal.jsx';

const VALID_SCOPES = new Set(['all', 'today', 'recent', 'archived', 'mine']);

export default function Patients() {
    const { t } = useTranslation();
    const { user } = useAuth();
    const [searchParams, setSearchParams] = useSearchParams();
    const initialQuery = searchParams.get('q') || '';
    const requestedScope = searchParams.get('scope') || 'all';
    const initialScope = VALID_SCOPES.has(requestedScope) ? requestedScope : 'all';
    const [search, setSearch] = useState(initialQuery);
    const [debouncedSearch, setDebouncedSearch] = useState(initialQuery);
    const [scope, setScope] = useState(initialScope);
    const [recentIds, setRecentIds] = useState(() => getRecentPatientIds());
    const [isModalOpen, setIsModalOpen] = useState(false);
    const archivePatient = useDeletePatient();
    const [patientToArchive, setPatientToArchive] = useState(null);
    const [patientToRestore, setPatientToRestore] = useState(null);
    const archiveInFlight = useRef(false);
    const restoreInFlight = useRef(false);
    const { canEditModule } = usePermissions();
    const canRestorePatient = canEditModule('patients');
    const isDoctor = user?.role === 'doctor';

    useEffect(() => {
        if (scope === 'mine' && !isDoctor) setScope('all');
    }, [scope, isDoctor]);

    useEffect(() => {
        const timer = window.setTimeout(() => setDebouncedSearch(search.trim()), 250);
        return () => window.clearTimeout(timer);
    }, [search]);

    useEffect(() => {
        if (scope === 'recent') setRecentIds(getRecentPatientIds());
    }, [scope]);

    useEffect(() => {
        const next = new URLSearchParams(searchParams);
        if (search.trim()) next.set('q', search.trim());
        else next.delete('q');
        if (scope !== 'all') next.set('scope', scope);
        else next.delete('scope');
        if (next.toString() !== searchParams.toString()) {
            setSearchParams(next, { replace: true });
        }
    }, [search, scope, searchParams, setSearchParams]);

    useEffect(() => {
        // Command palette emits /patients?action=new to open the add form.
        if (searchParams.get('action') === 'new') {
            setIsModalOpen(true);
            const next = new URLSearchParams(searchParams);
            next.delete('action');
            setSearchParams(next, { replace: true });
        }
    }, [searchParams, setSearchParams]);

    const directory = usePatientDirectory({
        query: debouncedSearch,
        limit: 30,
        scope: scope === 'recent' ? 'all' : scope,
        enabled: scope !== 'recent',
    });
    const recent = useRecentPatients(recentIds, debouncedSearch, {
        enabled: scope === 'recent' && recentIds.length > 0,
    });

    const patients = useMemo(() => {
        if (scope === 'recent') return recent.data || [];
        return directory.data?.pages.flatMap((page) => page.items) || [];
    }, [scope, recent.data, directory.data]);

    const activeIsLoading = scope === 'recent' ? recent.isLoading : directory.isLoading;
    const activeIsFetching = scope === 'recent' ? recent.isFetching : directory.isFetching;
    const activeIsError = scope === 'recent' ? recent.isError : directory.isError;
    const activeRefetch = scope === 'recent' ? recent.refetch : directory.refetch;

    const requestArchive = useCallback((id, name) => {
        if (!archiveInFlight.current) setPatientToArchive({ id, name });
    }, []);

    const confirmArchive = async () => {
        if (!patientToArchive || archiveInFlight.current) return;
        const { id } = patientToArchive;
        archiveInFlight.current = true;
        try {
            await archivePatient.mutateAsync(id);
            forgetRecentPatientId(id);
            setRecentIds((ids) => ids.filter((patientId) => patientId !== id));
            toast.success(t('patients.archive_success'));
        } catch (err) {
            const detail = err.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('patients.archive_error'));
        } finally {
            archiveInFlight.current = false;
        }
    };

    const requestRestore = useCallback((id, name) => {
        if (!restoreInFlight.current) setPatientToRestore({ id, name });
    }, []);

    const confirmRestore = async () => {
        if (!patientToRestore || restoreInFlight.current) return;
        const { id } = patientToRestore;
        restoreInFlight.current = true;
        try {
            await restorePatient(id);
            toast.success(t('patients.restore_success'));
            await queryClient.invalidateQueries({ queryKey: queryKeys.patients });
            await queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
        } catch (err) {
            const detail = err.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('patients.restore_error'));
        } finally {
            restoreInFlight.current = false;
        }
    };

    const totalCount = useMemo(() => {
        if (activeIsLoading) return null;
        if (scope === 'recent') return patients.length;
        const firstPageTotal = directory.data?.pages?.[0]?.total;
        return typeof firstPageTotal === 'number' ? firstPageTotal : patients.length;
    }, [activeIsLoading, scope, directory.data, patients.length]);

    return (
        <div className="min-h-screen space-y-5 pb-20">
            <PatientQuickActions
                onAddClick={() => setIsModalOpen(true)}
                patientCount={totalCount}
                shownCount={patients.length}
            />

            <section className="overflow-hidden rounded-card border border-border bg-surface">
                <PatientFilters
                    search={search}
                    onSearchChange={setSearch}
                    isFetching={activeIsFetching && !directory.isFetchingNextPage}
                />
                <PatientQuickFilters
                    scope={scope}
                    onScopeChange={setScope}
                    isDoctor={isDoctor}
                />

                <PatientTable
                    patients={patients}
                    isLoading={activeIsLoading}
                    isError={activeIsError}
                    searchQuery={debouncedSearch}
                    scope={scope}
                    onRetry={activeRefetch}
                    onArchive={requestArchive}
                    canRestore={canRestorePatient}
                    onRestore={requestRestore}
                    onAdd={() => setIsModalOpen(true)}
                    hasNextPage={scope !== 'recent' && directory.hasNextPage}
                    isFetchingNextPage={directory.isFetchingNextPage}
                    onLoadMore={() => directory.fetchNextPage()}
                />
            </section>

            <ConfirmDialog
                isOpen={Boolean(patientToArchive)}
                onClose={() => setPatientToArchive(null)}
                onConfirm={() => { void confirmArchive(); }}
                title={t('patients.archive_patient')}
                message={t('patients.archive_confirm', { name: patientToArchive?.name })}
                confirmText={t('common.confirm')}
                cancelText={t('common.cancel')}
            />

            <ConfirmDialog
                isOpen={Boolean(patientToRestore)}
                onClose={() => setPatientToRestore(null)}
                onConfirm={() => { void confirmRestore(); }}
                title={t('patients.restore_patient')}
                message={t('patients.restore_confirm', { name: patientToRestore?.name })}
                confirmText={t('common.confirm')}
                cancelText={t('common.cancel')}
            />

            <PatientModal
                isOpen={isModalOpen}
                onClose={() => setIsModalOpen(false)}
            />
        </div>
    );
}
