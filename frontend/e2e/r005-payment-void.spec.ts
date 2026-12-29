/**
 * R-005 Real-App E2E Regression Suite.
 *
 * Verifies auditable payment void from BOTH real built UI screens:
 *  1. PaymentsPage (/finance/payments) with linked installment plan & completed plan safety
 *  2. PatientDetails -> Billing tab (PatientBilling)
 *
 * Runs against the REAL built Dentix app (frontend/dist) + live FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15 with restricted
 * NOBYPASSRLS reads, real login auth, and full page reload persistence checks.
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
  const password = 'Dentix-R005!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R005 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000099',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );
  execSql(
    `INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
     VALUES ('installments', 'Installments', TRUE, 100)
     ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100`,
  );
  execSql("DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = 'installments'", [tenantId]);
  execSql(
    "INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, 'installments', TRUE)",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

test('R-005 (real-app): PaymentsPage voids installment payment via POST /void, preserves receipt & audit across reload', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r005_pp');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R005 UI Payments', '01000005101', 501, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Ortho Plan', 12000, 0, 'Done', NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  // Create installment plan and collect 3000 + 1000 + 1000 through real authenticated v2 HTTP calls.
  const setup = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '';
      const headers = (key: string) => ({
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': key,
        'X-Tenant-Restore-Epoch': '0',
        ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
      });
      const due = new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10);
      const planRes = await fetch(`${apiUrl}/installments/plans`, {
        method: 'POST',
        credentials: 'include',
        headers: headers(`r005-e2e-plan-${Date.now()}`),
        body: JSON.stringify({
          patient_id: patId,
          title: 'Plan 12k',
          total_amount: '12000.00',
          down_payment: '3000.00',
          num_installments: 9,
          first_due_date: due,
        }),
      });
      const planBody = await planRes.json();
      if (!planRes.ok) {
        return {
          planStatus: planRes.status,
          downStatus: 0,
          reg0Status: 0,
          reg1Status: 0,
          planBody,
          downBody: null,
          reg0Body: null,
          reg1Body: null,
          planId: 0,
          voidPayId: 0,
        };
      }
      const plan = planBody.data;
      const down = plan.items.find((i: { is_down_payment: boolean }) => i.is_down_payment);
      const regs = plan.items.filter((i: { is_down_payment: boolean }) => !i.is_down_payment);

      const downRes = await fetch(`${apiUrl}/installments/plans/${plan.id}/collect`, {
        method: 'POST',
        credentials: 'include',
        headers: headers(`r005-e2e-down-${Date.now()}`),
        body: JSON.stringify({ amount: '3000.00', allocations: [{ installment_item_id: down.id, amount: '3000.00' }] }),
      });
      const downBody = await downRes.json();

      const reg0Res = await fetch(`${apiUrl}/installments/plans/${plan.id}/collect`, {
        method: 'POST',
        credentials: 'include',
        headers: headers(`r005-e2e-r0-${Date.now()}`),
        body: JSON.stringify({ amount: '1000.00', allocations: [{ installment_item_id: regs[0].id, amount: '1000.00' }] }),
      });
      const reg0Body = await reg0Res.json();

      const reg1Res = await fetch(`${apiUrl}/installments/plans/${plan.id}/collect`, {
        method: 'POST',
        credentials: 'include',
        headers: headers(`r005-e2e-r1-${Date.now()}`),
        body: JSON.stringify({ amount: '1000.00', allocations: [{ installment_item_id: regs[1].id, amount: '1000.00' }] }),
      });
      const reg1Body = await reg1Res.json();

      return {
        planStatus: planRes.status,
        downStatus: downRes.status,
        reg0Status: reg0Res.status,
        reg1Status: reg1Res.status,
        planBody,
        downBody,
        reg0Body,
        reg1Body,
        planId: Number(plan.id),
        voidPayId: Number(reg1Body?.data?.payment_id || 0),
      };
    },
    { apiUrl: API_URL, patId: pid },
  );
  expect(setup.planStatus, JSON.stringify(setup.planBody)).toBe(200);
  expect(setup.downStatus, JSON.stringify(setup.downBody)).toBe(200);
  expect(setup.reg0Status, JSON.stringify(setup.reg0Body)).toBe(200);
  expect(setup.reg1Status, JSON.stringify(setup.reg1Body)).toBe(200);
  expect(setup.planId).toBeGreaterThan(0);
  expect(setup.voidPayId).toBeGreaterThan(0);
  const { planId, voidPayId } = setup;
  const origReceipt = JSON.parse(
    execSql('SELECT receipt_number FROM payments WHERE tenant_id = %s AND id = %s', [tenantId, voidPayId], {
      url: APP_DB_URL,
      tenantId,
    }),
  )[0][0] as number;

  let hitMethod = '';
  let hitUrl = '';
  let hitStatus = 0;
  let hitVersionHeader = '';
  let hitIdemKey = '';
  page.on('response', (res) => {
    if (res.url().includes(`/api/v1/payments/${voidPayId}/void`) || (res.request().method() === 'DELETE' && res.url().includes(`/api/v1/payments/${voidPayId}`))) {
      hitMethod = res.request().method();
      hitUrl = res.url();
      hitStatus = res.status();
      hitVersionHeader = res.request().headers()['x-client-contract-version'] || '';
      hitIdemKey = res.request().headers()['idempotency-key'] || '';
    }
  });

  await page.goto('/finance/payments');
  await expect(page.getByText(`#${origReceipt}`).first()).toBeVisible({ timeout: 10000 });
  await page.locator('tr', { hasText: `#${origReceipt}` }).first().getByRole('button').first().click();

  await page.getByRole('button', { name: /إلغاء سند التحصيل|Void Receipt/i }).first().click();
  const alertBox = page.getByRole('alert');
  await alertBox.getByRole('textbox').fill('Duplicate receipt');
  await alertBox.getByRole('button', { name: /تأكيد الإلغاء|Confirm Void/i }).click();
  await expect.poll(() => hitStatus, { timeout: 10000 }).toBe(200);

  expect(hitMethod).toBe('POST');
  expect(hitUrl).toContain(`/api/v1/payments/${voidPayId}/void`);
  expect(hitVersionHeader).toBe('2');
  expect(hitIdemKey.length).toBeGreaterThan(5);

  // Wait for UI onSuccess invalidations and natural drawer close to clear payment_id before reloading.
  const visibleTotalBar = page.getByText(/إجمالي المعروض|Visible Total/i).locator('..');
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  await expect.poll(() => new URL(page.url()).searchParams.get('payment_id'), { timeout: 10000 }).toBeNull();
  await expect(page.getByTestId(`payment-voided-badge-${voidPayId}`)).toBeVisible({ timeout: 10000 });
  await expect(visibleTotalBar.getByLabel('4000 EGP')).toBeVisible({ timeout: 10000 });

  // Full page reload persistence check.
  await page.reload();
  await expect(page.getByTestId(`payment-voided-badge-${voidPayId}`)).toBeVisible({ timeout: 10000 });
  await expect(page.getByText(`#${origReceipt}`).first()).toBeVisible();
  await expect(visibleTotalBar.getByLabel('4000 EGP')).toBeVisible();
  await expect(page.getByLabel('4000 EGP').first()).toBeVisible();

  // Open voided receipt drawer -> shows void reason, no void action button.
  await page.locator('tr', { hasText: `#${origReceipt}` }).first().getByRole('button').first().click();
  await expect(page.getByTestId('drawer-voided-status-banner')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('drawer-voided-status-banner')).toContainText('Duplicate receipt');
  await expect(page.getByRole('button', { name: /إلغاء سند التحصيل|Void Receipt/i })).toHaveCount(0);

  // Restricted DB assertions.
  const payDb = JSON.parse(
    execSql(
      'SELECT receipt_number, is_voided, void_reason FROM payments WHERE tenant_id = %s AND id = %s',
      [tenantId, voidPayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payDb).toEqual([[origReceipt, true, 'Duplicate receipt']]);

  const allocDb = JSON.parse(
    execSql(
      'SELECT is_voided FROM installment_payment_allocations WHERE tenant_id = %s AND payment_id = %s',
      [tenantId, voidPayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(allocDb).toEqual([[true]]);

  const auditDb = JSON.parse(
    execSql(
      "SELECT action, entity_type, entity_id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
      [tenantId, voidPayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(auditDb.length).toBe(1);

  const intentDb = JSON.parse(
    execSql(
      "SELECT status FROM financial_intents WHERE tenant_id = %s AND operation = 'payment.void' AND target_id = %s",
      [tenantId, String(voidPayId)],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intentDb).toEqual([['completed']]);

  // Live API reconciliation.
  const totals = await page.evaluate(
    async ({ apiUrl, patId, targetPlanId }) => {
      const inv = await fetch(`${apiUrl}/patients/${patId}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const dash = await fetch(`${apiUrl}/stats/dashboard`, { credentials: 'include' }).then((r) => r.json());
      const comp = await fetch(`${apiUrl}/accounting/comprehensive-stats`, { credentials: 'include' }).then((r) => r.json());
      const inst = await fetch(`${apiUrl}/installments/patients/${patId}`, { credentials: 'include' }).then((r) => r.json());
      const plan = inst.data.plans.find((p: { id: number }) => p.id === targetPlanId);
      return {
        invPaid: Number(inv.data.totals.paid_total),
        invRem: Number(inv.data.totals.remaining_total),
        dashRec: Number(dash.data.total_received),
        compCol: Number(comp.data.income.total_collected),
        instPaid: Number(plan.paid_amount),
        instRem: Number(plan.remaining_amount),
      };
    },
    { apiUrl: API_URL, patId: pid, targetPlanId: planId },
  );
  expect(totals).toEqual({
    invPaid: 4000,
    invRem: 8000,
    dashRec: 4000,
    compCol: 4000,
    instPaid: 4000,
    instRem: 8000,
  });
});

test('R-005 (real-app): PatientDetails Billing voids payment via POST /void, persists across reload, updates reports', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r005_pb');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R005 UI Billing', '01000005102', 502, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, 'Done', NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );
  const payId = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 400, NOW(), 8, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  let hitMethod = '';
  let hitUrl = '';
  let hitStatus = 0;
  let hitVersionHeader = '';
  let hitIdemKey = '';
  page.on('response', (res) => {
    if (res.url().includes(`/api/v1/payments/${payId}/void`) || (res.request().method() === 'DELETE' && res.url().includes(`/api/v1/payments/${payId}`))) {
      hitMethod = res.request().method();
      hitUrl = res.url();
      hitStatus = res.status();
      hitVersionHeader = res.request().headers()['x-client-contract-version'] || '';
      hitIdemKey = res.request().headers()['idempotency-key'] || '';
    }
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByRole('tab', { name: /سجل المدفوعات|Payments/i }).first().click();
  await expect(page.getByText('#8').first()).toBeVisible({ timeout: 10000 });
  await page.getByTestId(`void-payment-${payId}`).click();

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.getByTestId('void-payment-reason-input').fill('Entered by mistake');
  await dialog.getByTestId('confirm-void-payment-btn').click();
  await expect.poll(() => hitStatus, { timeout: 10000 }).toBe(200);

  expect(hitMethod).toBe('POST');
  expect(hitUrl).toContain(`/api/v1/payments/${payId}/void`);
  expect(hitVersionHeader).toBe('2');
  expect(hitIdemKey.length).toBeGreaterThan(5);

  // Full page reload persistence check.
  await expect(page.getByText('1,000').first()).toBeVisible({ timeout: 10000 });
  await page.reload();
  await expect(page.getByText('1,000').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('tab', { name: /سجل المدفوعات|Payments/i }).first().click();
  await expect(page.getByText('#8').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId(`patient-payment-voided-${payId}`)).toBeVisible();
  await expect(page.getByText('Entered by mistake')).toBeVisible();
  await expect(page.getByTestId(`void-payment-${payId}`)).toHaveCount(0);

  // Restricted DB assertions.
  const payDb = JSON.parse(
    execSql(
      'SELECT receipt_number, is_voided, void_reason FROM payments WHERE tenant_id = %s AND id = %s',
      [tenantId, payId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payDb).toEqual([[8, true, 'Entered by mistake']]);

  const auditDb = JSON.parse(
    execSql(
      "SELECT action, entity_type, entity_id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
      [tenantId, payId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(auditDb.length).toBe(1);

  const intentDb = JSON.parse(
    execSql(
      "SELECT status FROM financial_intents WHERE tenant_id = %s AND operation = 'payment.void' AND target_id = %s",
      [tenantId, String(payId)],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intentDb).toEqual([['completed']]);

  const totals = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const inv = await fetch(`${apiUrl}/patients/${patId}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const dash = await fetch(`${apiUrl}/stats/dashboard`, { credentials: 'include' }).then((r) => r.json());
      const comp = await fetch(`${apiUrl}/accounting/comprehensive-stats`, { credentials: 'include' }).then((r) => r.json());
      return {
        paid: Number(inv.data.totals.paid_total),
        remaining: Number(inv.data.totals.remaining_total),
        dashReceived: Number(dash.data.total_received),
        compCollected: Number(comp.data.income.total_collected),
      };
    },
    { apiUrl: API_URL, patId: pid },
  );
  expect(totals).toEqual({ paid: 0, remaining: 1000, dashReceived: 0, compCollected: 0 });
});

test('R-005 (real-app): PaymentsPage explicit payment_id deep-link reload to voided receipt shows voided badge, 0 visible total, and no void action', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r005_dl');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R005 Deep Link', '01000005103', 503, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Bridge', 1500, 0, 'Done', NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 1000, NOW(), 21, FALSE)`,
    [tenantId, pid, adminId],
  );
  const voidPayId = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 500, NOW(), 22, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  const voidResult = await page.evaluate(
    async ({ apiUrl, targetPayId }) => {
      const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '';
      const res = await fetch(`${apiUrl}/payments/${targetPayId}/void`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          'Idempotency-Key': `r005-dl-void-${Date.now()}`,
          'X-Tenant-Restore-Epoch': '0',
          ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
        },
        body: JSON.stringify({ reason: 'Filtered deep-link check' }),
      });
      return { status: res.status, body: await res.json() };
    },
    { apiUrl: API_URL, targetPayId: voidPayId },
  );
  expect(voidResult.status, JSON.stringify(voidResult.body)).toBe(200);

  await page.goto(`/finance/payments?payment_id=${voidPayId}`);
  await page.reload();

  expect(new URL(page.url()).searchParams.get('payment_id')).toBe(String(voidPayId));
  await expect(page.getByTestId('drawer-voided-status-banner')).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId('drawer-voided-status-banner')).toContainText('Filtered deep-link check');
  await expect(page.getByTestId('drawer-payment-voided-badge')).toBeVisible();
  await expect(page.getByRole('button', { name: /إلغاء سند التحصيل|Void Receipt/i })).toHaveCount(0);

  const visibleTotalBar = page.getByText(/إجمالي المعروض|Visible Total/i).locator('..');
  await expect(visibleTotalBar.getByLabel('0 EGP')).toBeVisible({ timeout: 10000 });
  await expect(visibleTotalBar.getByLabel('1000 EGP')).toHaveCount(0);
  await expect(visibleTotalBar.getByLabel('500 EGP')).toHaveCount(0);
  await expect(page.getByTestId(`payment-voided-badge-${voidPayId}`)).toBeVisible({ timeout: 10000 });
});
