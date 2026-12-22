import { describe, expect, it } from 'vitest';
import {
    extractLabLinkOrderId,
    isInternalLabLinkNote,
    formatTreatmentNotesForDisplay,
} from './formatClinicalNotes';

describe('formatClinicalNotes masking (Bug #16)', () => {
    it('extracts and formats exact singleton Link:LabOrder:<id> tokens cleanly without losing user notes', () => {
        expect(extractLabLinkOrderId('Link:LabOrder:17')).toBe('17');
        expect(isInternalLabLinkNote('Link:LabOrder:17')).toBe(true);
        expect(isInternalLabLinkNote('Regular clinical note')).toBe(false);

        const t = (key, def, opts) => (key.includes('linked_lab_order_badge') ? `مرتبط بطلب معمل #${opts?.id}` : def);
        const formatted = formatTreatmentNotesForDisplay('Link:LabOrder:17', t);
        expect(formatted).toBe('مرتبط بطلب معمل #17');
        expect(formatted).not.toContain('Link:LabOrder:');

        expect(formatTreatmentNotesForDisplay('Patient note Link:LabOrder:17', t)).toBe('Patient note');
        expect(formatTreatmentNotesForDisplay('Plain observation', t)).toBe('Plain observation');
    });
});
