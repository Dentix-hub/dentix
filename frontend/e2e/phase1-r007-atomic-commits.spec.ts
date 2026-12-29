/**
 * Phase 1 §M.4 (R-007) Atomic Financial Intent Commits Browser E2E Regression.
 *
 * Uses built React UI + real FastAPI/auth/CSRF + disposable PostgreSQL 15 with
 * ZERO fake business responses and ZERO production fault hooks.
 * Route interception ONLY forwards real requests via `route.fetch()` and aborts
 * attempt 1 after server commit to simulate a lost network response.
 *
 * Note: `installment.allocate` has no frontend UI caller, so it is exercised
 * via authenticated browser `fetch()` carrying real session cookies/CSRF/v2 headers.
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

function getClinicDateStr(tz = 'UTC'): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: tz }).format(new Date());
}

function seedStaff(tenantId: number, tag: string, passwordHashFromUserId: number, role = 'receptionist') {
  const uname = `rec_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee)
       SELECT %s, %s, %s, hashed_password, %s, %s, 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 1000, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, `Staff ${tag}`, role, passwordHashFromUserId],
    ),
  )[0][0] as number;
  return { id, username: uname };
}

async function registerAndLogin(
  page: Page,
  request: APIRequestContext,
  tag: string,
  { installments = false }: { installments?: boolean } = {},
) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R007!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R007 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000097',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );
  if (installments) {
    execSql(
      `INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
       VALUES ('installments', 'Installments', TRUE, 100)
       ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100`,
    );
    execSql(
      `DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = 'installments'`,
      [tenantId],
    );
    execSql(
      `INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, 'installments', TRUE)`,
      [tenantId],
    );
  }

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

test('R-007 (browser): adjustments invalid refund leaves 0 intents, discount lost-response replays once, transfer persists atomically', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r007_adj');
  const p1 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R007 Adj P1', '01077770001', 701, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'R007 Adj P2', '01077770002', 702, FALSE, 1, NOW())`,
    [tenantId],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, p1, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 500, NOW(), 1, FALSE)`,
    [tenantId, p1, adminId],
  );

  // 1. Over-refund (900 > 500 paid) via authenticated browser fetch (UI input has HTML5 max=500)
  // must reject with HTTP 400 and leave ZERO orphan intents/rows/audit.
  const auditBefore = JSON.parse(
    execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0] as number;
  await page.goto(`/patients/${p1}?tab=billing`);
  await expect(page.getByTestId('btn-account-adjustments-menu')).toBeVisible({ timeout: 10000 });
  const badRefStatus = await page.evaluate(
    async ({ apiUrl, pid }) => {
      const csrf = document.cookie.match(/(?:^|; )csrf_token=([^;]+)/)?.[1] || '';
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': `r007-overref-browser-${Date.now()}`,
        'X-Tenant-Restore-Epoch': '0',
      };
      if (csrf) headers['X-CSRF-Token'] = decodeURIComponent(csrf);
      const res = await fetch(`${apiUrl}/patient-adjustments/refund`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ patient_id: pid, expected_clinic_file_number: 701, amount: 900 }),
        credentials: 'include',
      });
      return res.status;
    },
    { apiUrl: API_URL, pid: p1 },
  );
  expect(badRefStatus).toBe(400);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(auditBefore);
  let dialog;

  // 2. Discount with lost network response + exact retry -> 1 adj + 1 audit + 1 completed intent.
  const seenKeys: string[] = [];
  let committedDiscId: number | null = null;
  let attempt = 0;
  let aborted = false;
  await page.route('**/api/v1/patient-adjustments/discount', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const real = await route.fetch();
      expect(real.status()).toBe(200);
      committedDiscId = (await real.json()).data.id as number;
      await route.abort('failed');
      aborted = true;
      return;
    }
    await route.continue();
  });

  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  dialog = page.getByRole('dialog').last();
  await dialog.locator('input[type="number"]').first().fill('100');
  await dialog.locator('form button[type="submit"]').click();
  await expect.poll(() => aborted, { timeout: 10000 }).toBe(true);
  expect(committedDiscId).not.toBeNull();

  const retryDiscPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryDisc = await retryDiscPromise;
  expect(retryDisc.status()).toBe(200);
  expect((await retryDisc.json()).data.id).toBe(committedDiscId);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);
  await expect(dialog).toHaveCount(0, { timeout: 10000 });

  // 3. Valid transfer persists 2 paired rows + audit + completed intent.
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-credit-transfer').click();
  dialog = page.getByRole('dialog').last();
  const combo = dialog.getByRole('combobox').first();
  const searchPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patients') && res.url().includes('R007') && res.request().method() === 'GET',
  );
  await combo.fill('R007 Adj P2');
  await searchPromise;
  await dialog.getByRole('option', { name: /R007 Adj P2/i }).first().click();
  await expect(dialog.getByRole('listbox')).toBeHidden({ timeout: 5000 });
  await dialog.locator('input[type="number"]').first().fill('50');
  const xferPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/transfer') && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  expect((await xferPromise).status()).toBe(200);

  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(3);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(auditBefore + 2);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status = 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(2);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
});

