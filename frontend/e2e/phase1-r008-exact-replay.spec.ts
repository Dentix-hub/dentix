/**
 * Phase 1 §M.4 (R-008) Exact Financial Replay Browser E2E Regression.
 *
 * Uses built React UI + real FastAPI/auth/CSRF + disposable PostgreSQL 15 with
 * ZERO fake business responses. The ONLY route interception forwards the real
 * POST via `route.fetch()` so the server genuinely commits, then calls
 * `route.abort('failed')` on attempt 1 to simulate a lost network response.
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
  const password = 'Dentix-R008!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R008 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000098',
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

test('R-008 (browser): discount lost response + missing original while unrelated discount remains returns 409 reconciliation and preserves fenced key', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_disc_409');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Disc Patient', '01088880001', 801, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 1000, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );
  const adj2Id = JSON.parse(
    execSql(
      `INSERT INTO patient_account_adjustments (tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
       VALUES (%s, %s, 'general_discount', 250, NOW(), %s, FALSE, NOW()) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedAdj1Id: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/patient-adjustments/discount', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedAdj1Id = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.locator('input[type="number"]').first().fill('100');
  await dialog.locator('form button[type="submit"]').click();

  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedAdj1Id).not.toBeNull();
  await expect(dialog).toBeVisible();

  // Key must remain unresolved in storage with exact original Idempotency-Key.
  const unresolvedAfterDrop = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfterDrop = Object.values(unresolvedAfterDrop) as Array<Record<string, unknown>>;
  expect(entriesAfterDrop).toHaveLength(1);
  expect(entriesAfterDrop[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfterDrop[0].status).toBe('unresolved');
  expect(entriesAfterDrop[0].outcomeUncertain).toBe(true);

  // Remove original adj1 while valid unrelated adj2 (250) stays in PG15.
  execSql(
    'DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND id = %s',
    [tenantId, committedAdj1Id],
  );

  // Retry exact submit -> must hit real 409 reconciliation error, never return adj2 as 200 success.
  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(409);
  const retryBody = await retryResp.json();
  expect(retryBody.detail?.code).toBe('financial_intent_reconciliation_required');
  expect(retryBody.detail?.reconciliation_required).toBe(true);
  expect(retryBody.data ?? null).toBeNull();
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  // Modal remains open with reconciliation warning + top banner; NO false success toast.
  await expect(dialog).toBeVisible();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 10000 });

  // Original Idempotency-Key MUST remain preserved as fenced (never wiped!).
  const storedAfter409 = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfter409 = Object.values(storedAfter409) as Array<Record<string, unknown>>;
  expect(entriesAfter409).toHaveLength(1);
  expect(entriesAfter409[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfter409[0].status).toBe('fenced');
  expect(entriesAfter409[0].fencedReason).toBe('reconciliation_required');

  // PG15 contains strictly adj2 (250), zero duplicates created.
  const dbRows = JSON.parse(
    execSql(
      'SELECT id, amount FROM patient_account_adjustments WHERE tenant_id = %s ORDER BY id ASC',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[number, string]>;
  expect(dbRows).toHaveLength(1);
  expect(dbRows[0][0]).toBe(adj2Id);
  expect(Number(dbRows[0][1])).toBe(250);
});

test('R-008 (browser positive control): discount lost response + intact original alongside unrelated discount replays exact original 200', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_disc_ok');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Control Patient', '01088880002', 802, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 1000, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO patient_account_adjustments (tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
     VALUES (%s, %s, 'general_discount', 250, NOW(), %s, FALSE, NOW())`,
    [tenantId, pid, adminId],
  );

  const seenKeys: string[] = [];
  let committedAdj1Id: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/patient-adjustments/discount', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedAdj1Id = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.locator('input[type="number"]').first().fill('100');
  await dialog.locator('form button[type="submit"]').click();
  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedAdj1Id).not.toBeNull();

  // Retry exact submit with adj1 intact -> exact adj1 returned (amount=100), zero duplicate!
  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(200);
  const retryBody = await retryResp.json();
  expect(retryBody.data.id).toBe(committedAdj1Id);
  expect(Number(retryBody.data.amount)).toBe(100);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect(dialog).toHaveCount(0, { timeout: 10000 });
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops'))).toBeNull();

  const dbRows = JSON.parse(
    execSql(
      'SELECT amount FROM patient_account_adjustments WHERE tenant_id = %s ORDER BY amount ASC',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[string]>;
  expect(dbRows.map((r) => Number(r[0]))).toEqual([100, 250]);
});

test('R-008 (browser): payment lost response + missing original while unrelated payment remains returns 409 reconciliation and keeps key fenced', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_pay_409');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Pay Patient', '01088880003', 803, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1500, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  const pay2Id = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 300, NOW(), 1, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedPay1Id: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedPay1Id = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('R008 Pay Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('150');
  await page.locator('form button[type="submit"]').click();

  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedPay1Id).not.toBeNull();
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });

  // Remove original pay1 (with dependent allocation/commission rows) while pay2 stays intact.
  execSql(
    `DELETE FROM doctor_commission_postings
     WHERE tenant_id = %s
       AND payment_allocation_id IN (SELECT id FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s)`,
    [tenantId, tenantId, committedPay1Id],
  );
  execSql('DELETE FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s', [tenantId, committedPay1Id]);
  execSql('DELETE FROM payments WHERE tenant_id = %s AND id = %s', [tenantId, committedPay1Id]);

  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(409);
  const retryBody = await retryResp.json();
  expect(retryBody.detail?.code).toBe('financial_intent_reconciliation_required');
  expect(retryBody.data ?? null).toBeNull();
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 10000 });

  const storedAfter409 = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfter409 = Object.values(storedAfter409) as Array<Record<string, unknown>>;
  expect(entriesAfter409).toHaveLength(1);
  expect(entriesAfter409[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfter409[0].status).toBe('fenced');
  expect(entriesAfter409[0].fencedReason).toBe('reconciliation_required');

  const dbRows = JSON.parse(
    execSql('SELECT id, amount FROM payments WHERE tenant_id = %s ORDER BY id ASC', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string]>;
  expect(dbRows).toHaveLength(1);
  expect(dbRows[0][0]).toBe(pay2Id);
  expect(Number(dbRows[0][1])).toBe(300);
});

test('R-008 (browser): payment swapped ID with conflicting snapshot (100 vs 250) returns 409 reconciliation and preserves fenced key', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_pay_swap');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Swap Pay Patient', '01088880004', 804, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1500, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  const pay2Id = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 250, NOW(), 1, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedPay1Id: number | null = null;
  let committedPay1Receipt: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedPay1Id = body.data.id as number;
      committedPay1Receipt = body.data.receipt_number as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('R008 Swap Pay Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('100');
  await page.locator('form button[type="submit"]').click();

  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedPay1Id).not.toBeNull();
  expect(committedPay1Receipt).not.toBeNull();

  // Void original pay1 and corrupt financial_intents.result_ref to point at pay2 (250) while keeping pay1 snapshot.
  execSql('UPDATE payments SET is_voided = TRUE WHERE tenant_id = %s AND id = %s', [tenantId, committedPay1Id]);
  execSql(
    `UPDATE financial_intents
     SET result_ref = %s::json
     WHERE tenant_id = %s AND idempotency_key = %s`,
    [
      JSON.stringify({
        payment_id: pay2Id,
        patient_id: pid,
        amount: '100.00',
        receipt_number: committedPay1Receipt,
      }),
      tenantId,
      seenKeys[0],
    ],
  );

  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(409);
  const retryBody = await retryResp.json();
  expect(retryBody.detail?.code).toBe('financial_intent_reconciliation_required');
  expect(retryBody.detail?.reconciliation_required).toBe(true);
  expect(retryBody.data ?? null).toBeNull();
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 10000 });

  const storedAfter409 = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfter409 = Object.values(storedAfter409) as Array<Record<string, unknown>>;
  expect(entriesAfter409).toHaveLength(1);
  expect(entriesAfter409[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfter409[0].status).toBe('fenced');
  expect(entriesAfter409[0].fencedReason).toBe('reconciliation_required');

  const dbRows = JSON.parse(
    execSql('SELECT id, amount, is_voided FROM payments WHERE tenant_id = %s ORDER BY id ASC', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string, boolean]>;
  expect(dbRows).toHaveLength(2);
});

test('R-008 (browser): discount legacy swapped ID omitting amount (100 vs 250) returns 409 reconciliation and preserves fenced key', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_disc_swap');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Swap Disc Patient', '01088880005', 805, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 1000, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );
  const adj2Id = JSON.parse(
    execSql(
      `INSERT INTO patient_account_adjustments (tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
       VALUES (%s, %s, 'general_discount', 250, NOW(), %s, FALSE, NOW()) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedAdj1Id: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/patient-adjustments/discount', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedAdj1Id = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.locator('input[type="number"]').first().fill('100');
  await dialog.locator('form button[type="submit"]').click();

  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedAdj1Id).not.toBeNull();

  // Void original adj1 and overwrite financial_intents.result_ref with legacy ref (no amount) pointing to adj2 (250).
  execSql('UPDATE patient_account_adjustments SET is_voided = TRUE WHERE tenant_id = %s AND id = %s', [tenantId, committedAdj1Id]);
  execSql(
    `UPDATE financial_intents
     SET result_ref = %s::json
     WHERE tenant_id = %s AND idempotency_key = %s`,
    [JSON.stringify({ adjustment_id: adj2Id, patient_id: pid }), tenantId, seenKeys[0]],
  );

  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(409);
  const retryBody = await retryResp.json();
  expect(retryBody.detail?.code).toBe('financial_intent_reconciliation_required');
  expect(retryBody.detail?.reconciliation_required).toBe(true);
  expect(retryBody.data ?? null).toBeNull();
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect(dialog).toBeVisible();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 10000 });

  const storedAfter409 = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfter409 = Object.values(storedAfter409) as Array<Record<string, unknown>>;
  expect(entriesAfter409).toHaveLength(1);
  expect(entriesAfter409[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfter409[0].status).toBe('fenced');
  expect(entriesAfter409[0].fencedReason).toBe('reconciliation_required');

  const dbRows = JSON.parse(
    execSql('SELECT id, amount, is_voided FROM patient_account_adjustments WHERE tenant_id = %s ORDER BY id ASC', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string, boolean]>;
  expect(dbRows).toHaveLength(2);
});

test('R-008 (browser): discount explicit date swapped ID (same amount 100, different date) returns 409 reconciliation and preserves fenced key', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r008_disc_date');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R008 Date Disc Patient', '01088880006', 806, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 1000, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );

  const seenKeys: string[] = [];
  let committedAdj1Id: number | null = null;
  let committedDate: string | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route('**/api/v1/patient-adjustments/discount', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const postData = route.request().postDataJSON() as Record<string, unknown>;
      committedDate = typeof postData?.date === 'string' ? postData.date : null;
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedAdj1Id = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.locator('input[type="number"]').first().fill('100');

  // Pick an explicit date/time via the real DateTimePicker.
  await dialog.locator('[data-date-time-picker-trigger]').click();
  const picker = page.locator('[data-date-time-picker-dialog]');
  await expect(picker).toBeVisible({ timeout: 10000 });
  await picker.getByRole('button', { name: /تأكيد|Confirm/i }).click();
  await expect(picker).toHaveCount(0, { timeout: 10000 });

  await dialog.locator('form button[type="submit"]').click();
  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedAdj1Id).not.toBeNull();
  expect(committedDate).not.toBeNull();

  // Seed a second same-patient/same-type/same-amount (100) discount on a different date (+1 day),
  // void adj1, and corrupt result_ref.adjustment_id to point to adj2.
  const adj2Id = JSON.parse(
    execSql(
      `INSERT INTO patient_account_adjustments (tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
       VALUES (%s, %s, 'general_discount', 100, %s::timestamp + INTERVAL '1 day', %s, FALSE, NOW()) RETURNING id`,
      [tenantId, pid, committedDate, adminId],
    ),
  )[0][0] as number;
  execSql('UPDATE patient_account_adjustments SET is_voided = TRUE WHERE tenant_id = %s AND id = %s', [tenantId, committedAdj1Id]);
  execSql(
    `UPDATE financial_intents
     SET result_ref = %s::json
     WHERE tenant_id = %s AND idempotency_key = %s`,
    [JSON.stringify({ adjustment_id: adj2Id, patient_id: pid, amount: '100.00' }), tenantId, seenKeys[0]],
  );

  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(409);
  const retryBody = await retryResp.json();
  expect(retryBody.detail?.code).toBe('financial_intent_reconciliation_required');
  expect(retryBody.detail?.reconciliation_required).toBe(true);
  expect(retryBody.data ?? null).toBeNull();
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect(dialog).toBeVisible();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 10000 });

  const storedAfter409 = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const entriesAfter409 = Object.values(storedAfter409) as Array<Record<string, unknown>>;
  expect(entriesAfter409).toHaveLength(1);
  expect(entriesAfter409[0].idempotencyKey).toBe(seenKeys[0]);
  expect(entriesAfter409[0].status).toBe('fenced');
  expect(entriesAfter409[0].fencedReason).toBe('reconciliation_required');

  const dbRows = JSON.parse(
    execSql('SELECT id, amount FROM patient_account_adjustments WHERE tenant_id = %s ORDER BY id ASC', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string]>;
  expect(dbRows).toHaveLength(2);
});

