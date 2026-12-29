/**
 * R012 Real-App E2E Regression Suite — Finance Overview Credit Balance.
 *
 * Verifies `/finance/overview` reads authoritative `data.income.patient_credit_liabilities`
 * / `data.income.total_credit_balance` from `/api/v1/accounting/comprehensive-stats`,
 * displays `400` scoped specifically to the "Total patient credit balance" heading
 * (distinct from Net Operational Result `250`), preserves valid zero case, survives
 * reload and Arabic switch, and does not widen permissions for receptionist.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';

function execSql(sql: string, params: unknown[] = []): string {
  const script = `
import json, sys, psycopg2
url, sql, raw_params = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute(sql, raw_params)
        if cur.description:
            print(json.dumps(cur.fetchall(), default=str))
        else:
            print("[]")
    conn.commit()
`;
  return execFileSync(PY_BIN, ['-c', script, OWNER_DB_URL, sql, JSON.stringify(params)], {
    encoding: 'utf-8',
  }).trim();
}

async function seedClinicWithAdmin(request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R012!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R012 FO Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000121',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const rows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = rows[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );
  return { tenantId, adminId, username, password };
}

function seedReceptionist(tenantId: number, sourceUserId: number, tag: string) {
  const username = `e2e_rec_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  execSql(
    `INSERT INTO users (
        tenant_id, username, email, hashed_password, full_name, role,
        failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
        can_view_other_doctors_history, is_active, is_deleted,
        commission_percent, fixed_salary, per_appointment_fee
     )
     SELECT %s, %s, %s, hashed_password, %s, 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0
     FROM users WHERE id = %s`,
    [tenantId, username, `${username}@example.invalid`, `R012 Rec ${tag}`, sourceUserId],
  );
  return { username };
}

function seedCanonicalCreditClinic(tenantId: number) {
  const p1 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'FO Pos1', '01000013001', 1, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const p2 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'FO Pos2', '01000013002', 2, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const p3 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'FO Pos3', '01000013003', 3, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, 'T1', 1000.00, 0.00, NOW(), FALSE)`,
    [tenantId, p1],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, 'T3', 600.00, 0.00, NOW(), FALSE)`,
    [tenantId, p3],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, 400.00, NOW(), 1, FALSE)`,
    [tenantId, p2],
  );
  // Operating expense = 150 so net_operational_result (400 - 150 = 250) differs from credit balance (400).
  execSql(
    `INSERT INTO expenses (tenant_id, item_name, cost, category, date)
     VALUES (%s, 'Supplies', 150.00, 'Materials', CURRENT_DATE)`,
    [tenantId],
  );
}

function seedZeroCreditClinic(tenantId: number) {
  const p1 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'FO Zero1', '01000014001', 1, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, 'T1', 1000.00, 0.00, NOW(), FALSE)`,
    [tenantId, p1],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, 200.00, NOW(), 1, FALSE)`,
    [tenantId, p1],
  );
}

async function login(page: Page, username: string, password: string, lang: 'en' | 'ar' = 'en') {
  await page.addInitScript((targetLang) => localStorage.setItem('i18nextLng', targetLang), lang);
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

test('R012 (real-app): finance overview renders 400 credit balance distinct from net result across reload and Arabic switch', async ({ page, request }) => {
  const clinic = await seedClinicWithAdmin(request, 'fo_credit');
  seedCanonicalCreditClinic(clinic.tenantId);

  const dashPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET',
  );
  await login(page, clinic.username, clinic.password, 'en');
  const dashRes = await dashPromise;
  expect(dashRes.status()).toBe(200);
  await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,600');
  await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('400');
  await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText('1,200');

  const compPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.request().method() === 'GET',
  );
  await page.goto('/finance/overview');
  const compRes = await compPromise;
  expect(compRes.status()).toBe(200);
  const compData = (await compRes.json()).data;
  expect(Number(compData.income.patient_credit_liabilities)).toBe(400);
  expect(Number(compData.income.total_credit_balance)).toBe(400);
  expect(Number(compData.net_operational_result)).toBe(250);

  const creditHeading = page.getByRole('heading', { name: 'Total patient credit balance' });
  await expect(creditHeading).toBeVisible();
  const creditCard = page.locator('a[href="/finance/patient-accounts"]').filter({ has: creditHeading });
  await expect(creditCard).toContainText('400');
  await expect(creditCard.locator('[aria-label="400 EGP"]')).toBeVisible();

  const netResultCard = page.locator('a[href="/finance/reports"]').filter({
    has: page.getByRole('heading', { name: 'Net Operational Result' }),
  });
  await expect(netResultCard.locator('[aria-label="250 EGP"]')).toBeVisible();

  const netInvoicedCard = page.locator('a[href="/finance/reports"]').filter({
    has: page.getByRole('heading', { name: 'Net Invoiced Revenue' }),
  });
  await expect(netInvoicedCard.locator('[aria-label="1600 EGP"]')).toBeVisible();

  const collectedCard = page.locator('a[href="/finance/payments"]').filter({
    has: page.getByRole('heading', { name: 'Cash Collected' }),
  });
  await expect(collectedCard.locator('[aria-label="400 EGP"]')).toBeVisible();

  const deductionsCard = page.locator('a[href="/finance/expenses"]').filter({
    has: page.getByRole('heading', { name: 'Total Deductions' }),
  });
  await expect(deductionsCard.locator('[aria-label="150 EGP"]')).toBeVisible();

  // Reload /finance/overview and verify persistence.
  const reloadCompPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.request().method() === 'GET',
  );
  await page.reload();
  const reloadCompRes = await reloadCompPromise;
  expect(reloadCompRes.status()).toBe(200);
  await expect(creditHeading).toBeVisible();
  await expect(creditCard.locator('[aria-label="400 EGP"]')).toBeVisible();
  await expect(netResultCard.locator('[aria-label="250 EGP"]')).toBeVisible();

  // Switch to Arabic and verify bilingual credit heading & value.
  await page.getByRole('button', { name: 'Language' }).click();
  const arCreditHeading = page.getByRole('heading', { name: 'إجمالي الأرصدة الدائنة للمرضى' });
  await expect(arCreditHeading).toBeVisible();
  const arCreditCard = page.locator('a[href="/finance/patient-accounts"]').filter({ has: arCreditHeading });
  await expect(arCreditCard.locator('[aria-label="400 EGP"]')).toBeVisible();
  await expect(arCreditCard).toContainText('٤٠٠');
});

test('R012 (real-app): finance overview hides credit card on valid zero and does not widen receptionist access', async ({ browser, request }) => {
  const clinic = await seedClinicWithAdmin(request, 'fo_zero');
  const receptionist = seedReceptionist(clinic.tenantId, clinic.adminId, 'fo_z');
  seedZeroCreditClinic(clinic.tenantId);

  const adminCtx = await browser.newContext();
  try {
    const adminPage = await adminCtx.newPage();
    await login(adminPage, clinic.username, clinic.password, 'en');

    const compPromise = adminPage.waitForResponse(
      (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.request().method() === 'GET',
    );
    await adminPage.goto('/finance/overview');
    const compRes = await compPromise;
    expect(compRes.status()).toBe(200);
    const compData = (await compRes.json()).data;
    expect(Number(compData.income.patient_credit_liabilities)).toBe(0);
    expect(Number(compData.income.total_credit_balance)).toBe(0);

    await expect(adminPage.getByRole('heading', { name: 'Net Invoiced Revenue' })).toBeVisible();
    await expect(adminPage.locator('a[href="/finance/reports"]').filter({
      has: adminPage.getByRole('heading', { name: 'Net Invoiced Revenue' }),
    }).locator('[aria-label="1000 EGP"]')).toBeVisible();
    await expect(adminPage.locator('a[href="/finance/payments"]').filter({
      has: adminPage.getByRole('heading', { name: 'Cash Collected' }),
    }).locator('[aria-label="200 EGP"]')).toBeVisible();
    await expect(adminPage.getByRole('heading', { name: 'Total patient credit balance' })).toHaveCount(0);

    const reloadCompPromise = adminPage.waitForResponse(
      (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.request().method() === 'GET',
    );
    await adminPage.reload();
    expect((await reloadCompPromise).status()).toBe(200);
    await expect(adminPage.getByRole('heading', { name: 'Net Invoiced Revenue' })).toBeVisible();
    await expect(adminPage.getByRole('heading', { name: 'Total patient credit balance' })).toHaveCount(0);
  } finally {
    await adminCtx.close();
  }

  const recCtx = await browser.newContext();
  try {
    const recPage = await recCtx.newPage();
    await login(recPage, receptionist.username, clinic.password, 'en');
    await recPage.goto('/finance/overview');
    await expect(recPage.getByRole('heading', { name: 'Access Restricted' })).toBeVisible();
    await expect(recPage.getByRole('heading', { name: 'Total patient credit balance' })).toHaveCount(0);
    await expect(recPage.getByRole('heading', { name: 'Net Operational Result' })).toHaveCount(0);

    const directStatus = await recPage.evaluate(async (apiUrl) => {
      const res = await fetch(`${apiUrl}/accounting/comprehensive-stats`, { credentials: 'include' });
      return res.status;
    }, API_URL);
    expect(directStatus).toBe(403);
  } finally {
    await recCtx.close();
  }
});
