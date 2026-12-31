import { useEffect, useState } from 'react';
import { useIsMutating, useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Bot, CheckCircle2, Cloud, History, RefreshCw, Search, TriangleAlert } from 'lucide-react';
import { api } from '@/api';
import { Button, Input, Select } from '@/shared/ui';

const ns = 'super_admin.diagnostics';
const panel = 'min-w-0 [overflow-wrap:anywhere] rounded-card border border-border bg-surface p-4 sm:p-5';
const muted = 'text-sm text-text-secondary';
const warning = 'text-amber-800 dark:text-amber-300';
const good = 'text-emerald-800 dark:text-emerald-300';
const services = { drive: Cloud, ai: Bot };

function guidance(t, reason) {
    // Look up only local copy, never render a provider or transport message.
    const fallback = reason?.startsWith('provider_profile_') ? 'profile' : 'unknown';
    return t([`${ns}.help.${reason}`, `${ns}.help.${fallback}`]);
}

function Time({ value }) {
    const { i18n } = useTranslation();
    return <time dateTime={value} className="text-xs tabular-nums text-text-secondary">
        {new Date(value).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })}
    </time>;
}

function ServiceCheck({ service, gates, endpoint, refresh }) {
    const { t } = useTranslation();
    const Icon = services[service];
    const checks = Object.entries(gates);
    const blocked = checks.some(([name, gate]) => !gate.ready && (service === 'ai' || ['installation', 'oauth', 'connection'].includes(name)));
    const probe = useMutation({
        mutationKey: ['integration-check', endpoint, service],
        mutationFn: async () => (await api.post(`${endpoint}/${service}`)).data,
        retry: false,
        networkMode: 'always',
        onSuccess: () => { refresh(); },
    });
    const busy = useIsMutating({ mutationKey: ['integration-check', endpoint, service] });
    const error = probe.error?.response?.status === 429 ? 'rate_limited' : 'check_failed';
    return (
        <section className={`${panel} flex flex-col gap-4`}>
            <div className="flex items-center gap-2">
                <Icon size={20} aria-hidden="true" className="text-primary-700 dark:text-primary-300" />
                <h3 className="text-lg font-bold">{t(`${ns}.${service}`)}</h3>
            </div>
            <ul className="divide-y divide-border border-y border-border">
                {checks.map(([name, gate]) => {
                    const Status = gate.ready ? CheckCircle2 : TriangleAlert;
                    return (
                        <li key={name} className="py-2.5 text-sm">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-medium">{t(`${ns}.gates.${name}`)}</span>
                                <span className={`inline-flex items-center gap-1 text-xs font-bold ${gate.ready ? good : warning}`}>
                                    <Status size={15} aria-hidden="true" />
                                    {t(`${ns}.${gate.ready ? 'ready' : 'attention'}`)}
                                </span>
                            </div>
                            {!gate.ready && <p className={`mt-1 ${muted}`}>{guidance(t, gate.reason)}</p>}
                        </li>
                    );
                })}
            </ul>
            <div className="mt-auto space-y-3">
                <p className={muted}>{t(`${ns}.${service}Hint`)}</p>
                <Button isLoading={probe.isPending} disabled={blocked || busy > 0}
                    onClick={() => probe.mutate()} className="w-full sm:w-auto">
                    {t(`${ns}.${probe.isPending ? 'testing' : service + 'Test'}`)}
                </Button>
                <div role="status" aria-live="polite" className="text-sm">
                    {probe.isIdle && <p className={muted}>{t(`${ns}.${blocked ? 'blocked' : 'untested'}`)}</p>}
                    {probe.isError && <p className={warning}>{guidance(t, error)}</p>}
                    {probe.isSuccess && (
                        <>
                            <p className={probe.data.ok ? good : warning}>
                                {probe.data.ok ? t(`${ns}.${service}Success`) : guidance(t, probe.data.reason)}
                            </p>
                            <Time value={probe.data.at} />
                        </>
                    )}
                </div>
            </div>
        </section>
    );
}

