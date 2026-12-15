import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { Save, Plus, Trash2, Printer } from 'lucide-react';
import { getSavedMedications, saveMedication, deleteSavedMedication, updateTenantSettings, getTenantSettings } from '@/api';
import { Button, ConfirmDialog } from '@/shared/ui';
export default function RxSettings({ setMessage }) {
    const { t } = useTranslation();
    const [headerInfo, setHeaderInfo] = useState({
        doctor_name: '',
        doctor_title: '',
        clinic_address: '',
        clinic_phone: ''
    });
    const [medications, setMedications] = useState([]);
    const [newMed, setNewMed] = useState({ name: '', default_dose: '', notes: '' });
    const [loading, setLoading] = useState(false);
    const [deleteMedId, setDeleteMedId] = useState(null);
    useEffect(() => {
        loadData();
    }, []);
    const loadData = async () => {
        try {
            const [settingsRes, medsRes] = await Promise.all([
                getTenantSettings(),
                getSavedMedications()
            ]);
            // Populate header info if exists
            setHeaderInfo({
                doctor_name: settingsRes.data.doctor_name || '',
                doctor_title: settingsRes.data.doctor_title || '',
                clinic_address: settingsRes.data.clinic_address || '',
                clinic_phone: settingsRes.data.clinic_phone || ''
            });
            setMedications(medsRes.data);
        } catch (err) {
            logger.error(err);
        }
    };
    const handleSaveHeader = async () => {
        setLoading(true);
        try {
            await updateTenantSettings(headerInfo);
            setMessage({ type: 'success', text: t('rx_settings.messages.header_saved') });
        } catch (err) {
            setMessage({ type: 'error', text: t('rx_settings.messages.save_failed') });
        } finally {
            setLoading(false);
        }
    };
    const handleAddMedication = async (e) => {
        e.preventDefault();
        if (!newMed.name) return;
        try {
            const res = await saveMedication(newMed);
            setMedications([...medications, res.data]);
            setNewMed({ name: '', default_dose: '', notes: '' });
            setMessage({ type: 'success', text: t('rx_settings.messages.med_added') });
        } catch (err) {
            setMessage({ type: 'error', text: err.response?.data?.detail || t('rx_settings.messages.add_failed') });
        }
    };
    const handleDeleteMed = (id) => {
        setDeleteMedId(id);
    };
    const confirmDeleteMed = async () => {
        if (!deleteMedId) return;
        const targetId = deleteMedId;
        try {
            await deleteSavedMedication(targetId);
            setMedications(prev => prev.filter(m => m.id !== targetId));
            setMessage({ type: 'success', text: t('rx_settings.messages.deleted') });
        } catch (err) {
            setMessage({ type: 'error', text: t('rx_settings.messages.delete_failed') });
        }
    };
    return (
        <div className="space-y-8 divide-y divide-border">
            {/* Header Settings Section */}
            <div className="space-y-5">
                <div className="flex items-start gap-3">
                    <Printer size={20} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
                    <div>
                        <h3 className="text-lg font-bold text-text-primary">{t('rx_settings.title')}</h3>
                        <p className="text-sm text-text-secondary">{t('rx_settings.subtitle')}</p>
                    </div>
                </div>
                <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
                    <div>
                        <label htmlFor="rx-doctor-name" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('rx_settings.doctor_name')}</label>
                        <input
                            id="rx-doctor-name"
                            type="text"
                            value={headerInfo.doctor_name}
                            onChange={(e) => setHeaderInfo({ ...headerInfo, doctor_name: e.target.value })}
                            placeholder={t('rx_settings.doctor_name')}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                    </div>
                    <div>
                        <label htmlFor="rx-doctor-title" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('rx_settings.doctor_title')}</label>
                        <input
                            id="rx-doctor-title"
                            type="text"
                            value={headerInfo.doctor_title}
                            onChange={(e) => setHeaderInfo({ ...headerInfo, doctor_title: e.target.value })}
                            placeholder={t('rx_settings.doctor_title')}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                    </div>
                    <div>
                        <label htmlFor="rx-clinic-address" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('rx_settings.address')}</label>
                        <input
                            id="rx-clinic-address"
                            type="text"
                            value={headerInfo.clinic_address}
                            onChange={(e) => setHeaderInfo({ ...headerInfo, clinic_address: e.target.value })}
                            placeholder={t('rx_settings.address')}
                            className="w-full rounded-control border border-border bg-surface p-3 text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                    </div>
                    <div>
                        <label htmlFor="rx-clinic-phone" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('rx_settings.phone')}</label>
                        <input
                            id="rx-clinic-phone"
                            type="text"
                            dir="ltr"
                            value={headerInfo.clinic_phone}
                            onChange={(e) => setHeaderInfo({ ...headerInfo, clinic_phone: e.target.value })}
                            placeholder="010xxxxxxx"
                            className="w-full rounded-control border border-border bg-surface p-3 text-start tabular-nums text-text-primary outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        />
                    </div>
                </div>
                <div className="flex justify-end">
                    <Button
                        type="button"
                        variant="primary"
                        icon={Save}
                        isLoading={loading}
                        onClick={handleSaveHeader}
                    >
                        {t('rx_settings.save')}
                    </Button>
                </div>
            </div>
            {/* Saved Medications Section */}
            <div className="space-y-5 pt-8">
                <div>
                    <h3 className="text-lg font-bold text-text-primary">{t('rx_settings.saved_meds')}</h3>
                    <p className="text-sm text-text-secondary">{t('rx_settings.saved_meds_subtitle')}</p>
                </div>
                {/* Add Form */}
                <form onSubmit={handleAddMedication} className="grid grid-cols-1 items-end gap-4 rounded-card border border-border bg-surface-subtle/50 p-4 md:grid-cols-4">
                    <div className="md:col-span-1">
                        <label htmlFor="rx-med-name" className="mb-1 block text-xs font-bold text-text-secondary">{t('rx_settings.med_name')}</label>
                        <input
                            id="rx-med-name"
                            type="text"
                            required
                            dir="ltr"
                            value={newMed.name}
                            onChange={(e) => setNewMed({ ...newMed, name: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface p-2 text-start text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('rx_settings.plac_name')}
                        />
                    </div>
                    <div className="md:col-span-1">
                        <label htmlFor="rx-med-dose" className="mb-1 block text-xs font-bold text-text-secondary">{t('rx_settings.dose')}</label>
                        <input
                            id="rx-med-dose"
                            type="text"
                            value={newMed.default_dose}
                            onChange={(e) => setNewMed({ ...newMed, default_dose: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface p-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('rx_settings.plac_dose')}
                        />
                    </div>
                    <div className="md:col-span-1">
                        <label htmlFor="rx-med-notes" className="mb-1 block text-xs font-bold text-text-secondary">{t('rx_settings.notes')}</label>
                        <input
                            id="rx-med-notes"
                            type="text"
                            value={newMed.notes}
                            onChange={(e) => setNewMed({ ...newMed, notes: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface p-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('rx_settings.plac_notes')}
                        />
                    </div>
                    <Button
                        type="submit"
                        variant="primary"
                        icon={Plus}
                        className="h-[42px]"
                    >
                        {t('rx_settings.add_btn')}
                    </Button>
                </form>
                {/* List */}
                <div className="overflow-x-auto">
                    <table className="w-full text-start">
                        <thead>
                            <tr className="border-b border-border text-sm text-text-secondary">
                                <th className="pb-3 pe-2 text-start">{t('rx_settings.table.name')}</th>
                                <th className="px-2 pb-3 text-start">{t('rx_settings.table.dose')}</th>
                                <th className="px-2 pb-3 text-start">{t('rx_settings.table.notes')}</th>
                                <th className="w-20 pb-3 ps-2"></th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                            {medications.length === 0 ? (
                                <tr>
                                    <td colSpan="4" className="py-8 text-center text-text-secondary">{t('rx_settings.table.empty')}</td>
                                </tr>
                            ) : (
                                medications.map(med => (
                                    <tr key={med.id} className="group transition-colors hover:bg-surface-hover/50">
                                        <td className="py-3 pe-2 text-start font-bold text-text-primary" dir="ltr">{med.name}</td>
                                        <td className="px-2 py-3 text-text-secondary">{med.default_dose}</td>
                                        <td className="px-2 py-3 text-sm text-text-muted">{med.notes}</td>
                                        <td className="py-3 ps-2 text-end">
                                            <button
                                                type="button"
                                                onClick={() => handleDeleteMed(med.id)}
                                                className="rounded-control p-1.5 text-rose-500 opacity-100 transition-colors hover:bg-rose-50 hover:text-rose-600 focus:opacity-100 md:opacity-0 md:group-hover:opacity-100 dark:hover:bg-rose-950/30"
                                                aria-label={t('rx_settings.messages.delete_btn', 'حذف')}
                                            >
                                                <Trash2 size={16} aria-hidden="true" />
                                            </button>
                                        </td>
                                    </tr>
                                ))
                            )}
                        </tbody>
                    </table>
                </div>
            </div>
            <ConfirmDialog
                isOpen={deleteMedId !== null}
                onClose={() => setDeleteMedId(null)}
                onConfirm={confirmDeleteMed}
                title={t('rx_settings.messages.confirm_title')}
                message={t('rx_settings.messages.delete_confirm')}
                confirmText={t('rx_settings.messages.delete_btn')}
                cancelText={t('rx_settings.messages.cancel_btn')}
                variant="danger"
            />
        </div>
    );
}

