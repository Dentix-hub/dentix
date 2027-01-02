import { describe, it, expect } from 'vitest';
import { formatAIResponse, formatReadValue, toExactDecimalString } from './aiResponseFormatter';

/**
 * T032 — independently shaped, realistic AI read responses.  These fixtures
 * model the server's projected `display` envelopes and typed provenance, not
 * implementation internals.  Expected values come from the card (D12): zero,
 * exact decimals, unknown, missing and permission-redacted are distinct cases.
 */
const provenance = (overrides = {}) => ({
    tool: 'get_financial_record',
    source: 'finance_summary_v2:current_patient_debt',
    definition_version: 'finance-summary-v2',
    policy: 'RECEIVABLE_READ',
    period: { scope: 'all_time_as_of_now' },
    retrieved_at: '2026-11-19T10:15:00Z',
    status: 'ok',
    source_refs: [{ kind: 'patient', id: 1001 }],
    ...overrides,
});

const turn = (tool, result, extra = {}) => ({
    success: true,
    tool,
    message: result.message,
    risk_level: 'SAFE',
    data: result,
    freshness: {
        source: tool,
        source_service: result.provenance?.source,
        definition_version: result.provenance?.definition_version,
        policy: result.provenance?.policy,
        source_period: result.provenance?.period,
        fetched_at: result.provenance?.retrieved_at,
        status: result.provenance?.status,
    },
    ...extra,
});

