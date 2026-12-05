// Pre-warm the offline read cache AND the local data mirror (Capacitor only).
//
// The cached-read fallback can only show a list that was successfully
// fetched at least once in this app install. On a fresh install the
// cache is empty, so the very first Patients/Appointments/Dashboard
// load has no fallback at all — any server failure (e.g. a cold HF
// Space on first open) is a dead empty error screen, which is exactly
// what Eslam hit on the Patients page. Warming the lists right after
// login (and again on verified recovery) means a later cold-start
// failure still shows the last good data with a "stale data" note.
//
// The fetches go through the normal api functions, so the response
// interceptor caches them (readCache) and mirrors their records
// (mirror.js) exactly like a screen visit would. Fire-and-forget,
// never throws, throttled so a flapping connection does not hammer the
// server.
//
// WHAT IS SEEDED (initial sync, once per throttle window):
//   * Global collections (one GET each): patients, patient directory
//     (walked to the last page, capped, so the patient mirror covers
//     the whole directory — not just page 1 — for offline search),
//     appointments, dashboard stats, payments, expenses, materials,
//     stock, categories, warehouses, lab orders, laboratories,
//     next-visit requests.
//   * Per-patient clinical collections (treatments, tooth status,
//     workspace, work items, care sessions, clinical plans,
//     prescriptions, patient payments, patient lab orders) — ONLY for
//     patients with an appointment in the next 7 days (capped at 25
//     patients, fetched in chunks of 5). Warming every patient's
//     clinical data would issue N x 9 requests (thousands for a big
//     clinic); the appointment window bounds it to the patients the
//     dentist will actually open offline. Any other patient is still
//     mirrored the first time their detail page is opened online
//     (write-through), so the mirror grows with real use.
import { isCapacitorNative } from '../../api/capacitorAuth';
import { useAuthStore } from '../../store/auth.store';
import { useTenantStore } from '../../store/tenant.store';
import { getConnectionState, CONNECTION_STATES } from '../connectivity/connectivityStore';
import {
    getPatients,
    getPatientDirectory,
    getPatientTeeth,
    getPatientClinicalWorkspace,
    getPatientClinicalWorkItems,
    getPatientCareSessions,
    getPatientClinicalPlans,
    getPrescriptions,
    getPatientPayments,
} from '../../api/patients';
import { getPatientTreatments } from '../../api/treatments';
import { getAppointments, getReceptionNextVisitRequests } from '../../api/appointments';
import { getDashboardStats, getPayments, getExpenses } from '../../api/billing';
import { getMaterials, getStockSummary, getCategories, getWarehouses } from '../../api/inventory';
import { getLabOrders, getLaboratories, getPatientLabOrders } from '../../api/labs';

let inFlight = null;
let lastAttemptAt = 0;
const MIN_INTERVAL_MS = 5 * 60 * 1000;

// Seeding bounds: the directory walk and the per-patient clinical warm
// must stay a bounded burst even for a large clinic.
const MAX_DIRECTORY_PAGES = 10;
const UPCOMING_WINDOW_DAYS = 7;
const MAX_UPCOMING_PATIENTS = 25;
const PATIENT_CHUNK_SIZE = 5;

function upcomingPatientIds(appointments) {
    if (!Array.isArray(appointments)) return [];
    const now = new Date();
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const windowEnd = new Date(startOfToday);
    windowEnd.setDate(windowEnd.getDate() + UPCOMING_WINDOW_DAYS);
    const ids = new Set();
    for (const appt of appointments) {
        if (ids.size >= MAX_UPCOMING_PATIENTS) break;
        const when = appt?.date_time ? new Date(appt.date_time) : null;
        if (!when || Number.isNaN(when.getTime())) continue;
        if (when < startOfToday || when > windowEnd) continue;
        if (appt?.patient_id != null) ids.add(appt.patient_id);
    }
    return [...ids];
}

async function warmPatientClinical(patientId) {
    await Promise.allSettled([
        getPatientTreatments(patientId),
        getPatientTeeth(patientId),
        getPatientClinicalWorkspace(patientId),
        getPatientClinicalWorkItems(patientId),
        getPatientCareSessions(patientId),
        getPatientClinicalPlans(patientId),
        getPrescriptions(patientId),
        getPatientPayments(patientId),
        getPatientLabOrders(patientId),
    ]);
}

