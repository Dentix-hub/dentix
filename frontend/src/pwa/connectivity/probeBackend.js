import axios from 'axios';
import { API_URL } from '@/api/apiClient';
import { isCapacitorNative } from '@/api/capacitorAuth';

const PROBE_TIMEOUT_MS = 5000;

// Hugging Face Spaces cold-start: the first request after idle can take
// 30-60s+ while the container wakes up — and occasionally longer than a
// minute for a big FastAPI app. A 5s probe against a cold Space always
// fails and flips the app to DEGRADED ("الاتصال بالخادم غير مستقر") even
// though the backend is fine — it is just slow to wake. Inside the
// Capacitor app, give the probe as long as a normal API request (90s,
// matching the axios timeout) instead of crying wolf, and rely on the
// connectivity controller's retry loop (useConnectivity) to re-probe
// while the Space wakes rather than declaring DEGRADED after one
// slow probe.
const CAPACITOR_PROBE_TIMEOUT_MS = 90000;

/**
 * Lightweight same-origin backend reachability probe (plan §10.1).
 * Hits the public health endpoint; carries no PHI and no credentials beyond
 * normal cookies. Returns true only when the backend actually answered.
 */
export async function probeBackend({ timeoutMs = PROBE_TIMEOUT_MS } = {}) {
    try {
        const effectiveTimeout = isCapacitorNative()
            ? Math.max(timeoutMs, CAPACITOR_PROBE_TIMEOUT_MS)
            : timeoutMs;
        const response = await axios.get(`${API_URL}/api/v1/health`, {
            timeout: effectiveTimeout,
            // Capacitor mode uses Bearer tokens, not cookies — no credentials
            // needed for this public probe (also drops the CORS
            // allow-credentials requirement for the native origin).
            withCredentials: !isCapacitorNative(),
            // H2 (PR #391): NO custom header. The old
            // X-Dentix-Connectivity-Probe header is not in the backend's
            // CORS allow_headers (backend/main.py), so the preflight
            // failed and the app sat in DEGRADED forever. A plain GET
            // needs no preflight and no backend change.
        });
        return response.status === 200;
    } catch {
        return false;
    }
}