test('R-007 (browser): salary create overpayment leaves 0 intents, create lost-response replays once, reverse commits atomically', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r007_sal');
  const staff = seedStaff(tenantId, 'R007Sal', adminId, 'receptionist');
  const auditBefore = JSON.parse(
    execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedSalId: number | null = null;
  let postAttempt = 0;
  let aborted = false;
  await page.route('**/api/v1/accounting/salaries?*', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    postAttempt += 1;
    if (postAttempt === 1) {
      // First attempt is intentional overpayment (2500 > 1000) -> let real 400 pass through.
      await route.continue();
      return;
    }
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (postAttempt === 2) {
      const real = await route.fetch();
      expect(real.status()).toBe(200);
      committedSalId = (await real.json()).data.payment_id as number;
      await route.abort('failed');
      aborted = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/finance/team/payroll');
  await expect(page.getByText(staff.username).first()).toBeVisible({ timeout: 15000 });
  const staffRow = page.locator('tr', { hasText: staff.username }).first();
  await staffRow.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first().click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });

  // 1. Overpayment -> real 400, 0 orphan intents, 0 salary rows.
  const amtInput = dialog.locator('input[type="number"]').first();
  await amtInput.fill('2500');
  const overPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/salaries') && res.request().method() === 'POST',
  );
  await dialog.locator('button[type="submit"][form="salary-payment-form"]').click();
  expect((await overPromise).status()).toBe(400);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);

  // 2. Valid create (500) with lost response + retry -> exact replay.
  await amtInput.fill('500');
  await dialog.locator('button[type="submit"][form="salary-payment-form"]').click();
  await expect.poll(() => aborted, { timeout: 10000 }).toBe(true);
  expect(committedSalId).not.toBeNull();

  const retrySalPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/salaries') && res.request().method() === 'POST',
  );
  await dialog.locator('button[type="submit"][form="salary-payment-form"]').click();
  const retrySal = await retrySalPromise;
  expect(retrySal.status()).toBe(200);
  expect((await retrySal.json()).data.payment_id).toBe(committedSalId);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  await expect.poll(() =>
    JSON.parse(execSql('SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(1);

  // 3. Reverse the created salary payment.
  const revBtn = page.getByTestId(`reverse-salary-payment-${committedSalId}`).locator('visible=true').first();
  await expect(revBtn).toBeVisible({ timeout: 15000 });
  await revBtn.click();
  const revDialog = page.getByRole('dialog');
  await expect(revDialog).toBeVisible({ timeout: 10000 });
  const revPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/accounting/salaries/${committedSalId}/reverse`) && res.request().method() === 'POST',
  );
  await revDialog.getByRole('button', { name: /تأكيد عكس الصرف|Confirm/i }).last().click();
  expect((await revPromise).status()).toBe(200);

  expect(
    JSON.parse(execSql('SELECT is_reversed FROM salary_payments WHERE id = %s', [committedSalId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(true);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(auditBefore + 2);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status = 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(2);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
});

test('R-007 (browser): lab payment lost response replays once with 1 lab_payments row and 1 completed intent', async ({ page, request }) => {
  const { tenantId } = await registerAndLogin(page, request, 'r007_lab');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'R007 Atomic Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  const seenKeys: string[] = [];
  let committedLpId: number | null = null;
  let attempt = 0;
  let aborted = false;
  await page.route(`**/api/v1/laboratories/${labId}/payments`, async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempt += 1;
    seenKeys.push(route.request().headers()['idempotency-key'] || '');
    if (attempt === 1) {
      const real = await route.fetch();
      expect(real.status()).toBe(200);
      committedLpId = (await real.json()).data.id as number;
      await route.abort('failed');
      aborted = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/labs');
  await page.getByText('R007 Atomic Lab').first().click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.getByRole('button', { name: /المعاملات المالية|Payments/i }).first().click();
  await dialog.getByRole('button', { name: /إضافة دفعة|Add Payment/i }).first().click();
  await dialog.locator('#lab-payment-amount').fill('175');
  await dialog.locator('form button[type="submit"]').click();
  await expect.poll(() => aborted, { timeout: 10000 }).toBe(true);
  expect(committedLpId).not.toBeNull();

  const retryPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const retryResp = await retryPromise;
  expect(retryResp.status()).toBe(200);
  expect((await retryResp.json()).data.id).toBe(committedLpId);
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[1]).toBe(seenKeys[0]);

  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(1);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status = 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(1);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
});

test('R-007 (browser): installment plan create, collect, and allocate persist atomically with exact replay', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r007_inst', { installments: true });
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
       VALUES (%s, 'R007 Inst Patient', '01077770011', 711, %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, adminId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Implant', 2000, 0, NOW(), 'Completed', FALSE)`,
    [tenantId, pid, adminId],
  );
  const existingPayId = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 500, NOW(), 1, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;
  const auditBefore = JSON.parse(
    execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0] as number;

  await page.goto(`/patients/${pid}?tab=billing`);
  await expect(page.getByTestId('patient-installments-section')).toBeVisible({ timeout: 15000 });

  // 1. Create installment plan (1000 / 2 items) via real UI.
  await page.getByTestId('btn-split-installments').click();
  const planDialog = page.getByRole('dialog').last();
  await expect(planDialog).toBeVisible({ timeout: 10000 });
  const planInputs = planDialog.locator('input');
  await planInputs.nth(0).fill('R007 Plan');
  await planInputs.nth(1).fill('1000');
  await planInputs.nth(2).fill('0');
  await planInputs.nth(3).fill('2');
  const firstDue = new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10);
  await planInputs.nth(4).fill(firstDue);
  const planRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/installments/plans') && res.request().method() === 'POST' && !res.url().includes('/collect'),
  );
  await planDialog.locator('form button[type="submit"]').click();
  const planResp = await planRespPromise;
  expect(planResp.status()).toBe(200);
  const planBody = (await planResp.json()).data as { id: number; items: Array<{ id: number }> };
  expect(planBody.items).toHaveLength(2);
  const item1Id = planBody.items[0].id;
  const item2Id = planBody.items[1].id;

  // 2. Collect item 1 (500) via real UI.
  await page.getByTestId(`btn-collect-item-${item1Id}`).click();
  const collectDialog = page.getByRole('dialog').last();
  await expect(collectDialog).toBeVisible({ timeout: 10000 });
  await collectDialog.locator('input[type="number"]').first().fill('500');
  const collectRespPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/installments/plans/${planBody.id}/collect`) && res.request().method() === 'POST',
  );
  await collectDialog.locator('form button[type="submit"]').click();
  const collectResp = await collectRespPromise;
  expect(collectResp.status()).toBe(200);

  // 3. Allocate existing payment (500) to item 2 via authenticated browser fetch (no UI caller exists).
  const allocResult = await page.evaluate(
    async ({ apiUrl, planId, payId, itemId }) => {
      const csrf = document.cookie.match(/(?:^|; )csrf_token=([^;]+)/)?.[1] || '';
      const key = `r007-alloc-browser-${Date.now()}`;
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': key,
        'X-Tenant-Restore-Epoch': '0',
      };
      if (csrf) headers['X-CSRF-Token'] = decodeURIComponent(csrf);
      const body = JSON.stringify({
        payment_id: payId,
        allocations: [{ installment_item_id: itemId, amount: '500.00' }],
      });
      const r1 = await fetch(`${apiUrl}/installments/plans/${planId}/allocate`, { method: 'POST', headers, body, credentials: 'include' });
      const d1 = await r1.json();
      const r2 = await fetch(`${apiUrl}/installments/plans/${planId}/allocate`, { method: 'POST', headers, body, credentials: 'include' });
      const d2 = await r2.json();
      return { s1: r1.status, s2: r2.status, st1: d1?.data?.status, st2: d2?.data?.status };
    },
    { apiUrl: API_URL, planId: planBody.id, payId: existingPayId, itemId: item2Id },
  );
  expect(allocResult.s1).toBe(200);
  expect(allocResult.s2).toBe(200);
  expect(allocResult.st1).toBe('completed');
  expect(allocResult.st2).toBe('completed');

  expect(
    JSON.parse(execSql('SELECT status FROM installment_plans WHERE id = %s', [planBody.id], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe('completed');
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM installment_payment_allocations WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(2);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(2);
  expect(
    JSON.parse(execSql('SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(auditBefore + 2);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status = 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(3);
  expect(
    JSON.parse(execSql("SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'", [tenantId], { url: APP_DB_URL, tenantId }))[0][0],
  ).toBe(0);
  // Suppress unused warning helper check
  expect(getClinicDateStr('UTC')).toMatch(/^\d{4}-\d{2}-\d{2}$/);
});