test('R-008 (browser): lab payment omitting date replays exact original 200 after lost response with zero duplicates', async ({ page, request }) => {
  const { tenantId } = await registerAndLogin(page, request, 'r008_lab_om');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'R008 Replay Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedLpId: number | null = null;
  let attempt = 0;
  let routeDone = false;
  await page.route(`**/api/v1/laboratories/${labId}/payments`, async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    const postData = route.request().postDataJSON() as Record<string, unknown>;
    expect(postData.date).toBeUndefined();
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBe(200);
      const body = await realResp.json();
      committedLpId = body.data.id as number;
      await route.abort('failed');
      routeDone = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/labs');
  await expect(page.getByText('R008 Replay Lab').first()).toBeVisible({ timeout: 10000 });
  await page.getByText('R008 Replay Lab').first().click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.getByRole('button', { name: /المعاملات المالية|Payments/i }).first().click();
  await dialog.getByRole('button', { name: /إضافة دفعة|Add Payment/i }).first().click();
  await dialog.locator('#lab-payment-amount').fill('120');
  await dialog.locator('form button[type="submit"]').click();

  await expect.poll(() => routeDone, { timeout: 10000 }).toBe(true);
  expect(committedLpId).not.toBeNull();

  // Retry exact submit (still omitting date) -> must replay 200 with exact original ID, NOT 409 payload conflict!
  const retryRespPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryRespPromise;
  expect(retryResp.status()).toBe(200);
  const retryBody = await retryResp.json();
  expect(retryBody.data.id).toBe(committedLpId);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect.poll(() => page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops'))).toBeNull();

  const dbRows = JSON.parse(
    execSql('SELECT id, amount FROM lab_payments WHERE tenant_id = %s ORDER BY id ASC', [tenantId], { url: APP_DB_URL, tenantId }),
  ) as Array<[number, string]>;
  expect(dbRows).toHaveLength(1);
  expect(dbRows[0][0]).toBe(committedLpId);
  expect(Number(dbRows[0][1])).toBe(120);
});
