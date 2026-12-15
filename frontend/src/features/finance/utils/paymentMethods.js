export const PAYMENT_METHODS = [
    { value: 'cash', labelKey: 'finance.payments.methods.cash', fallbackAr: 'نقدي' },
    { value: 'card', labelKey: 'finance.payments.methods.card', fallbackAr: 'بطاقة' },
    { value: 'instapay', labelKey: 'finance.payments.methods.instapay', fallbackAr: 'إنستاباي' },
    { value: 'bank_transfer', labelKey: 'finance.payments.methods.bank_transfer', fallbackAr: 'تحويل بنكي' },
    { value: 'vodafone_cash', labelKey: 'finance.payments.methods.vodafone_cash', fallbackAr: 'محفظة إلكترونية' },
    { value: 'insurance', labelKey: 'finance.payments.methods.insurance', fallbackAr: 'تأمين' },
    { value: 'cheque', labelKey: 'finance.payments.methods.cheque', fallbackAr: 'شيك' },
    { value: 'other', labelKey: 'finance.payments.methods.other', fallbackAr: 'أخرى' },
];

export function getPaymentMethodLabel(method, t) {
    const normalized = String(method || 'cash').trim().toLowerCase();
    const entry = PAYMENT_METHODS.find((item) => item.value === normalized) || PAYMENT_METHODS[0];
    if (typeof t === 'function') {
        return t(entry.labelKey, entry.fallbackAr);
    }
    return entry.fallbackAr;
}
