import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
    native: true,
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => mocks.native },
}));

import { coldStartRetry, coldStartRetryDelay } from './retryPolicy';

const networkError = () => {
    const error = new Error('timeout of 90000ms exceeded');
    error.code = 'ECONNABORTED';
    return error;
};
const serverError = () => ({ response: { status: 503 } });
const clientError = () => ({ response: { status: 404 } });
const authError = () => ({ response: { status: 401 } });

describe('coldStartRetry', () => {
    beforeEach(() => {
        mocks.native = true;
    });

    it('retries network/timeout errors up to 3 times in Capacitor mode', () => {
        expect(coldStartRetry(0, networkError())).toBe(true);
        expect(coldStartRetry(1, networkError())).toBe(true);
        expect(coldStartRetry(2, networkError())).toBe(true);
        expect(coldStartRetry(3, networkError())).toBe(false);
    });

    it('retries 5xx errors in Capacitor mode', () => {
        expect(coldStartRetry(0, serverError())).toBe(true);
        expect(coldStartRetry(3, serverError())).toBe(false);
    });

    it('never retries 4xx errors — they will not succeed on retry', () => {
        expect(coldStartRetry(0, clientError())).toBe(false);
        expect(coldStartRetry(0, authError())).toBe(false);
    });

    it('keeps the web behaviour: at most 1 retry', () => {
        mocks.native = false;
        expect(coldStartRetry(0, networkError())).toBe(true);
        expect(coldStartRetry(1, networkError())).toBe(false);
        expect(coldStartRetry(0, clientError())).toBe(false);
    });
});

describe('coldStartRetryDelay', () => {
    it('backs off exponentially and caps at 10s', () => {
        expect(coldStartRetryDelay(0)).toBe(1000);
        expect(coldStartRetryDelay(1)).toBe(2000);
        expect(coldStartRetryDelay(2)).toBe(4000);
        expect(coldStartRetryDelay(10)).toBe(10000);
    });
});
