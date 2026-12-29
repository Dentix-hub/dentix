/**
 * Phase 1 R-003 Secondary Lab Callers & R-006 Authoritative Epoch Transitions E2E.
 *
 * Exercises built React UI + live FastAPI + disposable PostgreSQL 15 with ZERO
 * fake success responses. Covers:
 * 1. LabDetailsModal settle-sheet caller (v2 headers + DB + financial_intents)
 * 2. LabOrdersTab (PatientDetails ?tab=labs) caller
 * 3. QuickTreatmentSheet linked lab payment caller
 * 4. Unassigned patient (clinic_file_number IS NULL) via PaymentModal + adjustments
 * 5. Same-epoch post-commit network disconnect & exact Idempotency-Key retry (no dup)
 * 6. Unresolved epoch=0 op preserved across restore + reload -> explicit confirmation -> fresh epoch=1 succeeds
 * 7. In-session 409 restore_epoch_mismatch + failed refresh negative control + successful refresh confirmation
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
  const password = 'Dentix-R003!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R0036 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000093',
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

test('R-003 (browser): LabDetailsModal settle-sheet sends v2 headers and persists lab_payment + intent', async ({ page, request }) => {
  const { tenantId } = await registerAndLogin(page, request, 'r003_settle');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Settle Sheet Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Settle Lab Patient', '01033330001', 401, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_orders (tenant_id, laboratory_id, patient_id, work_type, cost, price_to_patient, supplier_credit_amount, status, revision_count, order_date)
     VALUES (%s, %s, %s, 'Crown', 350, 350, 0, 'completed', 0, NOW())`,
    [tenantId, labId, pid],
  );

  await page.goto('/labs');
  await page.getByText('Settle Sheet Lab').first().click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.getByRole('button', { name: /الطلبات|Orders/i }).first().click();
  await dialog.getByRole('button', { name: /سدّدت المتبقي|سداد|Settle/i }).first().click();

  const settleDialog = page.getByRole('dialog').last();
  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/laboratories/${labId}/payments`) && req.method() === 'POST',
  );
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await settleDialog.locator('form button[type="submit"]').click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBeLessThan(300);
  expect(req.headers()['x-client-contract-version']).toBe('2');
  expect(req.headers()['x-tenant-restore-epoch']).toBe('0');
  const idemKey = req.headers()['idempotency-key'];
  expect(idemKey?.length).toBeGreaterThanOrEqual(8);

  const payments = JSON.parse(
    execSql('SELECT amount FROM lab_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payments).toHaveLength(1);
  expect(Number(payments[0][0])).toBe(350);

  const intents = JSON.parse(
    execSql(
      'SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s',
      [tenantId, idemKey],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intents).toEqual([['completed', 0]]);
});

test('R-003 (browser): LabOrdersTab payment modal sends v2 headers and persists lab_payment + intent', async ({ page, request }) => {
  const { tenantId } = await registerAndLogin(page, request, 'r003_lot');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'OrdersTab Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'OrdersTab Patient', '01033330002', 402, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_orders (tenant_id, laboratory_id, patient_id, work_type, cost, price_to_patient, supplier_credit_amount, status, revision_count, order_date)
     VALUES (%s, %s, %s, 'Bridge', 420, 420, 0, 'completed', 0, NOW())`,
    [tenantId, labId, pid],
  );

  await page.goto(`/patients/${pid}?tab=labs`);
  await expect(page.getByText('OrdersTab Lab').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /دفع للمعمل|سداد|Pay/i }).first().click();
  const modal = page.getByTestId('lab-order-payment-modal');
  await expect(modal).toBeVisible({ timeout: 10000 });
  await modal.locator('#patient-lab-payment-amount').fill('200');

  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/laboratories/${labId}/payments`) && req.method() === 'POST',
  );
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await modal.locator('button[type="submit"]').click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBeLessThan(300);
  expect(req.headers()['x-client-contract-version']).toBe('2');
  expect(req.headers()['x-tenant-restore-epoch']).toBe('0');
  const idemKey = req.headers()['idempotency-key'];
  expect(idemKey?.length).toBeGreaterThanOrEqual(8);

  const payments = JSON.parse(
    execSql('SELECT amount FROM lab_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payments).toHaveLength(1);
  expect(Number(payments[0][0])).toBe(200);
  const intents = JSON.parse(
    execSql(
      'SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s',
      [tenantId, idemKey],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intents).toEqual([['completed', 0]]);
});

test('R-003 (browser): QuickTreatmentSheet linked lab payment sends v2 headers and persists lab_payment + intent', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_qts');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'QuickSheet Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'QuickSheet Patient', '01033330003', 403, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const txId = JSON.parse(
    execSql(
      `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, tooth_number, cost, discount, date, status, is_deleted)
       VALUES (%s, %s, %s, 'تاج زيركون – Zirconia Crown', '11', 2000, 0, NOW(), 'Completed', FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_orders (tenant_id, laboratory_id, patient_id, treatment_id, work_type, cost, price_to_patient, supplier_credit_amount, status, revision_count, order_date)
     VALUES (%s, %s, %s, %s, 'Zirconia Crown', 600, 600, 0, 'in_progress', 0, NOW())`,
    [tenantId, labId, pid, txId],
  );

  await page.goto(`/patients/${pid}?tab=history`);
  await expect(page.getByText(/Zirconia Crown|تاج زيركون/i).first()).toBeVisible({ timeout: 10000 });
  await page.locator('table tbody tr').first().locator('button[title*="تعديل"], button[title*="Edit"]').first().click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });
  const recordBtn = dialog.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first();
  await expect(recordBtn).toBeVisible({ timeout: 10000 });
  await recordBtn.click();
  await dialog.locator('#quick-sheet-payment-amount').fill('250');

  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/laboratories/${labId}/payments`) && req.method() === 'POST',
  );
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await dialog.locator('#quick-sheet-payment-amount').locator('..').locator('..').locator('..').getByRole('button', { name: /تسجيل دفعة|تسجيل الدفعة|Record payment/i }).click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBeLessThan(300);
  expect(req.headers()['x-client-contract-version']).toBe('2');
  expect(req.headers()['x-tenant-restore-epoch']).toBe('0');
  const idemKey = req.headers()['idempotency-key'];
  expect(idemKey?.length).toBeGreaterThanOrEqual(8);

  const payments = JSON.parse(
    execSql('SELECT amount FROM lab_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payments).toHaveLength(1);
  expect(Number(payments[0][0])).toBe(250);
  const intents = JSON.parse(
    execSql(
      'SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s',
      [tenantId, idemKey],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intents).toEqual([['completed', 0]]);
});

test('R-003 (browser): unassigned patient (clinic_file_number NULL) sends "unassigned" across payment and adjustments', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_unass');
  const srcPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Unassigned PaySrc', '01033330011', NULL, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'Unassigned PayDst', '01033330012', NULL, FALSE, 1, NOW())`,
    [tenantId],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 200, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, srcPid, adminId],
  );

  await page.goto(`/patients/${srcPid}?tab=billing`);
  await expect(page.getByText('Crown').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /دفعة|Payment/i }).first().click();
  await page.locator('input[type="number"]').first().fill('500');
  const payCheckbox = page.getByRole('dialog').locator('input[type="checkbox"]');
  if (await payCheckbox.isVisible().catch(() => false)) {
    await payCheckbox.check();
  }
  const payReqPromise = page.waitForRequest((req) => req.url().includes('/api/v1/payments') && req.method() === 'POST');
  const payRespPromise = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.getByRole('button', { name: /حفظ|Save|إضافة|تسجيل/i }).last().click();
  const [payReq, payResp] = await Promise.all([payReqPromise, payRespPromise]);
  expect(payResp.status()).toBeLessThan(300);
  expect(JSON.parse(payReq.postData() || '{}').expected_clinic_file_number).toBe('unassigned');

  // Discount
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  await page.getByRole('dialog').locator('input[type="number"]').first().fill('40');
  const discReqPromise = page.waitForRequest((req) => req.url().includes('/api/v1/patient-adjustments/discount') && req.method() === 'POST');
  const discRespPromise = page.waitForResponse((res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST');
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const [discReq, discResp] = await Promise.all([discReqPromise, discRespPromise]);
  expect(discResp.status()).toBeLessThan(300);
  expect(JSON.parse(discReq.postData() || '{}').expected_clinic_file_number).toBe('unassigned');

  // Refund
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-refund').click();
  await page.getByRole('dialog').locator('input[type="number"]').first().fill('30');
  const refReqPromise = page.waitForRequest((req) => req.url().includes('/api/v1/patient-adjustments/refund') && req.method() === 'POST');
  const refRespPromise = page.waitForResponse((res) => res.url().includes('/api/v1/patient-adjustments/refund') && res.request().method() === 'POST');
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const [refReq, refResp] = await Promise.all([refReqPromise, refRespPromise]);
  expect(refResp.status()).toBeLessThan(300);
  expect(JSON.parse(refReq.postData() || '{}').expected_clinic_file_number).toBe('unassigned');

  // Transfer (both sides unassigned)
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-credit-transfer').click();
  const dialog = page.getByRole('dialog');
  const combo = dialog.getByRole('combobox').first();
  const searchPromise = page.waitForResponse((res) => res.url().includes('/api/v1/patients') && res.url().includes('PayDst'));
  await combo.fill('Unassigned PayDst');
  await searchPromise;
  await dialog.getByRole('option', { name: /Unassigned PayDst/i }).first().click();
  await dialog.locator('input[type="number"]').first().fill('20');
  const xfReqPromise = page.waitForRequest((req) => req.url().includes('/api/v1/patient-adjustments/transfer') && req.method() === 'POST');
  const xfRespPromise = page.waitForResponse((res) => res.url().includes('/api/v1/patient-adjustments/transfer') && res.request().method() === 'POST');
  await dialog.locator('form button[type="submit"]').click();
  const [xfReq, xfResp] = await Promise.all([xfReqPromise, xfRespPromise]);
  expect(xfResp.status()).toBeLessThan(300);
  const xfBody = JSON.parse(xfReq.postData() || '{}');
  expect(xfBody.source_expected_clinic_file_number).toBe('unassigned');
  expect(xfBody.destination_expected_clinic_file_number).toBe('unassigned');

  const files = JSON.parse(
    execSql('SELECT clinic_file_number FROM patients WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(files).toEqual([[null], [null]]);
  const adjCnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(adjCnt).toBe(4);
});

test('R-006 (browser): same-epoch post-commit network retry reuses exact Idempotency-Key without duplication', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_retry');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Retry Secret Name', '01098765432', 611, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  const seenKeys: string[] = [];
  let attempt = 0;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      // Let server commit, then drop connection before browser sees response.
      const realResp = await route.fetch();
      expect(realResp.status()).toBeLessThan(300);
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Retry Secret Name').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('175');
  await page.locator('form button[type="submit"]').click();
  await expect.poll(() => attempt, { timeout: 10000 }).toBe(1);
  // Real error banner visible AND entered amount preserved (not wiped by re-render!).
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });
  await expect(page.locator('#finance-payment-amount')).toHaveValue('175');

  // Unresolved entry persisted with ZERO PHI.
  const rawStore = await page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops') || '');
  expect(rawStore).toContain(seenKeys[0]);
  expect(rawStore).not.toContain('Retry Secret Name');
  expect(rawStore).not.toContain('01098765432');
  expect(rawStore).not.toContain('175');

  // Retry through the same modal -> exact same Idempotency-Key & zero duplicate rows.
  const retryResp = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await retryResp).status()).toBeLessThan(300);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payRows).toHaveLength(1);
  expect(Number(payRows[0][0])).toBe(175);

  const intentRows = JSON.parse(
    execSql('SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s', [tenantId, seenKeys[0]], { url: APP_DB_URL, tenantId }),
  );
  expect(intentRows).toEqual([['completed', 0]]);
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops'))).toBeNull();
});

test('R-006 (browser): unresolved epoch=0 op stays fenced across restore and reload; fresh epoch=1 op requires confirmation and succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_reload');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Reload Fence Patient', '01066660001', 621, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  // Simulate an unresolved pre-restore epoch=0 operation for this user/tenant/patient.
  const oldKey = `e2e-old-epoch0-${Date.now()}`;
  await page.evaluate(
    ({ tid, uid, targetPid, key }) => {
      const entryKey = `t:${tid}:u:${uid}::e0::payment.create:${targetPid}`;
      window.localStorage.setItem('dentix:v2:unresolved-ops', JSON.stringify({
        [entryKey]: {
          entryKey,
          operationId: `payment.create:${targetPid}`,
          idempotencyKey: key,
          operation: 'payment.create',
          targetId: String(targetPid),
          restoreEpoch: 0,
          tenantId: String(tid),
          userId: String(uid),
          status: 'unresolved',
          reconciliationRequired: false,
          createdAt: new Date().toISOString(),
        },
      }));
    },
    { tid: tenantId, uid: adminId, targetPid: pid, key: oldKey },
  );

  // Advance clinic restore epoch to 1 and reload the app.
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);
  await page.goto('/finance/patient-accounts');
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  const storedAfterReload = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const oldEntries = Object.values(storedAfterReload) as Array<Record<string, unknown>>;
  expect(oldEntries).toHaveLength(1);
  expect(oldEntries[0].idempotencyKey).toBe(oldKey);
  expect(oldEntries[0].restoreEpoch).toBe(0);
  expect(oldEntries[0].status).toBe('fenced');
  expect(oldEntries[0].fencedByEpoch).toBe(1);

  // Opening RecordPaymentModal for same patient requires explicit confirmation checkbox.
  await expect(page.getByText('Reload Fence Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('250');
  const submitBtn = page.locator('form button[type="submit"]');
  await expect(submitBtn).toBeDisabled();

  await page.getByTestId('fenced-op-confirm-checkbox').check();
  await expect(submitBtn).toBeEnabled();
  const reqPromise = page.waitForRequest((req) => req.url().includes('/api/v1/payments') && req.method() === 'POST');
  const respPromise = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await submitBtn.click();
  const [req, resp] = await Promise.all([reqPromise, respPromise]);
  expect(resp.status()).toBeLessThan(300);
  expect(req.headers()['x-tenant-restore-epoch']).toBe('1');
  const newKey = req.headers()['idempotency-key'];
  expect(newKey).not.toBe(oldKey);

  // Old fenced entry STILL preserved in banner until explicitly acknowledged!
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible();
  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payRows).toHaveLength(1);
  expect(Number(payRows[0][0])).toBe(250);
  const intents = JSON.parse(
    execSql('SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s', [tenantId, newKey], { url: APP_DB_URL, tenantId }),
  );
  expect(intents).toEqual([['completed', 1]]);

  await page.getByTestId(`acknowledge-fenced-op-payment.create:${pid}`).click();
  await expect(page.getByTestId('fenced-operations-banner')).toHaveCount(0);
});

test('R-006 (browser): in-session 409 restore_epoch_mismatch fails closed when refresh fails, never auto-retries, and succeeds after refresh + confirmation', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_409');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'InSession Mismatch Patient', '01066660002', 622, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('InSession Mismatch Patient').first()).toBeVisible({ timeout: 10000 });

  // Advance restore_epoch to 1 while browser still holds epoch=0 in memory.
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);

  // Abort session refresh on first 409 to prove we fail closed without guessing epoch+1.
  let abortRefresh = true;
  await page.route('**/api/auth/session*', async (route) => {
    if (abortRefresh) {
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  const postReqs: Array<{ key: string; epoch: string }> = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      postReqs.push({
        key: req.headers()['idempotency-key'] || '',
        epoch: req.headers()['x-tenant-restore-epoch'] || '',
      });
    }
  });

  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('300');
  const resp409 = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await resp409).status()).toBe(409);

  // Zero auto-retries, entry fenced, zero DB payments.
  expect(postReqs).toHaveLength(1);
  expect(postReqs[0].epoch).toBe('0');
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  const payCountAfter409 = JSON.parse(
    execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(payCountAfter409).toBe(0);

  // Allow refresh now, reload authoritative epoch=1, confirm new op, and succeed.
  abortRefresh = false;
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('InSession Mismatch Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('300');
  await page.getByTestId('fenced-op-confirm-checkbox').check();
  const resp200 = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await resp200).status()).toBeLessThan(300);

  expect(postReqs).toHaveLength(2);
  expect(postReqs[1].epoch).toBe('1');
  expect(postReqs[1].key).not.toBe(postReqs[0].key);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payRows).toHaveLength(1);
  expect(Number(payRows[0][0])).toBe(300);
});

