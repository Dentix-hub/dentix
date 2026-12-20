/**
 * Shared WhatsApp wa.me URL builder reusing Egyptian phone normalization
 * from PatientTable.jsx.
 */
export function buildWhatsAppHref(phone, message = '') {
    if (!phone) return null;
    const digits = String(phone).replace(/\D/g, '');
    if (!digits) return null;
    const international = digits.startsWith('00')
        ? digits.slice(2)
        : digits.startsWith('0')
            ? `20${digits.slice(1)}`
            : digits;
    const trimmed = String(message || '').trim();
    if (!trimmed) {
        return `https://wa.me/${international}`;
    }
    return `https://wa.me/${international}?text=${encodeURIComponent(trimmed)}`;
}