function ClinicDiagnostics({ clinicId }) {
    const { t } = useTranslation();
    const [revision, setRevision] = useState(0);
    const endpoint = `/api/v1/admin/system/diagnostics/${clinicId}`;
    const checking = useIsMutating({ mutationKey: ['integration-check', endpoint] });
    const { data, isFetching, isError, refetch } = useQuery({
        queryKey: ['integration-diagnostics', clinicId],
        queryFn: async ({ signal }) => {
            const response = await api.get(endpoint, { signal });
            if (String(response.data?.tenant_id) !== clinicId) throw new Error('Invalid diagnostic scope');
            return response.data;
        },
        retry: false, gcTime: 0, refetchOnWindowFocus: false,
    });
    return (
        <>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-base font-bold">{t(`${ns}.checks`, { id: clinicId })}</h2>
                <Button variant="secondary" icon={RefreshCw} isLoading={isFetching} disabled={checking > 0}
                    onClick={() => { setRevision(value => value + 1); refetch(); }}>
                    {t(`${ns}.refresh`)}
                </Button>
            </div>
            {isError ? <p role="alert" className={warning}>{t(`${ns}.unavailable`)}</p> : data && (
                <>
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                        {Object.keys(services).map(service => (
                            <ServiceCheck key={service + revision} service={service} gates={data[service]}
                                endpoint={endpoint} refresh={refetch} />
                        ))}
                    </div>
                    <section className={panel}>
                        <h3 className="flex items-center gap-2 font-bold">
                            <History size={18} aria-hidden="true" />{t(`${ns}.history`)}
                        </h3>
                        {!data.errors.length && <p className={`mt-3 ${muted}`}>{t(`${ns}.empty`)}</p>}
                        <ul className="mt-2 divide-y divide-border">
                            {data.errors.map(({ at, reason, service }, index) => (
                                <li key={at + index} className="grid items-baseline gap-1 py-3 text-sm sm:grid-cols-[9rem_1fr_auto] sm:gap-4">
                                    <strong>{t(`${ns}.${service}`)}</strong>
                                    <span>{guidance(t, reason)}</span>
                                    <Time value={at} />
                                </li>
                            ))}
                        </ul>
                    </section>
                </>
            )}
        </>
    );
}

export default function IntegrationDiagnostics({ tenants }) {
    const { t } = useTranslation();
    const [search, setSearch] = useState('');
    const [term, setTerm] = useState('');
    const [clinicId, setClinicId] = useState('');
    useEffect(() => {
        const timer = setTimeout(() => setTerm(search.trim()), 300);
        return () => clearTimeout(timer);
    }, [search]);
    const results = useQuery({
        queryKey: ['diagnostics-clinics', term],
        queryFn: async ({ signal }) => (await api.get('/api/v1/admin/tenants', {
            params: { search: term, limit: 50 }, signal,
        })).data.map(({ id, name, is_active, is_deleted }) => ({ id, name, is_active, is_deleted })),
        enabled: Boolean(term), retry: false, gcTime: 0, refetchOnWindowFocus: false,
    });
    const options = (term ? results.data || [] : tenants)
        .filter(item => item.is_active !== false && !item.is_deleted)
        .map(item => ({ value: String(item.id), label: `${item.name} (#${item.id})` }));
    const searching = term !== search.trim() || results.isFetching;
    return (
        <div className="space-y-4 text-text-primary">
            <section className={panel}>
                <h2 className="mb-1 text-lg font-bold">{t(`${ns}.title`)}</h2>
                <p className={muted}>{t(`${ns}.intro`)}</p>
                <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <Input type="search" icon={Search} label={t(`${ns}.search`)} maxLength={120}
                        value={search} onChange={event => { setSearch(event.target.value); setClinicId(''); }} />
                    <Select label={t(`${ns}.clinic`)} value={clinicId} options={options} disabled={searching}
                        placeholder={t(`${ns}.${searching ? 'searching' : options.length ? 'choose' : 'none'}`)}
                        onChange={event => setClinicId(event.target.value)} />
                </div>
                {term && results.isError && <p role="alert" className={warning}>{t(`${ns}.unavailable`)}</p>}
            </section>
            {clinicId && <ClinicDiagnostics key={clinicId} clinicId={clinicId} />}
        </div>
    );
}