describe('T032 real-shaped read formatter contracts', () => {
    describe('exact value semantics (no float or toFixed on strings/missing)', () => {
        it('toExactDecimalString preserves exact cents and never rounds a string', () => {
            expect(toExactDecimalString('250.50')).toBe('250.50');
            expect(toExactDecimalString('0.10')).toBe('0.10');
            expect(toExactDecimalString('0')).toBe('0.00');
            expect(toExactDecimalString('7.5')).toBe('7.50');
            expect(toExactDecimalString(null)).toBeNull();
            expect(toExactDecimalString('non-numeric')).toBeNull();
        });

        it('renders a legitimate zero distinctly from a missing amount', () => {
            const zero = formatReadValue({ state: 'zero', value: '0.00', currency: 'EGP' }, 'ar');
            const missing = formatReadValue({ state: 'missing', value: null }, 'ar');
            expect(zero).toContain('0.00');
            expect(zero).toContain('صفر');
            expect(missing).toContain('مفقود');
            expect(missing).not.toContain('0.00');
        });

        it('renders permission-redacted, unavailable and unknown as separate cases', () => {
            expect(formatReadValue({ state: 'permission_redacted', value: null }, 'ar')).toContain('محجوب');
            expect(formatReadValue({ state: 'unavailable', value: null }, 'ar')).toContain('غير متاح');
            expect(formatReadValue({ state: 'unknown', value: null }, 'ar')).toContain('غير معروف');
        });
    });

    describe('get_financial_record from a real-shaped Finance V2 result', () => {
        const financialResult = (display, overrides = {}) => ({
            success: true,
            message: 'الحساب المالي: مريض اختباري',
            total_invoiced: 900.0,
            total_paid: 400.0,
            remaining: 500.0,
            status: 'متبقي 500.00 جنيه',
            patient_name: 'مريض اختباري',
            patient_id: 1001,
            display,
            provenance: provenance(),
            ...overrides,
        });

        it('shows exact cents from the authoritative decimal string, never a float artifact', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', financialResult({
                    total_invoiced: { state: 'ok', value: '900.00', currency: 'EGP' },
                    total_paid: { state: 'ok', value: '400.00', currency: 'EGP' },
                    remaining: { state: 'ok', value: '500.00', currency: 'EGP' },
                })),
                'ar',
            );
            expect(formatted.content).toContain('900.00');
            expect(formatted.content).toContain('400.00');
            expect(formatted.content).toContain('500.00');
            expect(formatted.content).not.toContain('NaN');
            expect(formatted.provenance.source).toContain('finance_summary_v2');
            expect(formatted.provenance.policy).toBe('RECEIVABLE_READ');
            expect(formatted.provenance.retrievedAt).toBe('2026-11-19T10:15:00Z');
            expect(formatted.provenance.sourceRefs).toEqual([{ kind: 'patient', id: 1001 }]);
        });

        it('keeps a string decimal with exact cents instead of coercing or rounding it', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', financialResult({
                    total_invoiced: { state: 'ok', value: '1000.10', currency: 'EGP' },
                    total_paid: { state: 'ok', value: '999.60', currency: 'EGP' },
                    remaining: { state: 'ok', value: '0.50', currency: 'EGP' },
                })),
                'ar',
            );
            expect(formatted.content).toContain('1000.10');
            expect(formatted.content).toContain('0.50');
            expect(formatted.content).not.toContain('0.500000');
        });

        it('does not present a missing balance as zero or a confirmed report', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', financialResult({
                    remaining: { state: 'missing', value: null },
                }, {
                    message: 'المصدر غير متاح',
                    provenance: provenance({ status: 'unavailable', unavailable: true }),
                })),
                'ar',
            );
            expect(formatted.content).toContain('مفقود');
            expect(formatted.type).not.toBe('success');
            expect(formatted.provenance.status).toBe('unavailable');
        });

        it('reports permission-redacted finance fields without disclosing amounts', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', {
                    success: true,
                    message: 'تم حذف البيانات المالية غير المصرح بها لهذا الدور.',
                    display: { status: { state: 'redacted', value: null } },
                    redacted_fields: ['total_invoiced', 'total_paid', 'remaining'],
                    provenance: provenance({ status: 'permission_redacted', redacted_fields: ['remaining'] }),
                }),
                'ar',
            );
            expect(formatted.content).toContain('محجوب');
            expect(formatted.content).not.toContain('500.00');
            expect(formatted.content).not.toContain('900.00');
        });

        it('lists multiple patient matches without a confirmed summary or balances', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', {
                    success: true,
                    message: 'تم العثور على مريضين. يرجى تحديد الاسم بدقة:',
                    multiple: true,
                    patients: [{ id: 1, name: 'أحمد' }, { id: 2, name: 'أحمدalso' }],
                    display: { summary: { state: 'ambiguous', value: null } },
                    provenance: provenance({ status: 'ambiguous' }),
                }),
                'ar',
            );
            expect(formatted.type).toBe('info');
            expect(formatted.content).toContain('أحمد');
            expect(formatted.content).toContain('لا يوجد ملخص مؤكد');
            expect(formatted.content).not.toContain('جنيه');
        });
    });

    describe('source authority and clinical truthfulness', () => {
        it('attaches the price list source and exact price instead of a history average', () => {
            const formatted = formatAIResponse(
                turn('get_procedure_price', {
                    success: true,
                    message: 'السعر المعتمد لإجراء خلع من اللائحة الافتراضية: 1200.25 جنيه.',
                    display: {
                        price: { state: 'ok', value: '1200.25', currency: 'EGP' },
                        price_list: { state: 'ok', value: 'اللائحة الافتراضية' },
                    },
                    provenance: provenance({
                        tool: 'get_procedure_price',
                        source: 'pricing_service:default_price_list',
                        policy: 'REPORT_READ',
                    }),
                }),
                'ar',
            );
            expect(formatted.content).toContain('1200.25');
            expect(formatted.content).toContain('اللائحة الافتراضية');
            expect(formatted.provenance.source).toContain('pricing_service');
        });

        it('preserves clinical negation and never claims a real report from dictation', () => {
            const formatted = formatAIResponse(
                turn('parse_medical_dictation', {
                    success: true,
                    message: 'تم تحليل إجراء واحد: لا يوجد تسوس في الضرس 16 (اشتباه فقط).',
                    display: { analysis: { state: 'ambiguous', value: null, note: 'تحليل أولي من الإملاء؛ ليس تقريراً سريرياً معتمداً.' } },
                    provenance: provenance({ tool: 'parse_medical_dictation', source: 'scribe:dictation_analysis', status: 'ambiguous' }),
                }),
                'ar',
            );
            expect(formatted.content).toContain('لا يوجد تسوس');
            expect(formatted.content).toContain('ليس تقريراً سريرياً معتمداً');
        });

        it('redacts per-patient cost for a clinical actor without finance permission', () => {
            const formatted = formatAIResponse(
                turn('get_patient_file', {
                    success: true,
                    message: 'ملف المريض: مريض اختباري',
                    patient: { id: 1001, name: 'مريض اختباري', age: 0, phone: null, medical_history: null },
                    recent_treatments: [{ id: 7, procedure: 'خلع', cost: 800 }],
                    display: {
                        medical_history: { state: 'missing', value: null },
                        treatment_costs: [{ state: 'permission_redacted', value: null }],
                    },
                    provenance: provenance({ tool: 'get_patient_file', source: 'patient_visibility_service:patient_file', policy: 'PATIENT_READ' }),
                }),
                'ar',
            );
            expect(formatted.content).toContain('محجوب بصلاحية');
            expect(formatted.content).not.toContain('800');
            expect(formatted.content).toContain('العمر: 0');
            expect(formatted.content).toContain('مفقود');
        });
    });

    describe('AR/EN scoped panel conventions', () => {
        it('emits English provenance labels when the panel locale is en', () => {
            const formatted = formatAIResponse(
                turn('get_financial_record', {
                    success: true,
                    message: 'Balance for test patient',
                    display: { remaining: { state: 'permission_redacted', value: null } },
                    provenance: provenance({ policy: 'RECEIVABLE_READ' }),
                }),
                'en',
            );
            expect(formatted.content).toContain('Source:');
            expect(formatted.content).toContain('Policy: RECEIVABLE_READ');
            expect(formatted.content).toContain('Retrieved at:');
            expect(formatted.content).toContain('Permission-redacted');
        });
    });
});

