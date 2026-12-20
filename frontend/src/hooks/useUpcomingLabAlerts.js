import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getUpcomingLabAlerts } from '@/api/labs';
import { queryKeys } from '@/lib/queryClient';

export function useUpcomingLabAlerts({ enabled = true } = {}) {
    const query = useQuery({
        queryKey: queryKeys.upcomingLabAlerts,
        queryFn: async () => {
            const res = await getUpcomingLabAlerts();
            const raw = Array.isArray(res?.data?.data)
                ? res.data.data
                : (Array.isArray(res?.data) ? res.data : []);
            return raw;
        },
        enabled: Boolean(enabled),
        staleTime: 60 * 1000,
        retry: false,
    });

    const alerts = useMemo(() => {
        if (!Array.isArray(query.data)) return [];
        return query.data.filter(
            (item) => item && item.order_id != null && item.appointment_id != null,
        );
    }, [query.data]);

    const alertsByAppointmentId = useMemo(() => {
        const map = new Map();
        for (const alert of alerts) {
            const key = alert.appointment_id;
            const list = map.get(key) || [];
            list.push(alert);
            map.set(key, list);
        }
        return map;
    }, [alerts]);

    return {
        alerts,
        alertsByAppointmentId,
        isLoading: query.isLoading,
    };
}
