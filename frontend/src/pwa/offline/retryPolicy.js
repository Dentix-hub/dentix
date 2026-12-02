// React Query retry policy for the daily lists in the Capacitor app.
//
// A cold Hugging Face Space can take longer than one 90s request to wake,
// so a single attempt is not enough to load a list on a cold open — but
// 4xx responses (bad request, auth, not found) will never succeed on
// retry and must fail fast instead of burning minutes of loading spinners.
// Network/timeout errors (no response at all) and 5xx are retried: up to
// 3 attempts in Capacitor mode (the cold-start case), 1 on the web
// (unchanged behaviour there).
import { isCapacitorNative } from '../../api/capacitorAuth';

export function coldStartRetry(failureCount, error) {
    const status = error?.response?.status;
    if (status && status < 500) return false;
    const maxRetries = isCapacitorNative() ? 3 : 1;
    return failureCount < maxRetries;
}

export function coldStartRetryDelay(attemptIndex) {
    return Math.min(1000 * 2 ** attemptIndex, 10000);
}