describe('Chat bodies and standalone text', () => {
    it('keeps metadata available without reading it aloud or printing it inline', () => {
        const reply = formatAIResponse({
            success: true, tool: 'get_users_list', data: {
                message: 'Team', users: [{ full_name: 'Sample', role: 'doctor' }],
                provenance: { source: 'user_repository:tenant_rows', policy: 'SYSTEM_CONFIG' },
            },
        }, 'en');
        expect(reply.body).toContain('Sample');
        expect(reply.body).not.toMatch(/user_repository|SYSTEM_CONFIG/);
        expect(reply.provenance.policy).toBe('SYSTEM_CONFIG');
        expect(reply.content).toContain('Source: user_repository:tenant_rows');
    });

    it('keeps zero, redacted, and missing entries separate without using a rounded summary', () => {
        const reply = formatAIResponse({
            success: true, tool: 'get_patients_with_balance', data: {
                message: '💳 المرضى المدينين: 22 مريض\nBlocked 999',
                patients: [{ name: 'First', balance: 999 }, { name: 'Second', balance: 999 }],
                display: {
                    total_outstanding: { state: 'zero', value: '0.00' },
                    balances: [{ state: 'permission_redacted', value: null }, null],
                },
            },
        }, 'en');
        expect(reply.body).toContain('22');
        expect(reply.body).toContain('0.00 (zero)');
        expect(reply.body).toContain('Permission-redacted');
        expect(reply.body).toContain('Missing');
        expect(reply.body).not.toContain('999');
    });

    it('never pairs a blocked debtor result with a raw list', () => {
        const reply = formatAIResponse({
            success: true, tool: 'get_patients_with_balance', data: {
                message: 'Blocked 999', patients: [{ name: 'Blocked', balance: 999 }],
                provenance: { status: 'permission_redacted' },
            },
        }, 'en');
        expect(reply.body).toBe('Permission-redacted');
        expect(reply.balanceList).toBeUndefined();
        expect(reply.content).not.toContain('999');
    });
});

it('retains the exact amount once in the financial reply and keeps a distinct status', () => {
    const data = {
        success: true, tool: 'get_financial_record',
        data: { message: 'Test', remaining: '123.45', status: 'متبقي 123.45 جنيه' },
    };
    expect(formatAIResponse(data).body.match(/123\.45/g)).toHaveLength(1);
    data.data.status = 'تمت المراجعة';
    expect(formatAIResponse(data).body).toContain(data.data.status);
});
