/**
 * Canonical patient identity helper for v2 financial write contracts.
 *
 * Strictly derives `expected_clinic_file_number` from the own property
 * `clinic_file_number` on a patient object:
 * - explicit `null` or `''` -> `'unassigned'`
 * - positive number / non-empty string -> value as-is
 * - missing property / `undefined` / unloaded object -> `undefined`
 *
 * Never falls back to `patient.id` or legacy `file_number`.
 */
export function resolveExpectedClinicFileNumber(patient) {
    if (!patient || typeof patient !== 'object') {
        return undefined;
    }
    if (!Object.prototype.hasOwnProperty.call(patient, 'clinic_file_number')) {
        return undefined;
    }
    const rawFile = patient.clinic_file_number;
    if (rawFile === undefined) {
        return undefined;
    }
    if (rawFile === null || rawFile === '') {
        return 'unassigned';
    }
    return rawFile;
}
