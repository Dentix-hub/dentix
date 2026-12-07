const CSV_DANGEROUS_PREFIXES = ['=', '+', '-', '@', '\t', '\r'];

/**
 * Neutralize spreadsheet formula injection while leaving non-string primitives untouched.
 * Matches backend sanitize_csv_text semantics in backend/services/finance_report_service.py.
 */
export function sanitizeCsvCell(value) {
    if (value === null || value === undefined) {
        return '';
    }
    if (typeof value !== 'string') {
        return value;
    }
    if (CSV_DANGEROUS_PREFIXES.some((prefix) => value.startsWith(prefix))) {
        return `'${value}`;
    }
    return value;
}

/**
 * Format and escape a CSV cell per RFC 4180 after formula neutralization.
 */
export function formatCsvCell(value, { alwaysQuote = false } = {}) {
    const text = String(sanitizeCsvCell(value));
    if (alwaysQuote || /[",\r\n]/.test(text)) {
        return `"${text.replace(/"/g, '""')}"`;
    }
    return text;
}

/**
 * Build a UTF-8 BOM CSV document with formula-safe headers and rows.
 */
export function buildCsvContent(headers, rows, { alwaysQuoteRows = false } = {}) {
    const headerLine = headers.map((header) => formatCsvCell(header)).join(',');
    const rowLines = rows.map((row) =>
        row.map((cell) => formatCsvCell(cell, { alwaysQuote: alwaysQuoteRows })).join(','),
    );
    return `\ufeff${[headerLine, ...rowLines].join('\n')}`;
}