test('R-006 (browser): confirmed post-restore payment lost-response retry reuses exact key across modal, reload, and fence acknowledge with single DB payment/intent/allocation', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_retry_dup');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'PostRestore Retry Patient', '01066660003', 623, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );

  // Seed an unresolved pre-restore epoch=0 operation for this user/tenant/patient.
  const oldKey = `e2e-old-epoch0-retry-${Date.now()}`;
  await page.evaluate(
    ({ tid, uid, targetPid, key }) => {
      const entryKey = `t:${tid}:u:${uid}::e0::payment.create:${targetPid}`;
      window.localStorage.setItem('dentix:v2:unresolved-ops', JSON.stringify({
        [entryKey]: {
          entryKey,
          operationId: `payment.create:${targetPid}`,
          idempotencyKey: key,
          operation: 'payment.create',
          targetId: String(targetPid),
          restoreEpoch: 0,
          tenantId: String(tid),
          userId: String(uid),
          status: 'unresolved',
          reconciliationRequired: false,
          createdAt: new Date().toISOString(),
        },
      }));
    },
    { tid: tenantId, uid: adminId, targetPid: pid, key: oldKey },
  );

  // Advance restore epoch to 1 and reload -> old op must be fenced.
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);
  await page.goto('/finance/patient-accounts');
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  const initialStored = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const initialEntries = Object.values(initialStored) as Array<Record<string, unknown>>;
  expect(initialEntries).toHaveLength(1);
  expect(initialEntries[0].idempotencyKey).toBe(oldKey);
  expect(initialEntries[0].restoreEpoch).toBe(0);
  expect(initialEntries[0].status).toBe('fenced');
  expect(initialEntries[0].fencedByEpoch).toBe(1);

  // Confirm new 250 payment; lose first two responses AFTER real server commit.
  await expect(page.getByText('PostRestore Retry Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toBeVisible({ timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('250');
  await page.getByTestId('fenced-op-confirm-checkbox').check();

  const seenKeys: string[] = [];
  let attempt = 0;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt <= 2) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBeLessThan(300);
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  // Attempt 1: server commits, response lost.
  await page.locator('form button[type="submit"]').click();
  await expect.poll(() => attempt, { timeout: 10000 }).toBe(1);
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });
  await expect(page.locator('#finance-payment-amount')).toHaveValue('250');

  // Attempt 2: same-modal retry MUST reuse exact same key (response lost again).
  await page.locator('form button[type="submit"]').click();
  await expect.poll(() => attempt, { timeout: 10000 }).toBe(2);
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });

  // Reload: old epoch=0 fence AND pending epoch=1 entry with seenKeys[0] must both survive.
  await page.reload();
  await expect(page.getByTestId('fenced-operations-banner')).toBeVisible({ timeout: 15000 });
  const afterReloadStored = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const afterReloadEntries = Object.values(afterReloadStored) as Array<Record<string, unknown>>;
  const fencedAfterReload = afterReloadEntries.filter((e) => e.status === 'fenced');
  const unresolvedAfterReload = afterReloadEntries.filter((e) => e.status === 'unresolved');
  expect(fencedAfterReload).toHaveLength(1);
  expect(fencedAfterReload[0].idempotencyKey).toBe(oldKey);
  expect(unresolvedAfterReload).toHaveLength(1);
  expect(unresolvedAfterReload[0].idempotencyKey).toBe(seenKeys[0]);
  expect(unresolvedAfterReload[0].restoreEpoch).toBe(1);

  // Acknowledge old fence; pending epoch=1 entry must remain untouched.
  await page.getByTestId(`acknowledge-fenced-op-payment.create:${pid}`).click();
  await expect(page.getByTestId('fenced-operations-banner')).toHaveCount(0);
  const afterAckStored = await page.evaluate(() => JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}'));
  const afterAckEntries = Object.values(afterAckStored) as Array<Record<string, unknown>>;
  expect(afterAckEntries).toHaveLength(1);
  expect(afterAckEntries[0].status).toBe('unresolved');
  expect(afterAckEntries[0].idempotencyKey).toBe(seenKeys[0]);

  // Attempt 3: re-open modal after reload + fence acknowledge -> MUST replay same key & succeed.
  await expect(page.getByText('PostRestore Retry Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toHaveCount(0);
  await page.locator('#finance-payment-amount').fill('250');
  const resp3 = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await resp3).status()).toBeLessThan(300);

  expect(seenKeys).toHaveLength(3);
  expect(seenKeys[0]).not.toBe(oldKey);
  expect(seenKeys[1]).toBe(seenKeys[0]);
  expect(seenKeys[2]).toBe(seenKeys[0]);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  const intentRows = JSON.parse(
    execSql(
      'SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  const allocRows = JSON.parse(
    execSql(
      'SELECT amount, is_reversed FROM payment_allocations WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRows).toEqual([['250.00']]);
  expect(intentRows).toEqual([[seenKeys[0], 'completed', 1]]);
  expect(allocRows).toEqual([['250.00', false]]);

  // Subsequent intentional NEW 100 payment must mint a distinct 4th key and commit cleanly.
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('100');
  const resp4 = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await resp4).status()).toBeLessThan(300);

  expect(seenKeys).toHaveLength(4);
  expect(seenKeys[3]).not.toBe(seenKeys[0]);
  expect(seenKeys[3]).not.toBe(oldKey);

  const payRowsFinal = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  const intentRowsFinal = JSON.parse(
    execSql(
      'SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRowsFinal).toEqual([['250.00'], ['100.00']]);
  expect(intentRowsFinal).toEqual([
    [seenKeys[0], 'completed', 1],
    [seenKeys[3], 'completed', 1],
  ]);
});

test('R-006 (browser): lost POST response followed by offline-blocked retry and reload retains exact key and commits single payment/intent/allocation', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_offline_retry');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Offline Retry Patient', '01066660004', 624, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );

  const seenKeys: string[] = [];
  let attempt = 0;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBeLessThan(300);
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Offline Retry Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('175');
  // T-030 before the first attempt the offline guard must prevent dispatch
  // AND must not queue/replay automatically on reconnect.
  await page.context().setOffline(true);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
  await page.evaluate(() => {
    window.addEventListener('dentix:offline-write-blocked', () => {
      document.body.dataset.blockedBeforeSubmit = 'yes';
    }, { once: true });
  });
  await page.locator('form button[type="submit"]').click();
  await expect(page.locator('body')).toHaveAttribute('data-blocked-before-submit', 'yes');
  expect(seenKeys).toEqual([]);
  await expect(page.locator('#finance-payment-amount')).toHaveValue('175');
  expect(
    await page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops')),
  ).toBeNull();
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  await page.context().setOffline(false);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(true);
  await page.waitForTimeout(2000);
  expect(attempt, 'zero auto-POSTs on reconnect before explicit submit').toBe(0);
  expect(seenKeys).toEqual([]);
  await expect(page.locator('#finance-payment-amount')).toHaveValue('175');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  await page.locator('form button[type="submit"]').click();
  await expect.poll(() => attempt, { timeout: 10000 }).toBe(1);
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });
  await expect(page.locator('#finance-payment-amount')).toHaveValue('175');

  const rawAfterLost = await page.evaluate(() => window.localStorage.getItem('dentix:v2:unresolved-ops') || '');
  expect(rawAfterLost).toContain(seenKeys[0]);
  expect(rawAfterLost).not.toContain('Offline Retry Patient');
  expect(rawAfterLost).not.toContain('01066660004');
  expect(rawAfterLost).not.toContain('175');

  const pendingBeforeOffline = await page.evaluate(() => localStorage.getItem('dentix:v2:unresolved-ops'));
  // Retry while genuinely offline: the shared write guard MUST reject with
  // dentix:offline-write-blocked / isOfflineWriteBlock BEFORE dispatch AND keep seenKeys[0] intact!
  await page.context().setOffline(true);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
  await page.evaluate(() => {
    (window as unknown as Record<string, number>).__offlineBlocks = 0;
    window.addEventListener('dentix:offline-write-blocked', () => {
      (window as unknown as Record<string, number>).__offlineBlocks += 1;
    });
  });
  await page.locator('form button[type="submit"]').click();
  await expect.poll(
    () => page.evaluate(() => (window as unknown as Record<string, number>).__offlineBlocks),
    { timeout: 10000 },
  ).toBe(1);
  expect(attempt).toBe(1);
  const retainedOffline = await page.evaluate(
    (k) => (window.localStorage.getItem('dentix:v2:unresolved-ops') || '').includes(k),
    seenKeys[0],
  );
  expect(retainedOffline).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem('dentix:v2:unresolved-ops'))).toEqual(pendingBeforeOffline);

  // Restore online WITHOUT resubmitting: zero auto-POST on reconnect, seenKeys[0] still retained.
  await page.context().setOffline(false);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(true);
  await page.waitForTimeout(2000);
  expect(attempt, 'zero auto-POSTs on reconnect after offline-blocked retry').toBe(1);
  expect(seenKeys).toHaveLength(1);
  const retainedAfterReconnect = await page.evaluate(
    (k) => (window.localStorage.getItem('dentix:v2:unresolved-ops') || '').includes(k),
    seenKeys[0],
  );
  expect(retainedAfterReconnect).toBe(true);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(1);

  await page.reload();
  await expect(page.getByText('Offline Retry Patient').first()).toBeVisible({ timeout: 10000 });
  const retainedReload = await page.evaluate(
    (k) => (window.localStorage.getItem('dentix:v2:unresolved-ops') || '').includes(k),
    seenKeys[0],
  );
  expect(retainedReload).toBe(true);
  expect(attempt).toBe(1);

  // Online retry reuses exact seenKeys[0] and commits zero duplicates.
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('175');
  const retryResp = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await retryResp).status()).toBeLessThan(300);

  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  const intentRows = JSON.parse(
    execSql(
      'SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  const allocRows = JSON.parse(
    execSql(
      'SELECT amount, is_reversed FROM payment_allocations WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRows).toEqual([['175.00']]);
  expect(intentRows).toEqual([[seenKeys[0], 'completed', 0]]);
  expect(allocRows).toEqual([['175.00', false]]);

  // Later intentional NEW 50 payment mints a distinct key.
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('50');
  const resp3 = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await resp3).status()).toBeLessThan(300);

  expect(seenKeys).toHaveLength(3);
  expect(seenKeys[2]).not.toBe(seenKeys[0]);
  const payRowsFinal = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(payRowsFinal).toEqual([['175.00'], ['50.00']]);
});

