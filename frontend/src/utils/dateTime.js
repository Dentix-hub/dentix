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
 * Return the current clinic wall-clock timestamp (YYYY-MM-DDTHH:mm:ss) for an
 * instant as seen in the clinic/tenant timezone, without timezone suffix.
 * Calendar views render naive appointment wall-clock strings, so FullCalendar's
 * live `now` must use the same clinic frame regardless of viewer timezone.
 */
export function getClinicWallClockIso(timeZone = DEFAULT_TENANT_TIMEZONE, value = new Date()) {
    const instant = value instanceof Date ? value : new Date(value);
    const partsFor = (zone) => new Intl.DateTimeFormat('en-CA', {
        timeZone: zone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hourCycle: 'h23',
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
    return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}:${values.second}`;
}

/**
 * Appointment.date_time is a clinic-local wall-clock string in the current
 * DENTIX schema. Compare its date prefix directly; never convert it to UTC.
 */
export function selectAppointmentsForBusinessDate(appointments, businessDate) {
    if (!businessDate || !Array.isArray(appointments)) return [];
    return appointments.filter((appointment) => appointment?.date_time?.startsWith(businessDate));
}

function _pad2(value) {
    return String(value).padStart(2, '0');
}

function _parseWallClockParts(value) {
    if (!value || typeof value !== 'string') return null;
    const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?/.exec(value.trim());
    if (!match) return null;
    return {
        year: Number(match[1]),
        month: Number(match[2]),
        day: Number(match[3]),
        hour: Number(match[4]),
        minute: Number(match[5]),
        second: Number(match[6] || 0),
    };
}

/**
 * Pure wall-clock arithmetic for appointment end time (never shifts through viewer browser TZ).
 * Example: 2027-05-10T23:30:00 + 60m -> 2027-05-11T00:30:00.
 */
export function computeWallClockEndIso(startWallClockIso, durationMinutes = 30) {
    const parts = _parseWallClockParts(startWallClockIso);
    if (!parts) return null;
    const ms = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second)
        + Number(durationMinutes || 30) * 60000;
    const end = new Date(ms);
    return `${end.getUTCFullYear()}-${_pad2(end.getUTCMonth() + 1)}-${_pad2(end.getUTCDate())}T${_pad2(end.getUTCHours())}:${_pad2(end.getUTCMinutes())}:${_pad2(end.getUTCSeconds())}`;
}

/**
 * Return true if an appointment's wall-clock interval [start, end) overlaps
 * the clinic-local calendar day [businessDate 00:00:00, nextDay 00:00:00).
 */
export function appointmentOverlapsBusinessDate(appointment, businessDate) {
    if (!appointment?.date_time || !businessDate) return false;
    const startParts = _parseWallClockParts(appointment.date_time);
    const dayMatch = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(businessDate).trim());
    if (!startParts || !dayMatch) return false;
    const apptStart = Date.UTC(
        startParts.year, startParts.month - 1, startParts.day,
        startParts.hour, startParts.minute, startParts.second,
    );
    const apptEnd = apptStart + Number(appointment.duration_minutes || 30) * 60000;
    const dayStart = Date.UTC(Number(dayMatch[1]), Number(dayMatch[2]) - 1, Number(dayMatch[3]), 0, 0, 0);
    const dayEnd = dayStart + 24 * 60 * 60000;
    return apptStart < dayEnd && apptEnd > dayStart;
}

/**
 * Return milliseconds until the next local midnight in the clinic timezone.
 */
export function msUntilNextClinicMidnight(timeZone = DEFAULT_TENANT_TIMEZONE, now = new Date()) {
    const instant = now instanceof Date ? now : new Date(now);
    const tz = timeZone || DEFAULT_TENANT_TIMEZONE;
    let parts;
    try {
        parts = new Intl.DateTimeFormat('en-CA', {
            timeZone: tz,
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
            hourCycle: 'h23',
        }).formatToParts(instant);
    } catch {
        return 60 * 60 * 1000;
    }
    const v = Object.fromEntries(parts.filter((p) => p.type !== 'literal').map((p) => [p.type, Number(p.value)]));
    const elapsedMs = ((v.hour * 3600) + (v.minute * 60) + v.second) * 1000 + instant.getMilliseconds();
    const remaining = (24 * 60 * 60 * 1000) - elapsedMs;
    return Math.max(1000, remaining + 250);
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
