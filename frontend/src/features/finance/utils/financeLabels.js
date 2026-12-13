/**
 * Static translation helpers for expense categories and staff payroll roles.
 * Explicit switch statements keep every t() call statically analyzable.
 */

export function getExpenseCategoryLabel(category, t) {
    switch (category) {
        case 'Supplies':
            return t('finance.expenses.categories.supplies', 'مستلزمات طبية');
        case 'Utilities':
            return t('finance.expenses.categories.utilities', 'فواتير وخدمات');
        case 'Rent':
            return t('finance.expenses.categories.rent', 'إيجار');
        case 'Maintenance':
            return t('finance.expenses.categories.maintenance', 'صيانة');
        case 'Laboratory':
            return t('finance.expenses.categories.laboratory', 'معامل');
        case 'Salaries':
            return t('finance.expenses.categories.salaries', 'رواتب وأجور');
        case 'Other':
        case undefined:
        case null:
        case '':
            return t('finance.expenses.categories.other', 'أخرى');
        default:
            return category;
    }
}

export function getPayrollRoleLabel(role, t) {
    const normalized = typeof role === 'string' ? role.trim().toLowerCase() : '';
    switch (normalized) {
        case 'receptionist':
            return t('finance.payroll.roles.receptionist', 'استقبال');
        case 'nurse':
            return t('finance.payroll.roles.nurse', 'تمريض');
        case 'assistant':
            return t('finance.payroll.roles.assistant', 'مساعد طبيب');
        case 'accountant':
            return t('finance.payroll.roles.accountant', 'محاسب');
        case 'doctor':
            return t('finance.payroll.roles.doctor', 'طبيب');
        case 'admin':
            return t('finance.payroll.roles.admin', 'مدير');
        default:
            return role || '';
    }
}
