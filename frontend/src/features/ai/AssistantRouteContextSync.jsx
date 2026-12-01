import { useLayoutEffect, useRef } from 'react';
import { useMatch } from 'react-router-dom';
import { useAssistantPanelStore } from './assistantPanel.store';

export default function AssistantRouteContextSync() {
    const match = useMatch('/patients/:id');
    const routeId = Number(match?.params.id);
    const patientId = Number.isSafeInteger(routeId) && routeId > 0 ? routeId : null;
    const previousPatientId = useRef(patientId);

    useLayoutEffect(() => {
        const previous = previousPatientId.current;
        previousPatientId.current = patientId;
        if (previous === patientId) return;

        const panel = useAssistantPanelStore.getState();
        if (!panel.isOpen) return;

        if (patientId !== null) {
            panel.rebindToContext({
                kind: 'patient',
                patientId,
                source: 'patient_chart',
                sourceRefs: [{ kind: 'patient', id: patientId }],
            });
        } else if (panel.context.source === 'patient_chart') {
            panel.close();
        }
    }, [patientId]);

    return null;
}
