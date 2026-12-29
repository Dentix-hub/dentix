/**
 * PR439 Real-App E2E Regression Suite: GET /api/v1/expenses/stats.
 *
 * No dedicated UI caller exists for /api/v1/expenses/stats, so this spec:
 *  - Registers Clinic A and Clinic B against the live FastAPI + PG15 stack.
 *  - Seeds nonzero treatments, payments, manual expenses (today & yesterday),
 *    and lab payments on both tenants.
 *  - Logs in as Clinic A admin through the real /login UI, visits
 *    /finance/cash-movements/expenses, and performs authenticated browser
 *    fetch('/api/v1/expenses/stats') and fetch('/api/v1/stats/finance')
 *    both BEFORE and AFTER page.reload().
 *  - Verifies exact hand-worked totals, deep parity with /stats/finance,
 *    and zero cross-tenant leakage from Clinic B.
 *  - In a fresh browser context, logs in as an expense-only actor
 *    (finance=read, reports=none) and verifies /expenses returns 200 while
 *    /expenses/stats fails closed with 403 both BEFORE and AFTER reload.
 *  - Verifies unauthenticated GET /api/v1/expenses/stats returns 401.
 *
 * Runs against REAL built Dentix frontend + live FastAPI + disposable PG15.
 * Zero UI edits, zero mocks.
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
  return execFileSync(
    PY_BIN,
    ['-c', script, OWNER_DB_URL, sql, JSON.stringify(params)],
    { encoding: 'utf-8' },
  ).trim();
}

async function registerClinic(request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-ExpStats!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `ExpStats Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000088',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(
    execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]),
  );
  const [tenantId, adminId] = tenantRows[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );

  return { tenantId, adminId, username, password };
}

async function loginViaUi(page: Page, username: string, password: string) {
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

test('PR439 (real-app): GET /api/v1/expenses/stats auth, parity, reload, tenant isolation, and fail-closed RBAC', async ({
  page,
  request,
  browser,
}) => {
  const clinicA = await registerClinic(request, 'expstats_a');
  const clinicB = await registerClinic(request, 'expstats_b');

  // Seed Clinic A nonzero controls dated on authoritative UTC business_date.
  // Hand-worked math:
  //   treatment = 1000.00, active payment = 450.00 => outstanding = 550.00
  //   manual expenses: today 120.50, yesterday 80.25 => manual total = 200.75
  //   lab payment: today 50.00
  //   total_expenses = 200.75 + 50.00 = 250.75
  //   today_expenses = 120.50 + 50.00 = 170.50
  //   net_profit = 450.00 - 200.75 - 50.00 = 199.25
  const patA = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'ExpStats Pat A', '01000022001', 1, FALSE, 1, NOW()) RETURNING id`,
      [clinicA.tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000.00, 0.00, 'Done', (NOW() AT TIME ZONE 'UTC'), FALSE)`,
    [clinicA.tenantId, patA, clinicA.adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 450.00, (NOW() AT TIME ZONE 'UTC'), 1, FALSE)`,
    [clinicA.tenantId, patA, clinicA.adminId],
  );
  execSql(
    `INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes)
     VALUES (%s, 'E2E Gloves Today', 120.50, 'Supplies', (NOW() AT TIME ZONE 'UTC')::date, 'today control'),
            (%s, 'E2E Rent Yesterday', 80.25, 'Rent', ((NOW() AT TIME ZONE 'UTC')::date - 1), 'yesterday control')`,
    [clinicA.tenantId, clinicA.tenantId],
  );
  const labA = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at)
       VALUES (%s, 'ExpStats Lab A', TRUE, NOW()) RETURNING id`,
      [clinicA.tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO lab_payments (tenant_id, laboratory_id, amount, date, method)
     VALUES (%s, %s, 50.00, (NOW() AT TIME ZONE 'UTC'), 'Cash')`,
    [clinicA.tenantId, labA],
  );

  // Seed Clinic B with distinct large controls to prove zero cross-tenant leakage.
  const patB = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'ExpStats Pat B', '01000022002', 1, FALSE, 1, NOW()) RETURNING id`,
      [clinicB.tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Implant B', 8888.00, 0.00, 'Done', (NOW() AT TIME ZONE 'UTC'), FALSE)`,
    [clinicB.tenantId, patB, clinicB.adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 7777.00, (NOW() AT TIME ZONE 'UTC'), 1, FALSE)`,
    [clinicB.tenantId, patB, clinicB.adminId],
  );
  execSql(
    `INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes)
     VALUES (%s, 'Tenant B Expense', 4444.00, 'Equipment', (NOW() AT TIME ZONE 'UTC')::date, 'cross-tenant control')`,
    [clinicB.tenantId],
  );

  // Seed an expense-only actor in Clinic A (reuses Clinic A admin's synthetic bcrypt hash).
  const expOnlyUsername = `exponly_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const expOnlyPerms = JSON.stringify({
    version: 2,
    modules: { finance: 'read', reports: 'none' },
  });
  execSql(
    `INSERT INTO users (
       tenant_id, username, email, hashed_password, full_name, role, permissions,
       failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
       can_view_other_doctors_history, is_active, is_deleted,
       commission_percent, fixed_salary, per_appointment_fee
     )
     SELECT tenant_id, %s, %s, hashed_password, 'Expense Only', 'receptionist', %s,
            0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0
     FROM users WHERE id = %s`,
    [expOnlyUsername, `${expOnlyUsername}@example.invalid`, expOnlyPerms, clinicA.adminId],
  );

  // 1) Admin login through real UI + visit Expenses page
  await loginViaUi(page, clinicA.username, clinicA.password);
  await page.goto('/finance/cash-movements/expenses');
  await expect(page.getByText('E2E Gloves Today').first()).toBeVisible({ timeout: 15000 });

  // Before reload: authenticated fetch /expenses/stats vs /stats/finance
  const beforeReload = await page.evaluate(async (apiUrl) => {
    const [expRes, finRes] = await Promise.all([
      fetch(`${apiUrl}/expenses/stats`, { credentials: 'include' }),
      fetch(`${apiUrl}/stats/finance`, { credentials: 'include' }),
    ]);
    return {
      expStatus: expRes.status,
      finStatus: finRes.status,
      expBody: await expRes.json(),
      finBody: await finRes.json(),
    };
  }, API_URL);

  expect(beforeReload.expStatus).toBe(200);
  expect(beforeReload.finStatus).toBe(200);
  expect(beforeReload.expBody.success).toBe(true);
  expect(beforeReload.expBody.data).toEqual({
    total_revenue: 1000,
    total_received: 450,
    outstanding: 550,
    gross_receivables: 550,
    patient_credit_liabilities: 0,
    net_position: 550,
    monthly_revenue: 0,
    total_expenses: 250.75,
    net_profit: 199.25,
    today_revenue: 1000,
    today_received: 450,
    today_outstanding: 550,
    today_expenses: 170.5,
  });
  expect(beforeReload.expBody.data).toEqual(beforeReload.finBody.data);

  // 2) After full page.reload(): auth session persists and /expenses/stats stays exact
  await page.reload();
  await expect(page.getByText('E2E Gloves Today').first()).toBeVisible({ timeout: 15000 });

  const afterReload = await page.evaluate(async (apiUrl) => {
    const res = await fetch(`${apiUrl}/expenses/stats`, { credentials: 'include' });
    return { status: res.status, body: await res.json() };
  }, API_URL);

  expect(afterReload.status).toBe(200);
  expect(afterReload.body.success).toBe(true);
  expect(afterReload.body.data).toEqual(beforeReload.expBody.data);

  // 3) Separate browser context: expense-only actor gets 200 on /expenses, 403 on /expenses/stats
  const restrictedCtx = await browser.newContext();
  try {
    const restrictedPage = await restrictedCtx.newPage();
    await loginViaUi(restrictedPage, expOnlyUsername, clinicA.password);

    const checkRestricted = async () =>
      restrictedPage.evaluate(async (apiUrl) => {
        const [listRes, statsRes] = await Promise.all([
          fetch(`${apiUrl}/expenses`, { credentials: 'include' }),
          fetch(`${apiUrl}/expenses/stats`, { credentials: 'include' }),
        ]);
        return { listStatus: listRes.status, statsStatus: statsRes.status };
      }, API_URL);

    const resBefore = await checkRestricted();
    expect(resBefore.listStatus).toBe(200);
    expect(resBefore.statsStatus).toBe(403);

    await restrictedPage.reload();
    await expect(restrictedPage.locator('nav').first()).toBeVisible({ timeout: 20000 });

    const resAfter = await checkRestricted();
    expect(resAfter.listStatus).toBe(200);
    expect(resAfter.statsStatus).toBe(403);
  } finally {
    await restrictedCtx.close();
  }

  // 4) Unauthenticated request returns 401
  const unauthRes = await request.get(`${API_URL}/expenses/stats`);
  expect(unauthRes.status()).toBe(401);
});
