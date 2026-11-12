import { describe, it, expect } from 'vitest';
import { formatAIResponse } from './aiResponseFormatter';

describe('T009 aiResponseFormatter Truthful Outcomes', () => {
    describe('WhatsApp Tools Unavailability', () => {
        it('never returns success type for send_appointment_reminders', () => {
            // Even if an older or erroneous response had success: true
            const mockOldResult = {
                success: true,
                tool: 'send_appointment_reminders',
                data: {
                    message: '✅ تم جدولة إرسال تذكيرات المواعيد ليوم tomorrow عبر واتساب.',
                    status: 'queued'
                }
            };
            const formatted = formatAIResponse(mockOldResult);
            // Must NOT format as green success
            expect(formatted.type).not.toBe('success');
            expect(formatted.type).toBe('warning');
        });

        it('formats honest unavailable send_appointment_reminders as warning', () => {
            const honestResult = {
                success: false,
                error: 'unavailable_external_integration',
                error_code: 'unavailable_external_integration',
                tool: 'send_appointment_reminders',
                message: 'خدمة إرسال تذكيرات المواعيد عبر واتساب غير متاحة حالياً لعدم توفر تكامل خارجي معتمد. لم يتم إرسال أو جدولة أي رسائل.',
                data: {
                    status: 'unavailable',
                    action: 'unavailable',
                    sent: false,
                    integration_status: 'not_configured'
                }
            };
            const formatted = formatAIResponse(honestResult);
            expect(formatted.type).toBe('warning');
            expect(formatted.content).toContain('غير مفعلة');
            expect(formatted.content).toContain('لم يتم إرسال أو جدولة');
        });

        it('never returns success type for send_whatsapp_message', () => {
            const mockOldResult = {
                success: true,
                tool: 'send_whatsapp_message',
                data: {
                    message: '✅ تم إرسال الرسالة إلى Ali',
                    status: 'sent'
                }
            };
            const formatted = formatAIResponse(mockOldResult);
            // Must NOT format as green success
            expect(formatted.type).not.toBe('success');
            expect(formatted.type).toBe('warning');
        });

        it('formats honest unavailable send_whatsapp_message as warning', () => {
            const honestResult = {
                success: false,
                error: 'unavailable_external_integration',
                error_code: 'unavailable_external_integration',
                tool: 'send_whatsapp_message',
                message: 'خدمة إرسال رسائل واتساب غير متاحة حالياً لعدم توفر تكامل خارجي معتمد. لم يتم إرسال الرسالة إلى Ali.',
                data: {
                    status: 'unavailable',
                    action: 'unavailable',
                    sent: false,
                    integration_status: 'not_configured'
                }
            };
            const formatted = formatAIResponse(honestResult);
            expect(formatted.type).toBe('warning');
            expect(formatted.content).toContain('غير مفعلة');
            expect(formatted.content).toContain('لم يتم إرسال الرسالة');
        });
    });

    describe('Clinical Documentation Truthful Outcomes', () => {
        it('formats genuine persisted note as success', () => {
            const savedResult = {
                success: true,
                tool: 'record_medical_note',
                data: {
                    message: '✅ تم تسجيل الملاحظة لـ أحمد',
                    action: 'note_recorded',
                    status: 'saved',
                    saved: true,
                    patient_name: 'أحمد'
                }
            };
            const formatted = formatAIResponse(savedResult);
            expect(formatted.type).toBe('success');
            expect(formatted.content).toContain('تم تسجيل الملاحظة');
        });

        it('formats unlinked note draft as warning, never green success', () => {
            const draftResult = {
                success: false,
                error: 'patient_required',
                error_code: 'patient_required',
                tool: 'record_medical_note',
                message: '📝 مسودة ملاحظة غير محفوظة (غير مرتبطة بمريض): فحص دوري. يرجى تحديد مريض لحفظها.',
                data: {
                    action: 'draft_created',
                    status: 'unsaved_draft',
                    saved: false,
                    requires_patient: true
                }
            };
            const formatted = formatAIResponse(draftResult);
            expect(formatted.type).not.toBe('success');
            expect(formatted.type).toBe('warning');
            expect(formatted.content).toContain('مسودة غير محفوظة');
        });
    });
});
