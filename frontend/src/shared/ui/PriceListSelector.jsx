import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';

const PriceListSelector = ({ value, onChange, disabled = false }) => {
    const { t } = useTranslation();
    const [lists, setLists] = useState([]);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        let cancelled = false;
        import('@/api').then(({ getPriceLists }) => {
            getPriceLists()
                .then(res => {
                    if (!cancelled) {
                        setLists(res?.data || []);
                    }
                })
                .catch(() => {
                    // 401 or other error: keep lists empty, user can still use "Default"
                    if (!cancelled) {
                        setLists([]);
                    }
                })
                .finally(() => {
                    if (!cancelled) {
                        setLoading(false);
                    }
                });
        });
        return () => {
            cancelled = true;
        };
    }, []);

    if (loading) return <div className="text-sm text-text-muted">{t('common.loading')}</div>;

    const valueStr = value === null || value === undefined ? '' : String(value);

    return (
        <select
            value={valueStr}
            disabled={disabled}
            onChange={e => {
                const v = e.target.value;
                onChange(v ? parseInt(v, 10) : null);
            }}
            className="w-full p-3 bg-white rounded-xl outline-none border border-gray-200 focus:border-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
        >
            <option value="">{t('patient_details.edit_modal.default_option')}</option>
            {Array.isArray(lists) && lists.map(l => (
                <option key={l.id} value={String(l.id)}>
                    {l.name} {l.type === 'insurance' ? t('patient_details.edit_modal.insurance_tag') : ''}
                </option>
            ))}
        </select>
    );
};

export default PriceListSelector;

