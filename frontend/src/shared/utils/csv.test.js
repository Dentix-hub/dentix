import { describe, it, expect } from 'vitest';
import { sanitizeCsvCell, formatCsvCell, buildCsvContent } from './csv';

describe('csv formula injection utilities', () => {
    it('prefixes formula trigger characters with a single quote', () => {
        expect(sanitizeCsvCell('=1+1')).toBe("'=1+1");
        expect(sanitizeCsvCell('@SUM(A1)')).toBe("'@SUM(A1)");
        expect(sanitizeCsvCell('+cmd|"/C calc"!A0')).toBe("'+cmd|\"/C calc\"!A0");
        expect(sanitizeCsvCell('-1+2')).toBe("'-1+2");
        expect(sanitizeCsvCell('\t=1+1')).toBe("'\t=1+1");
        expect(sanitizeCsvCell('\r=1+1')).toBe("'\r=1+1");
    });

    it('leaves safe strings, nulls, and numeric values unchanged', () => {
        expect(sanitizeCsvCell('Safe Clinic')).toBe('Safe Clinic');
        expect(sanitizeCsvCell(150)).toBe(150);
        expect(sanitizeCsvCell(-42)).toBe(-42);
        expect(sanitizeCsvCell(null)).toBe('');
        expect(sanitizeCsvCell(undefined)).toBe('');
    });

    it('neutralizes formulas and escapes RFC 4180 characters when building CSV documents', () => {
        const csv = buildCsvContent(
            ['Clinic', '=Header', 'Amount'],
            [
                ['=1+1', 500, 'Normal'],
                ['@SUM(A1)', 'Say "Hi", Now', -5],
            ],
        );

        expect(csv.startsWith('\ufeff')).toBe(true);
        const lines = csv.slice(1).split('\n');
        expect(lines).toEqual([
            "Clinic,'=Header,Amount",
            "'=1+1,500,Normal",
            '\'@SUM(A1),"Say ""Hi"", Now",-5',
        ]);
    });

    it('supports alwaysQuoteRows while still neutralizing formulas inside quotes', () => {
        expect(formatCsvCell('=1+1', { alwaysQuote: true })).toBe('"\'=1+1"');
        expect(formatCsvCell('@SUM(A1)', { alwaysQuote: true })).toBe('"\'@SUM(A1)"');
    });
});
