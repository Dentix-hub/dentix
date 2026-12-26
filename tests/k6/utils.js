import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { config } from './config.js';

export const unexpected5xx = new Counter('unexpected_5xx');

export function checkNo5xx(res, label = 'request') {
    const ok = res.status < 500;
    if (!ok) {
        unexpected5xx.add(1);
    }
    return check(res, {
        [`${label} no unexpected 5xx`]: () => ok,
    });
}

export function login(username, password) {
    const url = `${config.BASE_URL}/api/v1/auth/token`;
    const payload = {
        username: username,
        password: password,
    };

    const params = {
        headers: {
            'Content-Type': 'application/x-www-form-urlencoded',
        },
    };

    const res = http.post(url, payload, params);
    checkNo5xx(res, 'auth token');

    const isSuccess = check(res, {
        'login successful': (r) => r.status === 200,
        'has access token': (r) => r.json('access_token') !== undefined,
    });

    if (!isSuccess) {
        console.error(`Login failed for user ${username}: ${res.status} ${res.body}`);
        return null;
    }

    return res.json('access_token');
}

export function getAuthHeaders(token) {
    return {
        headers: {
            'Authorization': `Bearer ${token}`,
            'Content-Type': 'application/json',
        },
    };
}

export function getV2FinancialHeaders(token, idempotencyKey, restoreEpoch = 0) {
    return {
        headers: {
            'Authorization': `Bearer ${token}`,
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': idempotencyKey,
            'X-Tenant-Restore-Epoch': String(restoreEpoch),
        },
    };
}

export function getRandomItem(arr) {
    return arr[Math.floor(Math.random() * arr.length)];
}