test('R-006 (browser): delayed pre-restore /auth/session and /users/me responses cannot rewind epoch=1 or falsely fence pending epoch=1 payment', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006_stale_refresh');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Stale Refresh Patient', '01066660005', 625, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );

  // Capture a genuine pre-restore /api/v1/users/me JSON body at restore_epoch=0.
  const preRestoreMePromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/users/me') && res.request().method() === 'GET' && res.status() === 200,
  );
  await page.goto('/finance/patient-accounts');
  const preRestoreMeBody = await (await preRestoreMePromise).text();
  const parsedPreMe = JSON.parse(preRestoreMeBody);
  expect((parsedPreMe.data ?? parsedPreMe).tenant.restore_epoch).toBe(0);

  // On reload, hold a genuine epoch=0 /api/auth/session response until AFTER PG15 advances to epoch=1.
  let delaySessionOnce = true;
  await page.route('**/api/auth/session*', async (route) => {
    if (!delaySessionOnce || route.request().method() !== 'GET') {
      await route.continue();
      return;
    }
    delaySessionOnce = false;
    const realResp = await route.fetch();
    const realBody = await realResp.text();
    expect(realResp.status()).toBe(200);
    execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);
    await route.fulfill({ response: realResp, body: realBody });
  });

  await page.reload();
  await expect(page.getByText('Stale Refresh Patient').first()).toBeVisible({ timeout: 10000 });

  // Submit 190 payment under epoch=1 and lose first response after real server commit.
  const seenKeys: string[] = [];
  const seenEpochs: string[] = [];
  let attempt = 0;
  await page.route('**/api/v1/payments', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    seenEpochs.push(route.request().headers()['x-tenant-restore-epoch'] || '');
    if (attempt === 1) {
      const realResp = await route.fetch();
      expect(realResp.status()).toBeLessThan(300);
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('190');
  await page.locator('form button[type="submit"]').click();
  await expect.poll(() => attempt, { timeout: 10000 }).toBe(1);
  expect(seenEpochs[0]).toBe('1');
  await expect(page.getByRole('dialog').getByRole('alert').first()).toBeVisible({ timeout: 10000 });

  // Close modal and trigger a real fetchTenant() via Settings -> Subscription save, fulfilling
  // the delayed /api/v1/users/me with the genuine pre-restore epoch=0 response captured earlier.
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });

  let replayStaleMe = true;
  let staleMeServed = false;
  await page.route('**/api/v1/users/me*', async (route) => {
    if (replayStaleMe && route.request().method() === 'GET') {
      replayStaleMe = false;
      staleMeServed = true;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: preRestoreMeBody,
      });
      return;
    }
    await route.continue();
  });

  await page.locator('a[href="/settings"]').first().click();
  await page.getByRole('tab', { name: /الاشتراك|Subscription/i }).first().click();
  const subSaveBtn = page.locator('form button[type="submit"]').first();
  await expect(subSaveBtn).toBeVisible({ timeout: 10000 });
  await subSaveBtn.click();
  await expect.poll(() => staleMeServed, { timeout: 10000 }).toBe(true);

  // Stale epoch=0 /users/me MUST NOT falsely fence the genuine epoch=1 pending entry!
  await expect(page.getByTestId('fenced-operations-banner')).toHaveCount(0);
  const storedAfterStale = await page.evaluate(
    () => Object.values(JSON.parse(window.localStorage.getItem('dentix:v2:unresolved-ops') || '{}')) as Array<Record<string, unknown>>,
  );
  expect(storedAfterStale).toHaveLength(1);
  expect(storedAfterStale[0].idempotencyKey).toBe(seenKeys[0]);
  expect(storedAfterStale[0].status).toBe('unresolved');
  expect(storedAfterStale[0].restoreEpoch).toBe(1);

  // Navigate via SPA back to patient accounts and complete exact replay at epoch=1.
  await page.locator('a[href="/finance"]').first().click();
  await page.getByText(/حسابات المرضى|Patient Accounts/i).first().click();
  await expect(page.getByText('Stale Refresh Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByTestId('fenced-operation-notice')).toHaveCount(0);
  await page.locator('#finance-payment-amount').fill('190');
  const replayResp = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  expect((await replayResp).status()).toBeLessThan(300);

  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);
  expect(seenEpochs).toEqual(['1', '1']);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  const intentRows = JSON.parse(
    execSql(
      'SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  const allocRows = JSON.parse(
    execSql(
      'SELECT amount, is_reversed FROM payment_allocations WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRows).toEqual([['190.00']]);
  expect(intentRows).toEqual([[seenKeys[0], 'completed', 1]]);
  expect(allocRows).toEqual([['190.00', false]]);
});

test('T-030 (browser): genuine Chromium offline submit on PatientAccountsPage, PaymentsPage, and PatientDetails fails closed with zero auto-POST on reconnect', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 't030_all_creators');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Offline Matrix Patient', '01066660006', 626, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 900, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );

  const postRequests: string[] = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/payments') && req.method() === 'POST') {
      postRequests.push(req.headers()['idempotency-key'] || '');
    }
  });

  // (a) PatientAccountsPage
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Offline Matrix Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('110');
  await page.context().setOffline(true);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
  await page.evaluate(() => {
    (window as unknown as Record<string, number>).__t030Blocks = 0;
    window.addEventListener('dentix:offline-write-blocked', () => {
      (window as unknown as Record<string, number>).__t030Blocks += 1;
    });
  });
  await page.locator('form button[type="submit"]').click();
  await page.waitForTimeout(500);
  expect(postRequests, 'PatientAccountsPage offline POSTs').toHaveLength(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  await page.context().setOffline(false);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(true);
  await page.waitForTimeout(2000);
  expect(postRequests, 'PatientAccountsPage reconnect auto-POSTs').toHaveLength(0);
  expect(
    await page.evaluate(() => (window as unknown as Record<string, number>).__t030Blocks),
    'PatientAccountsPage must fire dentix:offline-write-blocked',
  ).toBe(1);
  await expect(page.locator('#finance-payment-amount')).toHaveValue('110');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // (b) PaymentsPage
  await page.goto(`/finance/payments?patient_id=${pid}`);
  await page.getByRole('button', { name: /تسجيل دفعة|Record/i }).first().click();
  const paymentsDialog = page.getByRole('dialog');
  await expect(paymentsDialog).toBeVisible({ timeout: 10000 });
  await expect(paymentsDialog.getByRole('combobox')).toHaveValue('Offline Matrix Patient', { timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('120');
  await page.context().setOffline(true);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
  await page.evaluate(() => {
    (window as unknown as Record<string, number>).__t030Blocks = 0;
    window.addEventListener('dentix:offline-write-blocked', () => {
      (window as unknown as Record<string, number>).__t030Blocks += 1;
    });
  });
  await paymentsDialog.locator('form button[type="submit"]').click();
  await page.waitForTimeout(500);
  expect(postRequests, 'PaymentsPage offline POSTs').toHaveLength(0);
  await page.context().setOffline(false);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(true);
  await page.waitForTimeout(2000);
  expect(postRequests, 'PaymentsPage reconnect auto-POSTs').toHaveLength(0);
  expect(
    await page.evaluate(() => (window as unknown as Record<string, number>).__t030Blocks),
    'PaymentsPage must fire dentix:offline-write-blocked',
  ).toBe(1);
  await expect(page.locator('#finance-payment-amount')).toHaveValue('120');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // (c) PatientDetails PaymentModal
  await page.goto(`/patients/${pid}?tab=billing`);
  await expect(page.getByText('Crown').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /دفعة|Payment/i }).first().click();
  const detailDialog = page.getByRole('dialog');
  await expect(detailDialog).toBeVisible({ timeout: 10000 });
  const detailAmount = detailDialog.locator('input[type="number"]').first();
  await detailAmount.fill('130');
  await page.context().setOffline(true);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false);
  await page.evaluate(() => {
    (window as unknown as Record<string, number>).__t030Blocks = 0;
    window.addEventListener('dentix:offline-write-blocked', () => {
      (window as unknown as Record<string, number>).__t030Blocks += 1;
    });
  });
  const detailSubmit = detailDialog.getByRole('button', { name: /حفظ|Save|إضافة|تسجيل/i }).last();
  await detailSubmit.click();
  await page.waitForTimeout(500);
  expect(postRequests, 'PatientDetails offline POSTs').toHaveLength(0);
  await page.context().setOffline(false);
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(true);
  await page.waitForTimeout(2000);
  expect(postRequests, 'PatientDetails reconnect auto-POSTs').toHaveLength(0);
  expect(
    await page.evaluate(() => (window as unknown as Record<string, number>).__t030Blocks),
    'PatientDetails must fire dentix:offline-write-blocked',
  ).toBe(1);
  await expect(detailAmount).toHaveValue('130');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // (d) Explicit online submit on PatientDetails commits exactly one receipt + intent.
  const okRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await detailSubmit.click();
  expect((await okRespPromise).status()).toBeLessThan(300);
  expect(postRequests).toHaveLength(1);
  expect(postRequests[0].length).toBeGreaterThanOrEqual(8);

  const payRows = JSON.parse(
    execSql('SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  const intentRows = JSON.parse(
    execSql(
      'SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRows).toEqual([['130.00']]);
  expect(intentRows).toEqual([[postRequests[0], 'completed', 0]]);
});
