export const config = {
    BASE_URL: __ENV.BASE_URL || 'http://localhost:8000',
    ADMIN_USER: 'manager_1',
    ADMIN_PASS: '123456',

    thresholds: {
        http_req_duration: ['p(95)<2000'],
        http_req_failed: ['rate<0.01'],
        unexpected_5xx: ['count==0'],
    },

    headers: {
        'Content-Type': 'application/json',
    },
};
