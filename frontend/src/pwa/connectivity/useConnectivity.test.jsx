import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CONNECTION_STATES, useConnectivityStore } from './connectivityStore';
import { onConnectionRecovered } from './useConnectivity';

const probeMocks = vi.hoisted(() => ({
    probeBackend: vi.fn(),
}));

vi.mock('./probeBackend', () => ({
    probeBackend: probeMocks.probeBackend,
}));

vi.mock('@/lib/queryClient', () => ({
    queryClient: {
        invalidateQueries: vi.fn().mockResolvedValue(undefined),
    },
}));

import { queryClient } from '@/lib/queryClient';
import { evaluateConnectivity, useConnectivity } from './useConnectivity';
import { Capacitor } from '@capacitor/core';

function HookProbe() {
    useConnectivity();
    return null;
}

async function setOnline() {
    await act(async () => {
        useConnectivityStore.setState({ state: CONNECTION_STATES.ONLINE });
    });
}

describe('connectivity controller', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        useConnectivityStore.getState().resetForTests();
        probeMocks.probeBackend.mockResolvedValue(true);
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('goes OFFLINE immediately on the browser offline event', async () => {
        render(<HookProbe />);
        await setOnline();

        await act(async () => {
            window.dispatchEvent(new Event('offline'));
        });
        expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.OFFLINE);
    });

    it('recovers to ONLINE only after a successful backend probe', async () => {
        render(<HookProbe />);
        await act(async () => {
            useConnectivityStore.setState({ state: CONNECTION_STATES.OFFLINE });
        });

        probeMocks.probeBackend.mockResolvedValue(true);
        await act(async () => {
            await evaluateConnectivity();
        });
        expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.ONLINE);
        expect(queryClient.invalidateQueries).toHaveBeenCalledWith({ type: 'active' });
    });

    it('lands in DEGRADED when the network is up but the backend is unreachable', async () => {
        render(<HookProbe />);
        await act(async () => {
            useConnectivityStore.setState({ state: CONNECTION_STATES.OFFLINE });
        });

        probeMocks.probeBackend.mockResolvedValue(false);
        await act(async () => {
            await evaluateConnectivity();
        });
        expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.DEGRADED);
        expect(queryClient.invalidateQueries).not.toHaveBeenCalled();
    });

    it('does not invalidate queries on silent healthy-state probes', async () => {
        render(<HookProbe />);
        await setOnline();

        await act(async () => {
            await evaluateConnectivity();
        });
        expect(queryClient.invalidateQueries).not.toHaveBeenCalled();
        expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.ONLINE);
    });

    it('notifies recovery listeners exactly once per verified recovery', async () => {
        const listener = vi.fn();
        const unsubscribe = onConnectionRecovered(listener);
        render(<HookProbe />);
        await act(async () => {
            useConnectivityStore.setState({ state: CONNECTION_STATES.DEGRADED });
        });

        await act(async () => {
            await evaluateConnectivity();
        });
        expect(listener).toHaveBeenCalledTimes(1);

        unsubscribe();
    });

    it('re-probes on its own while DEGRADED instead of staying stuck', async () => {
        // A single failed probe must not leave the app on DEGRADED until
        // the user taps retry: the controller retries by itself so a
        // waking backend is noticed and the lists refetch automatically.
        render(<HookProbe />);
        // H1 (PR #391): the 20s retry loop is Capacitor-only, so this
        // test simulates the native shell. The spy is installed AFTER
        // render on purpose: at mount the boot probe must not fire (its
        // async call would make the counts below nondeterministic).
        // afterEach's restoreAllMocks() removes the spy.
        vi.spyOn(Capacitor, 'isNativePlatform').mockReturnValue(true);
        probeMocks.probeBackend.mockResolvedValue(false);
        await act(async () => {
            useConnectivityStore.setState({ state: CONNECTION_STATES.DEGRADED });
        });

        try {
            vi.useFakeTimers();
            const callsBefore = probeMocks.probeBackend.mock.calls.length;
            await act(async () => {
                await evaluateConnectivity();
            });
            expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.DEGRADED);
            expect(probeMocks.probeBackend.mock.calls.length).toBe(callsBefore + 1);

            // The scheduled retry fires without any user action…
            await act(async () => {
                await vi.advanceTimersByTimeAsync(20000);
            });
            expect(probeMocks.probeBackend.mock.calls.length).toBe(callsBefore + 2);
            expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.DEGRADED);

            // …and a later success recovers to ONLINE and revalidates.
            probeMocks.probeBackend.mockResolvedValue(true);
            await act(async () => {
                await vi.advanceTimersByTimeAsync(20000);
            });
            expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.ONLINE);
        } finally {
            vi.useRealTimers();
        }
    });

    it('does NOT re-probe on its own on the plain web (H1: retry loop is Capacitor-only)', async () => {
        // The mirror of the test above: in web mode (no native spy) a
        // failed probe still lands in DEGRADED, but no 20s retry is
        // scheduled — the web app re-probes on the online event,
        // visibility change, or manual retry instead.
        render(<HookProbe />);
        probeMocks.probeBackend.mockResolvedValue(false);
        await act(async () => {
            useConnectivityStore.setState({ state: CONNECTION_STATES.DEGRADED });
        });

        try {
            vi.useFakeTimers();
            const callsBefore = probeMocks.probeBackend.mock.calls.length;
            await act(async () => {
                await evaluateConnectivity();
            });
            expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.DEGRADED);
            expect(probeMocks.probeBackend.mock.calls.length).toBe(callsBefore + 1);

            await act(async () => {
                await vi.advanceTimersByTimeAsync(60000);
            });
            expect(probeMocks.probeBackend.mock.calls.length).toBe(callsBefore + 1);
            expect(useConnectivityStore.getState().state).toBe(CONNECTION_STATES.DEGRADED);
        } finally {
            vi.useRealTimers();
        }
    });
});