// Phase C — the pull phase of a full sync reuses this exact list, so
// the collections stay defined in exactly one place. Each entry reports
// its own status through `onCollection` (key, { status, label, error })
// so the sync UI can show per-collection pull progress. The labels are
// Arabic (the app's primary language); the badge renders them as-is.
// `feature` is the tenant capability key gating the collection (M3,
// PR #391): collections whose feature the session is not entitled to
// are not warmed at all. Entries without a feature (dashboard stats)
// warm for every role.
const GLOBAL_COLLECTIONS = [
    { key: 'patients', label: 'المرضى', feature: 'PATIENTS', run: () => getPatients() },
    { key: 'patients-directory', label: 'دليل المرضى', feature: 'PATIENTS', run: () => getPatientDirectory({ q: '', cursor: null, limit: 30, scope: 'all' }) },
    { key: 'appointments', label: 'المواعيد', feature: 'APPOINTMENTS', run: () => getAppointments() },
    { key: 'dashboard-stats', label: 'إحصاءات لوحة التحكم', run: () => getDashboardStats() },
    { key: 'payments', label: 'المدفوعات', feature: 'BILLING', run: () => getPayments() },
    { key: 'expenses', label: 'المصروفات', feature: 'BILLING', run: () => getExpenses() },
    { key: 'materials', label: 'الخامات', feature: 'INVENTORY', run: () => getMaterials() },
    { key: 'stock', label: 'المخزون', feature: 'INVENTORY', run: () => getStockSummary() },
    { key: 'categories', label: 'التصنيفات', feature: 'INVENTORY', run: () => getCategories() },
    { key: 'warehouses', label: 'المخازن', feature: 'INVENTORY', run: () => getWarehouses() },
    { key: 'lab-orders', label: 'طلبات المعمل', feature: 'LABORATORIES', run: () => getLabOrders() },
    { key: 'laboratories', label: 'المعامل', feature: 'LABORATORIES', run: () => getLaboratories() },
    { key: 'next-visit-requests', label: 'طلبات الزيارة التالية', feature: 'APPOINTMENTS', run: () => getReceptionNextVisitRequests({ status: 'all' }) },
];

// M3 follow-up — role-based exclusions ON TOP of feature
// entitlements. Warming is only a prefetch (the server enforces RBAC
// per GET), but firing requests a role can never use wastes a cold HF
// Space wake-up and spams 403s:
//   receptionist — no expenses, inventory, labs, or per-patient
//     clinical data (front-desk work: patients, appointments,
//     payments, next-visit requests).
//   accountant — no clinical data and no inventory (finance work:
//     payments, expenses, dashboard stats).
//   doctor — no expenses and no inventory (clinical work).
// Any other role (admin, manager, nurse, assistant, …) and an unknown
// or not-yet-loaded role fail open: no role exclusion, only the
// feature filter below applies.
const ROLE_EXCLUDED_COLLECTION_KEYS = {
    receptionist: new Set(['expenses', 'materials', 'stock', 'categories', 'warehouses', 'lab-orders', 'laboratories']),
    accountant: new Set(['materials', 'stock', 'categories', 'warehouses']),
    doctor: new Set(['expenses', 'materials', 'stock', 'categories', 'warehouses']),
};

/** Per-patient clinical warm-up is clinical data: receptionists and accountants never need it. */
export function mayWarmPatientClinical(role = useAuthStore.getState().user?.role) {
    return role !== 'receptionist' && role !== 'accountant';
}

/**
 * M3 (PR #391) — the collections this session may warm. SUPER_ADMIN is
 * skipped entirely: a super admin has no clinic data, so warming would
 * fire ~248 requests that can only 403 or return cross-tenant data.
 * Otherwise collections are filtered by the tenant's entitlement
 * features AND by the user's role (see ROLE_EXCLUDED_COLLECTION_KEYS);
 * when features are not loaded yet (empty map) everything the role
 * allows warms — the server still enforces RBAC per GET, warming is
 * only a prefetch, so fail-open here is safe and preserves boot
 * behaviour.
 */
export function collectionsToWarm() {
    const role = useAuthStore.getState().user?.role;
    if (role === 'super_admin') return [];
    const excluded = ROLE_EXCLUDED_COLLECTION_KEYS[role] || null;
    const features = useTenantStore.getState().features || {};
    if (Object.keys(features).length === 0) {
        return excluded ? GLOBAL_COLLECTIONS.filter((collection) => !excluded.has(collection.key)) : GLOBAL_COLLECTIONS;
    }
    return GLOBAL_COLLECTIONS.filter((collection) => (!collection.feature || features[collection.feature] === true)
        && !(excluded && excluded.has(collection.key)));
}

/** Fetch one collection, reporting syncing → done/failed. Never throws. */
async function runCollection(collection, onCollection) {
    onCollection?.(collection.key, { status: 'syncing', label: collection.label });
    try {
        const value = await collection.run();
        onCollection?.(collection.key, { status: 'done', label: collection.label });
        return { status: 'fulfilled', value };
    } catch (error) {
        onCollection?.(collection.key, { status: 'failed', label: collection.label, error: error?.message || 'failed' });
        return { status: 'rejected', reason: error };
    }
}

