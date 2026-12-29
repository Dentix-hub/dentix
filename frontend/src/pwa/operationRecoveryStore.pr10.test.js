import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
    beginUnresolvedOperation,
    getUnresolvedOperation,
    listFencedOperations,
    listUnresolvedOperations,
    markOperationResolved,
    reconcileRestoreEpoch,
} from '@/pwa/operationRecoveryStore';
import { executeFinancialOperation } from '@/api/billing';

describe('PR-10 operationRecoveryStore (T-030)', () => {
    beforeEach(() => {
        window.localStorage.clear();
        vi.clearAllMocks();
    });

    it('persists only minimal non-PII operation refs and strips sensitive fields', () => {
        const ref = beginUnresolvedOperation({
            operationId: 'pay-patient-1',
            operation: 'payment.create',
            targetId: 1,
            restoreEpoch: 2,
            // Attempted PII leaks must never be stored.
            patient_name: 'Secret Patient',
            phone: '01012345678',
            amount: 500,
            notes: 'Private clinical note',
        });

        expect(ref.idempotencyKey).toBeTruthy();
        const raw = window.localStorage.getItem('dentix:v2:unresolved-ops');
        expect(raw).not.toContain('Secret Patient');
        expect(raw).not.toContain('01012345678');
        expect(raw).not.toContain('Private clinical note');
        expect(raw).not.toContain('500');

        const reloaded = getUnresolvedOperation('pay-patient-1');
        expect(reloaded.idempotencyKey).toBe(ref.idempotencyKey);
        expect(reloaded.restoreEpoch).toBe(2);
    });

    it('preserves Idempotency-Key across network disconnect and clears it after successful replay', async () => {
        const seenKeys = [];
        const networkError = new Error('Network Error');

        // First call fails due to disconnect after server commit.
        await expect(
            executeFinancialOperation({
                operation: 'payment.create',
                operationId: 'op-disconnect-1',
                targetId: 42,
                restoreEpoch: 1,
                requestFn: async (headers) => {
                    seenKeys.push(headers['Idempotency-Key']);
                    expect(headers['X-Client-Contract-Version']).toBe('2');
                    expect(headers['X-Tenant-Restore-Epoch']).toBe('1');
                    throw networkError;
                },
            }),
        ).rejects.toThrow('Network Error');

        // Still persisted for post-reload recovery.
        const pending = getUnresolvedOperation('op-disconnect-1');
        expect(pending).not.toBeNull();
        expect(pending.idempotencyKey).toBe(seenKeys[0]);

        // Reconnect replays the exact same Idempotency-Key.
        const result = await executeFinancialOperation({
            operation: 'payment.create',
            operationId: 'op-disconnect-1',
            targetId: 42,
            restoreEpoch: 1,
            requestFn: async (headers) => {
                seenKeys.push(headers['Idempotency-Key']);
                return { data: { id: 901, receipt_number: 55 } };
            },
        });

        expect(result.data.receipt_number).toBe(55);
        expect(seenKeys[0]).toBe(seenKeys[1]);
        expect(getUnresolvedOperation('op-disconnect-1')).toBeNull();
    });

    it('clears unresolved ref on terminal 4xx validation error and fences (never deletes) stale restore epochs', async () => {
        const err422 = new Error('Bad payload');
        err422.response = { status: 422 };
        await expect(
            executeFinancialOperation({
                operation: 'payment.create',
                operationId: 'op-422',
                targetId: 7,
                restoreEpoch: 0,
                requestFn: async () => {
                    throw err422;
                },
            }),
        ).rejects.toThrow('Bad payload');
        expect(getUnresolvedOperation('op-422')).toBeNull();

        const staleRef = beginUnresolvedOperation({
            operationId: 'stale-epoch-op',
            operation: 'payment.create',
            targetId: 9,
            restoreEpoch: 1,
        });
        expect(listUnresolvedOperations()).toHaveLength(1);
        expect(reconcileRestoreEpoch(2)).toBe(1);
        expect(listUnresolvedOperations()).toHaveLength(0);
        // Preserved as fenced for manual review (never silently deleted).
        const fenced = listFencedOperations();
        expect(fenced).toHaveLength(1);
        expect(fenced[0].idempotencyKey).toBe(staleRef.idempotencyKey);
        expect(fenced[0].restoreEpoch).toBe(1);
        expect(fenced[0].fencedByEpoch).toBe(2);

        beginUnresolvedOperation({
            operationId: 'manual-resolve',
            operation: 'payment.create',
            targetId: 9,
            restoreEpoch: 2,
        });
        markOperationResolved('manual-resolve');
        expect(listUnresolvedOperations()).toHaveLength(0);
    });
});
