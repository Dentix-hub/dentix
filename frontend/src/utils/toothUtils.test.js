import { describe, expect, it } from 'vitest';
import {
    formatTreatmentTeeth,
    parseTreatmentTeeth,
    treatmentMatchesTooth,
} from './toothUtils';

describe('multi-tooth treatment helpers', () => {
    it('parses comma-separated tooth_numbers with deduplication and fallback to tooth_number', () => {
        expect(parseTreatmentTeeth({ tooth_number: 14, tooth_numbers: '14, 15, 16, 15' })).toEqual(['14', '15', '16']);
        expect(parseTreatmentTeeth({ tooth_number: 21 })).toEqual(['21']);
        expect(parseTreatmentTeeth({ tooth_number: null, tooth_numbers: null })).toEqual([]);
        expect(parseTreatmentTeeth('14, 15, 16')).toEqual(['14', '15', '16']);
    });

    it('formats combined teeth in Palmer or FDI notation', () => {
        const bridge = { tooth_number: 14, tooth_numbers: '14, 15, 16' };
        expect(formatTreatmentTeeth(bridge)).toBe('UR4, UR5, UR6');
        expect(formatTreatmentTeeth(bridge, { notation: 'fdi' })).toBe('14, 15, 16');
        expect(formatTreatmentTeeth({}, { empty: '' })).toBe('');
    });

    it('matches any member tooth of a combined treatment', () => {
        const bridge = { tooth_number: 14, tooth_numbers: '14, 15, 16' };
        expect(treatmentMatchesTooth(bridge, '14')).toBe(true);
        expect(treatmentMatchesTooth(bridge, 15)).toBe(true);
        expect(treatmentMatchesTooth(bridge, 'UR6')).toBe(true);
        expect(treatmentMatchesTooth(bridge, '26')).toBe(false);
    });
});
