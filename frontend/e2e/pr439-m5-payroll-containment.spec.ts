/**
 * PR-439 M.5 / Amendment 5 Real-App Browser E2E: Payroll Physical-Deletion Containment.
 *
 * Uses built React UI + real FastAPI/auth/CSRF + disposable PostgreSQL 15 with
 * ZERO fake business responses and ZERO mocked endpoints.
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

function seedStaff(tenantId: number, tag: string, passwordHashFromUserId: number, fixedSalary = 5000) {
  const uname = `rec_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee, hire_date)
       SELECT %s, %s, %s, hashed_password, %s, 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, %s, 0, '2025-01-01'
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, `Staff ${tag}`, fixedSalary, passwordHashFromUserId],
    ),
  )[0][0] as number;
  return { id, username: uname };
}

async function registerAndLogin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-M5Pay!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `M5 Payroll Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000095',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

test('M.5 (browser): PayrollPage removes physical delete, enforces 409 DELETE refusal, reverses partial & full salaries with auth/reload', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'm5_pay');
  const staff = seedStaff(tenantId, 'M5Cont', adminId, 5000);

  const deleteRequests: string[] = [];
  page.on('request', (req) => {
    if (req.method() === 'DELETE' && req.url().includes('/api/v1/accounting/salaries')) {
      deleteRequests.push(req.url());
    }
  });

  await page.goto('/finance/team/payroll');
  await expect(page.getByText(staff.username).first()).toBeVisible({ timeout: 15000 });

  // 1. Create Installment 1 (2000 partial) via real SalaryPaymentDrawer.
  const staffRow = page.locator('tr', { hasText: staff.username }).first();
  await staffRow.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first().click();
  const drawer1 = page.getByRole('dialog');
  await expect(drawer1).toBeVisible({ timeout: 10000 });
  await drawer1.locator('#salary-payment-amount').fill('2000');
  await drawer1.locator('input[type="checkbox"]').first().check();
  const sal1Promise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/salaries') && res.request().method() === 'POST',
  );
  await drawer1.locator('button[type="submit"][form="salary-payment-form"]').click();
  const sal1Resp = await sal1Promise;
  expect(sal1Resp.status()).toBe(200);
  const sal1Id = (await sal1Resp.json()).data.payment_id as number;
  await expect(drawer1).toBeHidden({ timeout: 10000 });

  // 2. Create Installment 2 (3000 completion -> full 5000) via real SalaryPaymentDrawer.
  await staffRow.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first().click();
  const drawer2 = page.getByRole('dialog');
  await expect(drawer2).toBeVisible({ timeout: 10000 });
  await drawer2.locator('#salary-payment-amount').fill('3000');
  const sal2Promise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/salaries') && res.request().method() === 'POST',
  );
  await drawer2.locator('button[type="submit"][form="salary-payment-form"]').click();
  const sal2Resp = await sal2Promise;
  expect(sal2Resp.status()).toBe(200);
  const sal2Id = (await sal2Resp.json()).data.payment_id as number;
  await expect(drawer2).toBeHidden({ timeout: 10000 });

  // Exact create audit entity_id/target_user_id/performed_by_id recorded for both disbursements (zero NULL entity_id).
  const createAudits = JSON.parse(
    execSql(
      `SELECT entity_id, target_user_id, performed_by_id
       FROM audit_logs
       WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'
       ORDER BY entity_id`,
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [number, number, number][];
  expect(createAudits).toEqual([
    [sal1Id, staff.id, adminId],
    [sal2Id, staff.id, adminId],
  ]);

  // 3. Employee is fully paid, ZERO delete buttons exist, and UI sent ZERO DELETE requests.
  await expect(staffRow.getByText(/مسدد بالكامل|Fully Paid/i)).toBeVisible({ timeout: 15000 });
  await expect(page.locator('button[title*="إلغاء الصرف"], button[title*="إلغاء هذه الدفعة"], button[title*="Cancel this payment"], button[title*="Void Payment"]')).toHaveCount(0);
  await expect(page.locator('button[aria-label*="إلغاء الصرف"], button[aria-label*="إلغاء هذه الدفعة"], button[aria-label*="Cancel this payment"], button[aria-label*="Void Payment"]')).toHaveCount(0);
  await expect(staffRow.locator('.lucide-trash-2, .lucide-trash2')).toHaveCount(0);
  expect(deleteRequests).toHaveLength(0);

  // 4. Direct authenticated DELETE returns structured 409 and leaves both rows untouched.
  const delResult = await page.evaluate(
    async ({ apiUrl, paymentId }) => {
      const match = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = match ? decodeURIComponent(match[1]) : '';
      const resp = await fetch(`${apiUrl}/accounting/salaries/${paymentId}`, {
        method: 'DELETE',
        credentials: 'include',
        headers: csrf ? { 'X-CSRF-Token': csrf } : {},
      });
      const body = await resp.json().catch(() => ({}));
      return { status: resp.status, body };
    },
    { apiUrl: API_URL, paymentId: sal1Id },
  );
  expect(delResult.status).toBe(409);
  expect(delResult.body?.detail?.code).toBe('salary_payment_delete_disabled_use_reverse');
  expect(delResult.body?.detail?.action).toBe('POST /api/v1/accounting/salaries/{payment_id}/reverse');

  const rowsAfterDel = JSON.parse(
    execSql(
      'SELECT id, is_reversed FROM salary_payments WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [number, boolean][];
  expect(rowsAfterDel).toEqual([
    [sal1Id, false],
    [sal2Id, false],
  ]);

  // 5. Reverse ONLY Installment 1 via UI modal with real v2 headers.
  const rev1Btn = page.getByTestId(`reverse-salary-payment-${sal1Id}`).locator('visible=true').first();
  await expect(rev1Btn).toBeVisible({ timeout: 15000 });
  await rev1Btn.click();
  const revDialog1 = page.getByRole('dialog');
  await expect(revDialog1).toBeVisible({ timeout: 10000 });
  await revDialog1.locator('input').first().fill('Partial installment undo');
  const rev1Promise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/accounting/salaries/${sal1Id}/reverse`) && res.request().method() === 'POST',
  );
  await revDialog1.getByRole('button', { name: /تأكيد عكس الصرف|Confirm/i }).last().click();
  const rev1Resp = await rev1Promise;
  expect(rev1Resp.status()).toBe(200);
  const rev1Headers = rev1Resp.request().headers();
  expect(rev1Headers['x-client-contract-version']).toBe('2');
  expect(rev1Headers['idempotency-key']).toBeTruthy();
  expect(rev1Headers['x-tenant-restore-epoch']).toBe('0');

  // 6. Reload with auth and verify reversed badge, sibling preservation, partial status, and DB audit.
  await page.reload();
  await expect(page.getByText(staff.username).first()).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId(`payroll-reversed-badge-${sal1Id}`).locator('visible=true').first()).toContainText('Partial installment undo');
  await expect(page.getByTestId(`reverse-salary-payment-${sal2Id}`).locator('visible=true').first()).toBeVisible();

  const rowAfterReload1 = page.locator('tr', { hasText: staff.username }).first();
  await expect(rowAfterReload1.getByText(/^(مسدد جزئياً|Partially Paid)$/).first()).toBeVisible({ timeout: 10000 });
  await expect(rowAfterReload1.getByLabel('3000 EGP').first()).toBeVisible();
  await expect(rowAfterReload1.getByLabel('2000 EGP').first()).toBeVisible();
  await expect(rowAfterReload1.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first()).toBeVisible();

  const rowsAfterRev1 = JSON.parse(
    execSql(
      'SELECT id, is_reversed, reversal_reason FROM salary_payments WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [number, boolean, string | null][];
  expect(rowsAfterRev1).toEqual([
    [sal1Id, true, 'Partial installment undo'],
    [sal2Id, false, null],
  ]);
  expect(
    JSON.parse(
      execSql(
        `SELECT entity_id, target_user_id, performed_by_id
         FROM audit_logs
         WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'
         ORDER BY entity_id`,
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    ),
  ).toEqual([[sal1Id, staff.id, adminId]]);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0],
  ).toBe(1);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'delete'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0],
  ).toBe(0);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0],
  ).toBe(0);

  // 7. Reverse sibling Installment 2 -> full undo, reload, verify both rows preserved as reversed.
  const rev2Btn = page.getByTestId(`reverse-salary-payment-${sal2Id}`).locator('visible=true').first();
  await rev2Btn.click();
  const revDialog2 = page.getByRole('dialog');
  await expect(revDialog2).toBeVisible({ timeout: 10000 });
  await revDialog2.locator('input').first().fill('Full salary undo');
  const rev2Promise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/accounting/salaries/${sal2Id}/reverse`) && res.request().method() === 'POST',
  );
  await revDialog2.getByRole('button', { name: /تأكيد عكس الصرف|Confirm/i }).last().click();
  expect((await rev2Promise).status()).toBe(200);

  await page.reload();
  await expect(page.getByText(staff.username).first()).toBeVisible({ timeout: 15000 });
  await expect(page.getByTestId(`payroll-reversed-badge-${sal1Id}`).locator('visible=true').first()).toContainText('Partial installment undo');
  await expect(page.getByTestId(`payroll-reversed-badge-${sal2Id}`).locator('visible=true').first()).toContainText('Full salary undo');

  const rowAfterReload2 = page.locator('tr', { hasText: staff.username }).first();
  await expect(rowAfterReload2.getByText(/^(غير مسدد|Unpaid)$/).first()).toBeVisible({ timeout: 10000 });
  await expect(rowAfterReload2.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first()).toBeVisible();

  const rowsAfterRev2 = JSON.parse(
    execSql(
      'SELECT id, is_reversed, reversal_reason FROM salary_payments WHERE tenant_id = %s ORDER BY id',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [number, boolean, string | null][];
  expect(rowsAfterRev2).toEqual([
    [sal1Id, true, 'Partial installment undo'],
    [sal2Id, true, 'Full salary undo'],
  ]);
  expect(
    JSON.parse(
      execSql(
        `SELECT entity_id, target_user_id, performed_by_id
         FROM audit_logs
         WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'
         ORDER BY entity_id`,
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    ),
  ).toEqual([
    [sal1Id, staff.id, adminId],
    [sal2Id, staff.id, adminId],
  ]);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0],
  ).toBe(2);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'delete'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0],
  ).toBe(0);
});

test('T058 manager salary includes fees or a separate bonus exactly once after reload', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 't058');
  const fees = seedStaff(tenantId, 'Fees', adminId, 4000);
  const bonus = seedStaff(tenantId, 'Bonus', adminId, 4000);
  execSql(
    `UPDATE users SET role='manager', per_appointment_fee=CASE WHEN id=%s THEN 1000 ELSE 0 END
     WHERE tenant_id=%s AND id IN (%s,%s)`,
    [fees.id, tenantId, fees.id, bonus.id],
  );
  execSql(
    `WITH person AS (
       INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Payroll fixture', '01066660004', 624, FALSE, 1, NOW()) RETURNING id, tenant_id
     )
     INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, is_deleted, version_id)
     SELECT tenant_id, id, %s, date_trunc('month', NOW() AT TIME ZONE 'UTC') + n * interval '1 hour',
            30, 'Completed', FALSE, 1 FROM person CROSS JOIN generate_series(9,10) n`,
    [tenantId, adminId],
  );
  await page.goto('/finance/team/payroll');
  for (const [staff, base, extra] of [[fees, 6000, 0], [bonus, 4000, 500]] as const) {
    const row = page.locator('tr', { hasText: staff.username }).first();
    await row.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first().click();
    const drawer = page.getByRole('dialog');
    await expect(drawer.locator('#salary-payment-amount')).toHaveValue(String(base));
    if (extra) await drawer.locator('#salary-bonuses').fill(String(extra));
    const paid = page.waitForResponse(r => r.url().includes('/api/v1/accounting/salaries') && r.request().method() === 'POST');
    await drawer.locator('button[type="submit"][form="salary-payment-form"]').click();
    expect((await paid).status()).toBe(200);
    await expect(drawer).toBeHidden();
    const status = page.waitForResponse(r => r.url().includes('/api/v1/accounting/salaries?') && r.request().method() === 'GET');
    await page.reload();
    await expect(row).toBeVisible();
    const employees = (await (await status).json()).data.employees;
    const employee = employees.find((item: { id: number }) => item.id === staff.id);
    expect(Number(employee.paid_base_amount)).toBe(base);
    expect(Number(employee.paid_amount)).toBe(base + extra);
    expect(Number(employee.remaining_amount)).toBe(0);
    expect(JSON.parse(execSql(
      'SELECT amount::text, bonuses::text, net_amount::text FROM salary_payments WHERE tenant_id=%s AND user_id=%s',
      [tenantId, staff.id], { url: APP_DB_URL, tenantId },
    ))).toEqual([[base.toFixed(2), extra.toFixed(2), (base + extra).toFixed(2)]]);
  }
});
