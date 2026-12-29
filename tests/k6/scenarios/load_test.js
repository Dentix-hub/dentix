import http from 'k6/http';
import { check, sleep, group } from 'k6';
import { config } from '../config.js';
import {
    login,
    getAuthHeaders,
    getV2FinancialHeaders,
    checkNo5xx,
} from '../utils.js';

export const options = {
    stages: [
        { duration: '30s', target: 20 },
        { duration: '1m', target: 40 },
        { duration: '5m', target: 40 },
        { duration: '30s', target: 0 },
    ],
    thresholds: { ...config.thresholds, checks: ['rate==1'] },
};

function unwrapData(res) {
    try {
        const body = res.json();
        return body && body.data !== undefined ? body.data : body;
    } catch {
        return null;
    }
}

export default function () {
    const clinicId = Math.floor(Math.random() * 8) + 1;
    const username = `admin_stress_${clinicId}`;
    const password = __ENV.STRESS_PASSWORD || '123456';

    const token = login(username, password);
    if (!token) return;

    const params = getAuthHeaders(token);
    const session = http.get(`${config.BASE_URL}/api/auth/session`, params);
    checkNo5xx(session, 'restore epoch discovery');
    const epoch = (unwrapData(session) || {}).restore_epoch;
    if (!check(session, {
        'authoritative restore epoch': (r) => r.status === 200 && Number.isSafeInteger(epoch) && epoch >= 0,
    })) return;

    group('Dashboard Flow', () => {
        const resDash = http.get(`${config.BASE_URL}/api/v1/stats/dashboard`, params);
        checkNo5xx(resDash, 'stats dashboard');
        check(resDash, { 'dashboard stats 200': (r) => r.status === 200 });
        sleep(1);
    });

    let createdPatient = null;
    group('Patient Management', () => {
        const resPatients = http.get(`${config.BASE_URL}/api/v1/patients?skip=0&limit=10`, params);
        checkNo5xx(resPatients, 'list patients');
        check(resPatients, { 'get patients 200': (r) => r.status === 200 });

        const uniqueSuffix = `${__VU}-${__ITER}-${Date.now()}`;
        const resCreate = http.post(
            `${config.BASE_URL}/api/v1/patients`,
            JSON.stringify({
                name: `K6 Synthetic ${uniqueSuffix}`,
                phone: `+2010${String(Date.now()).slice(-8)}`,
            }),
            params,
        );
        checkNo5xx(resCreate, 'create patient');
        if (check(resCreate, { 'create patient 200': (r) => r.status === 200 || r.status === 201 })) {
            createdPatient = unwrapData(resCreate);
            check(createdPatient, { 'created patient identity': (p) => Boolean(p && p.id) });
        }
        sleep(1);
    });

    group('Financial Write & Persistence Check', () => {
        if (createdPatient && createdPatient.id) {
            const idemKey = `k6-pay-${__VU}-${__ITER}-${Date.now()}`;
            const payPayload = JSON.stringify({
                patient_id: createdPatient.id,
                expected_clinic_file_number: createdPatient.clinic_file_number ?? 'unassigned',
                amount: 100.0,
                payment_method: 'cash',
                notes: 'k6 synthetic verification',
            });
            const payRes = http.post(
                `${config.BASE_URL}/api/v1/payments`,
                payPayload,
                getV2FinancialHeaders(token, idemKey, epoch),
            );
            checkNo5xx(payRes, 'create payment');
            const paidOk = check(payRes, {
                'create payment 200': (r) => r.status === 200 || r.status === 201,
            });
            if (paidOk) {
                const listPay = http.get(
                    `${config.BASE_URL}/api/v1/payments?patient_id=${createdPatient.id}`,
                    params,
                );
                checkNo5xx(listPay, 'list payments');
                const rows = unwrapData(listPay);
                const receipt = unwrapData(payRes);
                check(listPay, {
                    'one exact persisted receipt for new patient': (r) => r.status === 200 &&
                        Array.isArray(rows) && rows.length === 1 && receipt && receipt.id &&
                        rows[0].id === receipt.id && rows[0].patient_id === createdPatient.id &&
                        Number(rows[0].amount) === 100,
                    'persisted payment count >= 1': () => Array.isArray(rows) && rows.length >= 1,
                });
            }
        }
        sleep(1);
    });

    group('Appointments & Bounded Labs', () => {
        const resAppt = http.get(`${config.BASE_URL}/api/v1/appointments/?skip=0&limit=20`, params);
        checkNo5xx(resAppt, 'get appointments');
        check(resAppt, { 'get appointments 200': (r) => r.status === 200 });

        const resLabs = http.get(`${config.BASE_URL}/api/v1/lab-orders?skip=0&limit=20`, params);
        checkNo5xx(resLabs, 'get lab-orders');
        check(resLabs, { 'get lab-orders 200': (r) => r.status === 200 });
        sleep(1);
    });
}
