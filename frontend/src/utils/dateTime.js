export const DEFAULT_TENANT_TIMEZONE = 'Africa/Cairo';

/**
 * Return YYYY-MM-DD for an instant as seen in the clinic/tenant timezone.
 * Business-day grouping must not depend on the viewer browser timezone.
 */
export function getDateInTimeZone(timeZone = DEFAULT_TENANT_TIMEZONE, value = new Date()) {
    const instant = value instanceof Date ? value : new Date(value);
    const partsFor = (zone) => new Intl.DateTimeFormat('en-CA', {
        timeZone: zone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
    }).formatToParts(instant);

    let parts;
    try {
        parts = partsFor(timeZone || DEFAULT_TENANT_TIMEZONE);
    } catch {
        parts = partsFor(DEFAULT_TENANT_TIMEZONE);
    }

    const values = Object.fromEntries(
        parts.filter((part) => part.type !== 'literal').map((part) => [part.type, part.value])
    );
    return `${values.year}-${values.month}-${values.day}`;
}

/**
 * Appointment.date_time is a clinic-local wall-clock string in the current
 * DENTIX schema. Compare its date prefix directly; never convert it to UTC.
 */
export function selectAppointmentsForBusinessDate(appointments, businessDate) {
    if (!businessDate || !Array.isArray(appointments)) return [];
    return appointments.filter((appointment) => appointment?.date_time?.startsWith(businessDate));
}

const NAIVE_DATE_ONLY_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const NAIVE_TIMESTAMP_PATTERN = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)$/;

/**
 * Parse backend naive UTC timestamps unambiguously as UTC instants.
 */
export function parseBackendUtcInstant(value) {
    if (!value) return null;
    if (value instanceof Date) {
        return Number.isNaN(value.getTime()) ? null : value;
    }
    const raw = String(value).trim();
    if (!raw) return null;
    if (NAIVE_TIMESTAMP_PATTERN.test(raw)) {
        const normalized = `${raw.replace(' ', 'T')}Z`;
        const parsed = new Date(normalized);
        return Number.isNaN(parsed.getTime()) ? null : parsed;
    }
    const parsed = new Date(raw);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
}

/**
 * Format a backend date/timestamp in the clinic timezone without UTC day drift.
 * Pure YYYY-MM-DD calendar dates are preserved verbatim without timezone shift.
 */
export function formatClinicDate(value, { locale, timeZone = DEFAULT_TENANT_TIMEZONE } = {}) {
    if (!value) return '-';
    const raw = typeof value === 'string' ? value.trim() : '';
    const dateOnlyMatch = NAIVE_DATE_ONLY_PATTERN.exec(raw);
    if (dateOnlyMatch) {
        const year = Number(dateOnlyMatch[1]);
        const month = Number(dateOnlyMatch[2]);
        const day = Number(dateOnlyMatch[3]);
        const utcDate = new Date(Date.UTC(year, month - 1, day));
        try {
            return new Intl.DateTimeFormat(locale, { timeZone: 'UTC' }).format(utcDate);
        } catch {
            return raw;
        }
    }

    const instant = parseBackendUtcInstant(value);
    if (!instant) return '-';
    try {
        return new Intl.DateTimeFormat(locale, {
            timeZone: timeZone || DEFAULT_TENANT_TIMEZONE,
        }).format(instant);
    } catch {
        return new Intl.DateTimeFormat(locale, {
            timeZone: DEFAULT_TENANT_TIMEZONE,
        }).format(instant);
    }
}
