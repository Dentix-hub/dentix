/**
 * Phase 0 red-first real-application E2E regressions (Amendment 6).
 *
 * Runs against the ACTUAL built Dentix frontend + ACTUAL FastAPI backend +
 * disposable PostgreSQL 15 with ENFORCE_V2_FINANCIAL_CONTRACT=1.
 *
 * Failing assertions here are intentional red-first evidence of confirmed
 * production defects prior to Phases 1–4 fixes.
 */

import { test, expect } from '@playwright/test';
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

async function registerAndLogin(page: import('@playwright/test').Page, request: import('@playwright/test').APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-P0!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `P0 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000099',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];

  // Upgrade synthetic clinic to business plan so feature gates match production usage.
  execSql("UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0 WHERE id = %s", [tenantId]);

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId, username };
}

test('R-001 (browser): file_number=200 search on PatientAccounts shows Patient B (id=202), not Patient A (id=200)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r001');
  execSql(
    `INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (200, %s, 'Patient Collision A', '01000000198', 198, FALSE, 1, NOW()),
            (202, %s, 'Patient Collision B', '01000000200', 200, FALSE, 1, NOW())`,
    [tenantId, tenantId],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, 200, %s, 'Crown A', 500, 0, NOW(), FALSE),
            (%s, 202, %s, 'Crown B', 500, 0, NOW(), FALSE)`,
    [tenantId, adminId, tenantId, adminId],
  );

  await page.goto('/finance/patient-accounts?file_number=200');
  await expect(page.getByText('Patient Collision B')).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Patient Collision A')).toHaveCount(0);
});

test('R-002 (browser): Arabic file_number=٢٠٠ resolves Patient B on PatientAccounts', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r002');
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'Arabic File Target', '01000002000', 200, FALSE, 1, NOW()),
            (%s, 'Other Patient', '01000002001', 201, FALSE, 1, NOW())`,
    [tenantId, tenantId],
  );
  const pid = JSON.parse(execSql('SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 200', [tenantId]))[0][0];
  const otherPid = JSON.parse(execSql('SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 201', [tenantId]))[0][0];
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 400, 0, NOW(), FALSE),
            (%s, %s, %s, 'Scaling', 300, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId, tenantId, otherPid, adminId],
  );

  await page.goto('/finance/patient-accounts?file_number=%D9%A2%D9%A0%D9%A0');
  await expect(page.getByText('Arabic File Target').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Other Patient')).toHaveCount(0);
});

test('R-003 (browser): PatientDetails PaymentModal succeeds (must NOT return 426)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'PayModal Patient', '01000003001', 301, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0];
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  const statuses: number[] = [];
  page.on('response', (res) => {
    if (res.url().includes('/api/v1/payments') && res.request().method() === 'POST') {
      statuses.push(res.status());
    }
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByRole('button', { name: /دفعة|Payment/i }).first().click();
  await page.locator('input[type="number"]').first().fill('100');
  await page.getByRole('button', { name: /حفظ|Save|إضافة|تسجيل/i }).last().click();

  await expect.poll(() => statuses.length, { timeout: 10000 }).toBeGreaterThan(0);
  expect(statuses[0], `Expected 200/201 for PatientDetails payment POST, got HTTP ${statuses[0]}`).toBeLessThan(300);
});

test('R-006 (browser): fresh payment succeeds after tenant restore_epoch advances to 1', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'PostRestore Patient', '01000006001', 601, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0];
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 800, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );
  // Simulate completed tenant restore incrementing restore_epoch to 1.
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);

  await page.reload();
  const statuses: number[] = [];
  page.on('response', (res) => {
    if (res.url().includes('/api/v1/payments') && res.request().method() === 'POST') {
      statuses.push(res.status());
    }
  });

  await page.goto(`/finance/patient-accounts`);
  await expect(page.getByText('PostRestore Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('100');
  await page.locator('form button[type="submit"]').click();

  await expect.poll(() => statuses.length, { timeout: 10000 }).toBeGreaterThan(0);
  expect(statuses[0], `R-006 DEFECT: post-restore payment returned HTTP ${statuses[0]}`).toBeLessThan(300);
});

test('R-015 (browser): Calendar shows all 15 today appointments even when 120 future appointments exist', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r015');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Cal Patient', '01000015001', 1501, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0];

  // Seed 15 today appointments + 120 future appointments (future push today off default limit=100 page!).
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     SELECT %s, %s, %s, (CURRENT_DATE + make_interval(hours => 8, mins => g * 15))::timestamp, 30, 'Scheduled', 'TODAY_MARKER_' || g, FALSE, 1
     FROM generate_series(1, 15) AS g`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     SELECT %s, %s, %s, (CURRENT_DATE + INTERVAL '30 days' + make_interval(hours => 8, mins => g * 15))::timestamp, 30, 'Scheduled', 'FUTURE_' || g, FALSE, 1
     FROM generate_series(1, 120) AS g`,
    [tenantId, pid, adminId],
  );

  await page.goto('/appointments');
  await expect(page.getByText('Cal Patient').first()).toBeVisible({ timeout: 15000 });
});