async function warmDirectoryPages(firstPageResult) {
    // Walk the remaining directory pages so the patient mirror holds the
    // whole directory (offline search must find older patients too, not
    // just the first 30). Capped; each page is one GET. The first page
    // keeps the screens' exact parameters so its read-cache key matches
    // what the Patients fallback looks up; later pages use limit 100.
    let page = firstPageResult?.value?.data ?? null;
    let cursor = page?._pagination?.next_cursor ?? null;
    let hasMore = page?._pagination?.has_more === true;
    let pagesFetched = 1;
    while (hasMore && cursor && pagesFetched < MAX_DIRECTORY_PAGES) {
        const result = await getPatientDirectory({ q: '', cursor, limit: 100, scope: 'all' }).then(
            (value) => ({ ok: true, value }),
            () => ({ ok: false }),
        );
        if (!result.ok) return;
        pagesFetched += 1;
        page = result.value?.data ?? null;
        cursor = page?._pagination?.next_cursor ?? null;
        hasMore = page?._pagination?.has_more === true;
    }
}

/**
 * Pre-warm the offline read cache and the local data mirror.
 *
 * @param {Object} [options]
 * @param {boolean} [options.force=false] Phase C: bypass the 5-minute
 *   throttle. The sync coordinator pulls with force after every flush
 *   so a sync that was interrupted (app killed mid-pull) resumes fully
 *   on the next run instead of being throttled away.
 * @param {Function} [options.onCollection] Phase C: per-collection
 *   status callback (key, { status: 'syncing'|'done'|'failed', label, error? }).
 * Returns true when a warm ran (even if some collections failed —
 * best-effort), false when skipped (web / not ONLINE / throttled /
 * already in flight and not forced — a forced call joins the in-flight
 * run instead of duplicating it).
 */
export async function warmReadCache({ force = false, onCollection = null } = {}) {
    if (!isCapacitorNative()) return false;
    if (getConnectionState() !== CONNECTION_STATES.ONLINE) return false;
    if (inFlight) return inFlight;
    if (!force && Date.now() - lastAttemptAt < MIN_INTERVAL_MS) return false;
    lastAttemptAt = Date.now();
    inFlight = (async () => {
        try {
            // M3: only the collections this session is entitled to.
            const collections = collectionsToWarm();
            if (collections.length === 0) return false;
            // Global collections first (one GET each, allSettled so one
            // failing list never blocks the rest). The response
            // interceptor writes each success into the read cache and
            // the mirror.
            const results = await Promise.all(
                collections.map((collection) => runCollection(collection, onCollection)),
            );
            const resultByKey = new Map(collections.map((collection, index) => [collection.key, results[index]]));
            // Directory walk (needs the first page's cursor chain).
            if (resultByKey.get('patients-directory')?.status === 'fulfilled') {
                onCollection?.('directory-pages', { status: 'syncing', label: 'صفحات دليل المرضى' });
                try {
                    await warmDirectoryPages(resultByKey.get('patients-directory'));
                    onCollection?.('directory-pages', { status: 'done', label: 'صفحات دليل المرضى' });
                } catch {
                    onCollection?.('directory-pages', { status: 'failed', label: 'صفحات دليل المرضى' });
                }
            }
            // Per-patient clinical for patients with an appointment in
            // the next 7 days (bounded; chunked so the burst stays small).
            // M3 follow-up: receptionists and accountants never warm
            // clinical data (see mayWarmPatientClinical).
            const appointments = resultByKey.get('appointments')?.status === 'fulfilled'
                ? resultByKey.get('appointments').value?.data
                : null;
            const patientIds = upcomingPatientIds(appointments);
            if (patientIds.length > 0 && mayWarmPatientClinical()) {
                onCollection?.('patient-clinical', { status: 'syncing', label: 'البيانات السريرية للمرضى القادمين' });
                for (let i = 0; i < patientIds.length; i += PATIENT_CHUNK_SIZE) {
                    const chunk = patientIds.slice(i, i + PATIENT_CHUNK_SIZE);
                    await Promise.allSettled(chunk.map((id) => warmPatientClinical(id)));
                }
                onCollection?.('patient-clinical', { status: 'done', label: 'البيانات السريرية للمرضى القادمين' });
            }
            return true;
        } catch {
            // A warm-up must never break boot or login, whatever fails.
            return false;
        } finally {
            inFlight = null;
        }
    })();
    return inFlight;
}

export function resetWarmReadCacheForTests() {
    inFlight = null;
    lastAttemptAt = 0;
}
