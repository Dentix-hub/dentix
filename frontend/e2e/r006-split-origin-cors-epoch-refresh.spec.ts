/**
 * R-006 Split-Origin CORS Restore Epoch Discovery E2E.
 *
 * Verifies the real production in-session 409 restore_epoch_mismatch refresh
 * across true split origins (built frontend on port A, live FastAPI on port B,
 * disposable PostgreSQL 15):
 * - ZERO page.route() interception, ZERO synthetic HTML, ZERO mocked success.
 * - Confirms forced GET /api/auth/session?_ts=... carries Cache-Control: no-cache,
 *   passes real browser CORS preflight without error, and returns authoritative
 *   restore_epoch=1 with exact CORS headers — all WITHOUT page.reload().
 * - Confirms the original failed operation stays fenced with unchanged
 *   idempotencyKey and restoreEpoch=0, fencedByEpoch=1, and NO auto-replay.
 * - Confirms a subsequent explicitly confirmed operation (still without reload)
 *   dispatches with X-Tenant-Restore-Epoch: 1 and a new Idempotency-Key while
 *   leaving the original fenced entry intact.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';

function execSql(
  sql: string,
  params: unknown[] = [],
  { url = OWNER_DB_URL, tenantId }: { url?: string; tenantId?: number } = {},
): string {
  const script = `
import json, sys, psycopg2
url, sql, raw_params, tid = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        if tid:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (tid,))
        cur.execute(sql, raw_params)
        if cur.description:
            print(json.dumps(cur.fetchall(), default=str))
        else:
            print("[]")
    conn.commit()
`;
  return execFileSync(
    PY_BIN,
    ['-c', script, url, sql, JSON.stringify(params), tenantId ? String(tenantId) : ''],
    { encoding: 'utf-8' },
  ).trim();
}

async function registerAndLogin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R006!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R006 CORS Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000096',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0 WHERE id = %s",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

type StoredOp = {
  entryKey: string;
  idempotencyKey: string;
  operation: string;
  targetId: string;
  restoreEpoch: number;
  status: string;
  fencedReason?: string;
  fencedByEpoch?: number;
};

async function readStoredOps(page: Page): Promise<StoredOp[]> {
  return page.evaluate(() => {
    const raw = window.localStorage.getItem('dentix:v2:unresolved-ops');
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : Object.values(parsed || {});
  });
}

test('R-006 (split-origin CORS): in-session 409 forced refresh sends Cache-Control, receives epoch=1 without reload, keeps original op fenced with no auto-replay', async ({
  page,
  request,
}) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_cors');
  const frontendOrigin = new URL(page.url()).origin;
  const backendOrigin = new URL(API_URL).origin;
  expect(frontendOrigin).not.toBe(backendOrigin);

  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'CORS Epoch Patient', '01066660631', 631, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, 'Done', NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('CORS Epoch Patient').first()).toBeVisible({ timeout: 10000 });

  // Advance restore_epoch to 1 in PG15 while tab remains open (NO reload).
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);

  // Passive CDP observer to capture Chromium's real OPTIONS preflight without intercepting anything.
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Network.enable');
  const preflightReqs: Array<{ requestId: string; url: string; reqHeaders: string }> = [];
  const preflightResps: Array<{ url: string; status: number; acao: string; acah: string }> = [];
  const preflightReqIds = new Set<string>();
  cdp.on('Network.requestWillBeSent', (evt) => {
    if (evt.request.method === 'OPTIONS' && evt.request.url.includes('/api/auth/session')) {
      preflightReqIds.add(evt.requestId);
      const hdrs = Object.fromEntries(
        Object.entries(evt.request.headers || {}).map(([k, v]) => [k.toLowerCase(), String(v)]),
      );
      preflightReqs.push({
        requestId: evt.requestId,
        url: evt.request.url,
        reqHeaders: hdrs['access-control-request-headers'] || '',
      });
    }
  });
  cdp.on('Network.responseReceived', (evt) => {
    if (preflightReqIds.has(evt.requestId)) {
      const hdrs = Object.fromEntries(
        Object.entries(evt.response.headers || {}).map(([k, v]) => [k.toLowerCase(), String(v)]),
      );
      preflightResps.push({
        url: evt.response.url,
        status: evt.response.status,
        acao: hdrs['access-control-allow-origin'] || '',
        acah: hdrs['access-control-allow-headers'] || '',
      });
    }
  });

  // Passive Playwright observers (ZERO page.route interception!).
  const postReqs: Array<{ key: string; epoch: string; status?: number }> = [];
  const refreshEvents: Array<{
    url: string;
    cacheControl: string;
    status: number;
    acao: string;
    acac: string;
    epoch: number | null;
  }> = [];

  page.on('request', (req) => {
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      postReqs.push({
        key: req.headers()['idempotency-key'] || '',
        epoch: req.headers()['x-tenant-restore-epoch'] || '',
      });
    }
  });
  page.on('response', async (res) => {
    const req = res.request();
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      const key = req.headers()['idempotency-key'] || '';
      const entry = postReqs.find((p) => p.key === key && p.status === undefined);
      if (entry) entry.status = res.status();
      return;
    }
    if (req.method() === 'GET' && res.url().includes('/api/auth/session') && res.url().includes('_ts=')) {
      let epoch: number | null = null;
      try {
        const body = await res.json();
        const rawEpoch = body?.data?.restore_epoch ?? body?.restore_epoch;
        epoch = typeof rawEpoch === 'number' ? rawEpoch : null;
      } catch {
        epoch = null;
      }
      refreshEvents.push({
        url: res.url(),
        cacheControl: req.headers()['cache-control'] || '',
        status: res.status(),
        acao: res.headers()['access-control-allow-origin'] || '',
        acac: res.headers()['access-control-allow-credentials'] || '',
        epoch,
      });
    }
  });

  // Open Record Payment modal and submit stale epoch=0 write.
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('300');
  const resp409Promise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const resp409 = await resp409Promise;
  expect(resp409.status()).toBe(409);
  const body409 = await resp409.json();
  expect(body409?.detail?.code).toBe('restore_epoch_mismatch');

  // Wait for real split-origin forced refresh GET /api/auth/session?_ts=... to complete with 200.
  await expect.poll(() => refreshEvents.length, { timeout: 10000 }).toBeGreaterThanOrEqual(1);
  const refresh = refreshEvents[0];
  expect(refresh.cacheControl.toLowerCase()).toContain('no-cache');
  expect(refresh.status).toBe(200);
  expect(refresh.acao).toBe(frontendOrigin);
  expect(refresh.acac).toBe('true');
  expect(refresh.epoch).toBe(1);

  // If browser emitted a CORS preflight OPTIONS for /api/auth/session, verify it succeeded cleanly.
  if (preflightResps.length > 0) {
    expect(preflightReqs.some((p) => p.reqHeaders.toLowerCase().includes('cache-control'))).toBe(true);
    for (const pf of preflightResps) {
      expect(pf.status).toBe(200);
      expect(pf.acao).toBe(frontendOrigin);
      expect(pf.acah.toLowerCase()).toContain('cache-control');
      expect(pf.acah).not.toContain('*');
    }
  }

  // Banner & modal notice update to epoch 0 → 1 live WITHOUT page.reload().
  const banner = page.getByTestId('fenced-operations-banner');
  await expect(banner).toBeVisible({ timeout: 10000 });
  await expect(banner).toContainText('epoch 0 → 1');
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });

  // Original operation stays fenced with unchanged key & epoch=0, ZERO auto-replay, ZERO DB writes.
  expect(postReqs).toHaveLength(1);
  const origKey = postReqs[0].key;
  expect(origKey.length).toBeGreaterThan(5);
  expect(postReqs[0].epoch).toBe('0');

  const storedAfter409 = await readStoredOps(page);
  expect(storedAfter409).toHaveLength(1);
  expect(storedAfter409[0].status).toBe('fenced');
  expect(storedAfter409[0].fencedReason).toBe('restore_epoch_mismatch');
  expect(storedAfter409[0].idempotencyKey).toBe(origKey);
  expect(storedAfter409[0].restoreEpoch).toBe(0);
  expect(storedAfter409[0].fencedByEpoch).toBe(1);

  const payCountAfter409 = JSON.parse(
    execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(payCountAfter409).toBe(0);

  // Still WITHOUT reloading: explicit confirmation submits a NEW operation at epoch=1.
  await page.getByTestId('fenced-op-confirm-checkbox').check();
  const resp200Promise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const resp200 = await resp200Promise;
  expect(resp200.status()).toBeLessThan(300);

  expect(postReqs).toHaveLength(2);
  expect(postReqs[1].epoch).toBe('1');
  expect(postReqs[1].key).not.toBe(origKey);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payRows).toHaveLength(1);
  expect(Number(payRows[0][0])).toBe(300);

  // Original fenced entry remains preserved unchanged until explicitly acknowledged.
  const storedAfterConfirm = await readStoredOps(page);
  const fencedEntries = storedAfterConfirm.filter((e) => e.status === 'fenced');
  expect(fencedEntries).toHaveLength(1);
  expect(fencedEntries[0].idempotencyKey).toBe(origKey);
  expect(fencedEntries[0].restoreEpoch).toBe(0);
  expect(fencedEntries[0].fencedByEpoch).toBe(1);
});
