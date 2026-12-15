import { useState } from 'react';
import { Save } from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { createWarehouse } from '@/api/inventory';
import { Button, Input, Modal, Select, toast } from '@/shared/ui';
import { useTranslation } from 'react-i18next';

const AddWarehouseModal = ({ isOpen, onClose, onSuccess }) => {
    const { t } = useTranslation();
    const queryClient = useQueryClient();
    const [name, setName] = useState('');
    const [type, setType] = useState('MAIN'); // MAIN, CLINIC

    const handleClose = () => {
        setName('');
        setType('MAIN');
        onClose();
    };

    const mutation = useMutation({
        mutationFn: createWarehouse,
        onSuccess: (res) => {
            queryClient.invalidateQueries({ queryKey: ['inventory-warehouses'] });
            queryClient.invalidateQueries({ queryKey: ['warehouses'] });
            toast.success(t('inventory.warehouses.add_success', 'تم إضافة المخزن بنجاح'));
            if (onSuccess) onSuccess(res.data);
            handleClose();
        },
        onError: (err) => {
            toast.error(t('inventory.warehouses.add_fail', 'فشل الإضافة') + ': ' + (err.response?.data?.detail || err.message));
        },
    });

    const handleSubmit = (e) => {
        e.preventDefault();
        if (!name.trim()) return;
        mutation.mutate({ name: name.trim(), type });
    };

    return (
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            title={t('inventory.warehouses.add_title', 'إضافة مخزن جديد')}
            size="sm"
        >
            <form onSubmit={handleSubmit} className="space-y-4">
                <Input
                    label={t('inventory.warehouses.name', 'اسم المخزن')}
                    type="text"
                    required
                    autoFocus
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder={t('inventory.warehouses.name_placeholder', 'مثال: المخزن الرئيسي')}
                />
                <Select
                    label={t('inventory.warehouses.type', 'النوع')}
                    value={type}
                    onChange={(e) => setType(e.target.value)}
                    placeholder={null}
                    options={[
                        { value: 'MAIN', label: t('inventory.warehouses.type_main', 'مخزن رئيسي (Main Warehouse)') },
                        { value: 'CLINIC', label: t('inventory.warehouses.type_clinic', 'عيادة / فرعي (Clinic)') },
                    ]}
                />
                <div className="flex justify-end gap-3 border-t border-border pt-4">
                    <Button type="button" variant="secondary" onClick={handleClose}>
                        {t('common.cancel', 'إلغاء')}
                    </Button>
                    <Button
                        type="submit"
                        variant="primary"
                        isLoading={mutation.isPending}
                        disabled={!name.trim()}
                        icon={Save}
                    >
                        {t('common.save', 'حفظ')}
                    </Button>
                </div>
            </form>
        </Modal>
    );
};

export default AddWarehouseModal;

