import { describe, expect, it } from 'vitest';
import {
    extractLabLinkOrderId,
    extractInlineLabLinkOrderId,
    isInternalLabLinkNote,
    formatTreatmentNotesForDisplay,
    stripInternalLabLinkToken,
    mergeNotesWithLabLinkToken,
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

    it('extracts, strips, and re-merges inline Link:LabOrder:<id> tokens in mixed notes', () => {
        expect(extractInlineLabLinkOrderId('Check margin Link:LabOrder:42')).toBe('42');
        expect(extractInlineLabLinkOrderId('Link:LabOrder:7')).toBe('7');
        expect(extractInlineLabLinkOrderId('Regular note only')).toBeNull();

        expect(stripInternalLabLinkToken('Check margin Link:LabOrder:42')).toBe('Check margin');
        expect(stripInternalLabLinkToken('Check margin\nLink:LabOrder:42')).toBe('Check margin');
        expect(stripInternalLabLinkToken('Link:LabOrder:42')).toBe('');

        expect(mergeNotesWithLabLinkToken('Updated doctor note', '42')).toBe('Updated doctor note\nLink:LabOrder:42');
        expect(mergeNotesWithLabLinkToken('', '42')).toBe('Link:LabOrder:42');
        expect(mergeNotesWithLabLinkToken('Doctor note', null)).toBe('Doctor note');
    });
});
