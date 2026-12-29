/**
 * Phase 1 opening slice (R-010/R-011) real-application browser E2E regression.
 *
 * Uses the REAL built Dentix React app (frontend/dist) + live FastAPI backend
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15 + real auth/CSRF.
 * Exercises the real RecordPaymentModal -> POST /api/v1/payments -> reload ->
 * independent authenticated API & restricted NOBYPASSRLS DB checks.
 * ZERO synthetic HTML, ZERO mocked success responses.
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
  const password = 'Dentix-P1Comm!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `P1 Comm Clinic ${unique}`,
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

function seedDoctor(tenantId: number, tag: string, passwordHashFromUserId: number): number {
  const uname = `doc_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  return JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee)
       SELECT %s, %s, %s, hashed_password, %s, 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, `Dr ${tag}`, passwordHashFromUserId],
    ),
  )[0][0] as number;
}

function normalizeDigits(text: string): string {
  return text
    .replace(/[٠-٩]/g, (d) => String('٠١٢٣٤٥٦٧٨٩'.indexOf(d)))
    .replace(/[۰-۹]/g, (d) => String('۰۱۲۳۴۵۶۷۸۹'.indexOf(d)))
    .replace(/٫/g, '.')
    .replace(/[,٬\s]/g, '');
}

test('R-010/R-011 (browser): RecordPaymentModal 11000 over 9000 net -> 9000 alloc, 2000 credit, 2700 commission', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'p1_comm');
  const doctorId = seedDoctor(tenantId, 'p1_comm', adminId);

  // Create real policy, patient, and treatment (cost=10000, discount=1000 -> net=9000) via authenticated browser API.
  const setup = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const headers = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      };

      const polRes = await fetch(`${apiUrl}/accounting/doctor-policies`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          doctor_id: docId,
          model: 'earned_allocations',
          rate: '0.30',
          effective_from: '2026-01-01',
          policy_ref: 'e2e-p1-v1',
        }),
      });
      const polText = await polRes.text();

      const patRes = await fetch(`${apiUrl}/patients`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          name: 'P1 Commission Browser Patient',
          phone: '01000009011',
          age: 35,
        }),
      });
      const patText = await patRes.text();
      const patId = JSON.parse(patText)?.data?.id;

      const txRes = await fetch(`${apiUrl}/treatments`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          patient_id: patId,
          doctor_id: docId,
          procedure: 'Implant',
          cost: 10000,
          discount: 1000,
          date: '2026-06-01T10:00:00',
        }),
      });
      const txText = await txRes.text();
      const txId = JSON.parse(txText)?.data?.id;

      return {
        polOk: polRes.ok,
        polText,
        patOk: patRes.ok,
        patText,
        patId,
        txOk: txRes.ok,
        txText,
        txId,
      };
    },
    { apiUrl: API_URL, docId: doctorId },
  );

  expect(setup.polOk, setup.polText).toBeTruthy();
  expect(setup.patOk, setup.patText).toBeTruthy();
  expect(setup.txOk, setup.txText).toBeTruthy();

  // Exercise real working RecordPaymentModal on /finance/patient-accounts.
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('P1 Commission Browser Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('11000');

  // RecordPaymentModal surfaces an explicit overpayment alert & confirmation checkbox before submit.
  const overpayAlert = page.getByRole('alert').filter({ hasText: /أكبر من المتبقي|exceeds|credit_balance/i }).first();
  await expect(overpayAlert).toBeVisible({ timeout: 5000 });
  await overpayAlert.locator('input[type="checkbox"]').check();

  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status(), `POST /api/v1/payments failed: ${resp.status()}`).toBeLessThan(300);
  const payJson = await resp.json();
  const payId = payJson?.data?.id as number;
  expect(payId).toBeTruthy();

  // Reload and verify UI renders persisted payment / net figures.
  await page.reload();
  const row = page.locator('tr', { hasText: 'P1 Commission Browser Patient' }).first();
  await expect(row).toBeVisible({ timeout: 10000 });
  const rowDigits = normalizeDigits(await row.innerText());
  expect(rowDigits).toContain('9000');
  expect(rowDigits).toContain('11000');

  // Independent authenticated API check of persisted commission postings.
  const postingsRes = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const res = await fetch(`${apiUrl}/accounting/commission-postings?doctor_id=${docId}`, {
        credentials: 'include',
      });
      return { ok: res.ok, status: res.status, json: await res.json() };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(postingsRes.ok).toBeTruthy();
  const apiPostings = postingsRes.json?.data?.postings ?? [];
  expect(apiPostings.length).toBe(1);
  expect(Number(apiPostings[0].delta_amount)).toBe(2700);
  expect(apiPostings[0].treatment_id).toBe(setup.txId);

  // Independent restricted NOBYPASSRLS DB assertions.
  const payments = JSON.parse(
    execSql(
      'SELECT id, amount::text FROM payments WHERE tenant_id = %s AND patient_id = %s',
      [tenantId, setup.patId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payments).toEqual([[payId, '11000.00']]);

  const allocs = JSON.parse(
    execSql(
      'SELECT payment_id, treatment_id, amount::text FROM payment_allocations WHERE tenant_id = %s AND is_reversed = FALSE',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(allocs).toEqual([[payId, setup.txId, '9000.00']]);

  const dbPostings = JSON.parse(
    execSql(
      'SELECT doctor_id, treatment_id, delta_amount::text, status FROM doctor_commission_postings WHERE tenant_id = %s',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(dbPostings).toEqual([[doctorId, setup.txId, '2700.00', 'posted']]);

  const intents = JSON.parse(
    execSql(
      "SELECT status FROM financial_intents WHERE tenant_id = %s AND operation = 'payment.create'",
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(intents).toEqual([['completed']]);

  // The remaining credit earns nothing until staff explicitly apply it.
  const secondId = await page.evaluate(async ({apiUrl, doctorId, patientId}) => {
    const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
    const created = await fetch(apiUrl + '/treatments', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf?.[1] ?? '') },
      body: JSON.stringify({ patient_id: patientId, doctor_id: doctorId, procedure: 'Implant', cost: 4000 }),
    });
    return (await created.json()).data.id;
  }, { apiUrl: API_URL, doctorId, patientId: setup.patId });
  await page.goto(`/patients/${setup.patId}?tab=billing`);
  await page.getByRole('tab', { name: /سجل المدفوعات|Payments/i }).first().click();
  await page.getByRole('button', { name: /تخصيص الرصيد|Apply credit/i }).click();
  const dialog = page.getByRole('dialog');
  await dialog.locator('select').selectOption(String(secondId));
  await dialog.locator('input').fill('500');
  const applied = page.waitForResponse(r => r.url().endsWith(`/payments/${payId}/allocations`) && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: /تأكيد التخصيص|Confirm allocation/i }).click();
  expect((await applied).status()).toBe(200);
  await expect(dialog).toBeHidden();
  await page.reload();
  expect(JSON.parse(execSql(
    'SELECT treatment_id, delta_amount::text FROM doctor_commission_postings WHERE tenant_id = %s ORDER BY id',
    [tenantId], { url: APP_DB_URL, tenantId },
  ))).toEqual([[setup.txId, '2700.00'], [secondId, '150.00']]);
  expect(JSON.parse(execSql(
    'SELECT count(*),sum(amount)::text FROM payments WHERE tenant_id = %s AND patient_id = %s',
    [tenantId, setup.patId], { url: APP_DB_URL, tenantId },
  ))).toEqual([[1, '11000.00']]);
});

test('R-010/R-011 (browser): multi-payment 9000+2000, refund 1500, void P2 -> 7500 alloc, 2250 commission', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'p1_mvoid');
  const doctorId = seedDoctor(tenantId, 'p1_mvoid', adminId);

  const setup = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const headers = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      };

      const polRes = await fetch(`${apiUrl}/accounting/doctor-policies`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          doctor_id: docId,
          model: 'earned_allocations',
          rate: '0.30',
          effective_from: '2026-01-01',
          policy_ref: 'e2e-mv-v1',
        }),
      });
      const patRes = await fetch(`${apiUrl}/patients`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          name: 'P1 Multi Void Browser Patient',
          phone: '01000009022',
          age: 38,
        }),
      });
      const patJson = await patRes.json();
      const patId = patJson?.data?.id as number;
      const fileNum = patJson?.data?.clinic_file_number ?? patId;

      const txRes = await fetch(`${apiUrl}/treatments`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          patient_id: patId,
          doctor_id: docId,
          procedure: 'Implant',
          cost: 9000,
          discount: 0,
        }),
      });
      const txJson = await txRes.json();
      return {
        polOk: polRes.ok,
        patOk: patRes.ok,
        txOk: txRes.ok,
        patId,
        fileNum,
        txId: txJson?.data?.id as number,
      };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(setup.polOk && setup.patOk && setup.txOk).toBeTruthy();

  // Payment 1 (9000) via real working RecordPaymentModal.
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('P1 Multi Void Browser Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('9000');
  const p1RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const p1Resp = await p1RespPromise;
  expect(p1Resp.status()).toBeLessThan(300);

  // Payment 2 (2000 credit) via real working RecordPaymentModal on PaymentsPage.
  // PatientAccountsPage hides inline '+' at 0 balance, and navigating from PatientStatementDrawer
  // triggers DentixDrawer onCloseAutoFocus which dismisses the newly opened modal (unrelated UI quirk).
  await page.goto(`/finance/cash-movements/payments?patient_id=${setup.patId}`);
  const patientsRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patients') && res.request().method() === 'GET' && res.ok(),
  );
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await patientsRespPromise;
  await expect(page.getByRole('dialog').getByRole('combobox')).toHaveValue(/P1 Multi Void Browser Patient/, { timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('2000');
  const p2RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const p2Resp = await p2RespPromise;
  expect(p2Resp.status()).toBeLessThan(300);
  const p2Id = (await p2Resp.json())?.data?.id as number;
  expect(p2Id).toBeTruthy();

  // Refund 1500 + void P2 via live authenticated v2 session (working backend callers; UI modals remain R-003/R-005).
  const adjAndVoid = await page.evaluate(
    async ({ apiUrl, patId, fileNum, pay2Id }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const baseHeaders = (key: string) => ({
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': key,
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      });
      const rRes = await fetch(`${apiUrl}/patient-adjustments/refund`, {
        method: 'POST',
        credentials: 'include',
        headers: baseHeaders(`e2e-mv-ref-${Date.now()}`),
        body: JSON.stringify({
          patient_id: patId,
          expected_clinic_file_number: fileNum,
          amount: 1500,
        }),
      });
      const rText = await rRes.text();
      const vRes = await fetch(`${apiUrl}/payments/${pay2Id}/void`, {
        method: 'POST',
        credentials: 'include',
        headers: baseHeaders(`e2e-mv-void-${Date.now()}`),
        body: JSON.stringify({ reason: 'e2e entry error' }),
      });
      const vText = await vRes.text();
      return { rOk: rRes.ok, rStatus: rRes.status, rText, vOk: vRes.ok, vStatus: vRes.status, vText };
    },
    { apiUrl: API_URL, patId: setup.patId, fileNum: setup.fileNum, pay2Id: p2Id },
  );
  expect(adjAndVoid.rOk, `refund failed ${adjAndVoid.rStatus}: ${adjAndVoid.rText}`).toBeTruthy();
  expect(adjAndVoid.vOk, `void failed ${adjAndVoid.vStatus}: ${adjAndVoid.vText}`).toBeTruthy();

  // Navigate back to PatientAccountsPage, reload, and assert persisted UI row shows 9000 net / 7500 paid / 1500 remaining.
  await page.goto('/finance/patient-accounts');
  await page.reload();
  const row = page.locator('tr', { hasText: 'P1 Multi Void Browser Patient' }).first();
  await expect(row).toBeVisible({ timeout: 10000 });
  const rowDigits = normalizeDigits(await row.innerText());
  expect(rowDigits).toContain('9000');
  expect(rowDigits).toContain('7500');
  expect(rowDigits).toContain('1500');

  // Independent authenticated API check of net commission postings = 2250.
  const apiNet = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const res = await fetch(`${apiUrl}/accounting/commission-postings?doctor_id=${docId}`, {
        credentials: 'include',
      });
      const json = await res.json();
      const postings = json?.data?.postings ?? [];
      return {
        ok: res.ok,
        sum: postings.reduce((acc: number, p: { delta_amount: string }) => acc + Number(p.delta_amount), 0),
        count: postings.length,
      };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(apiNet.ok).toBeTruthy();
  expect(apiNet.count).toBeGreaterThanOrEqual(2);
  expect(apiNet.sum).toBe(2250);

  // Independent restricted NOBYPASSRLS DB checks.
  const activeAllocSum = JSON.parse(
    execSql(
      'SELECT COALESCE(SUM(amount), 0)::numeric(14,2)::text FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE',
      [tenantId, setup.txId],
      { url: APP_DB_URL, tenantId },
    ),
  )[0][0];
  expect(activeAllocSum).toBe('7500.00');

  const remCount = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND reversal_of_id IS NOT NULL',
      [tenantId, setup.txId],
      { url: APP_DB_URL, tenantId },
    ),
  )[0][0];
  expect(remCount).toBe(1);

  const dbCommSum = JSON.parse(
    execSql(
      "SELECT COALESCE(SUM(delta_amount), 0)::numeric(14,2)::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted'",
      [tenantId, setup.txId],
      { url: APP_DB_URL, tenantId },
    ),
  )[0][0];
  expect(dbCommSum).toBe('2250.00');

  const voidedP2 = JSON.parse(
    execSql(
      'SELECT is_voided, receipt_number FROM payments WHERE tenant_id = %s AND id = %s',
      [tenantId, p2Id],
      { url: APP_DB_URL, tenantId },
    ),
  )[0];
  expect(voidedP2[0]).toBe(true);
  expect(voidedP2[1]).toBeTruthy();
});

test('R-010/R-011 (browser): 3 x 1.01 @ 30% via RecordPaymentModal, void all reverse -> exact 0.00 alloc & 0.00 commission', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'p1_rnd');
  const doctorId = seedDoctor(tenantId, 'p1_rnd', adminId);

  const setup = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const headers = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      };

      const polRes = await fetch(`${apiUrl}/accounting/doctor-policies`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          doctor_id: docId,
          model: 'earned_allocations',
          rate: '0.30',
          effective_from: '2026-01-01',
          policy_ref: 'e2e-rnd-v1',
        }),
      });
      const patRes = await fetch(`${apiUrl}/patients`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          name: 'P1 Rounding Browser Patient',
          phone: '01000009033',
          age: 41,
        }),
      });
      const patJson = await patRes.json();
      const patId = patJson?.data?.id as number;
      const txRes = await fetch(`${apiUrl}/treatments`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          patient_id: patId,
          doctor_id: docId,
          procedure: 'Implant',
          cost: 9000,
          discount: 0,
        }),
      });
      const txJson = await txRes.json();
      return {
        polOk: polRes.ok,
        patOk: patRes.ok,
        txOk: txRes.ok,
        patId,
        txId: txJson?.data?.id as number,
      };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(setup.polOk && setup.patOk && setup.txOk).toBeTruthy();

  // Record 3 real UI payments of 1.01 via RecordPaymentModal on PaymentsPage.
  await page.goto(`/finance/cash-movements/payments?patient_id=${setup.patId}`);
  const payIds: number[] = [];
  for (let i = 0; i < 3; i += 1) {
    const patientsRespPromise = i === 0
      ? page.waitForResponse(
          (res) => res.url().includes('/api/v1/patients') && res.request().method() === 'GET' && res.ok(),
        )
      : null;
    await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
    if (patientsRespPromise) await patientsRespPromise;
    await expect(page.getByRole('dialog').getByRole('combobox')).toHaveValue(/P1 Rounding Browser Patient/, { timeout: 10000 });
    await page.locator('#finance-payment-amount').fill('1.01');
    const respPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
    );
    await page.locator('form button[type="submit"]').click();
    const resp = await respPromise;
    expect(resp.status()).toBeLessThan(300);
    const pid = (await resp.json())?.data?.id as number;
    expect(pid).toBeTruthy();
    payIds.push(pid);
    await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  }

  const readNet = () => {
    const alloc = JSON.parse(
      execSql(
        'SELECT COALESCE(SUM(amount), 0)::numeric(14,2)::text FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE',
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    const comm = JSON.parse(
      execSql(
        "SELECT COALESCE(SUM(delta_amount), 0)::numeric(14,2)::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted'",
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    return { alloc, comm };
  };

  expect(readNet()).toEqual({ alloc: '3.03', comm: '0.91' });

  // Void all 3 in reverse order via authenticated live v2 calls, verifying intermediate exact cents.
  const expectedSteps = [
    { alloc: '2.02', comm: '0.61' },
    { alloc: '1.01', comm: '0.30' },
    { alloc: '0.00', comm: '0.00' },
  ];
  for (let i = 0; i < 3; i += 1) {
    const pid = payIds[2 - i];
    const voidRes = await page.evaluate(
      async ({ apiUrl, payId, idx }) => {
        const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
        const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
        const res = await fetch(`${apiUrl}/payments/${payId}/void`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': `e2e-rnd-void-${payId}-${idx}-${Date.now()}`,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: JSON.stringify({ reason: 'rounding reversal check' }),
        });
        return { ok: res.ok, status: res.status, text: await res.text() };
      },
      { apiUrl: API_URL, payId: pid, idx: i },
    );
    expect(voidRes.ok, `void ${pid} failed ${voidRes.status}: ${voidRes.text}`).toBeTruthy();
    expect(readNet()).toEqual(expectedSteps[i]);
  }

  // Navigate to PatientAccountsPage, reload, and verify 9000 invoiced / 0 paid / 9000 remaining.
  await page.goto('/finance/patient-accounts');
  await page.reload();
  const row = page.locator('tr', { hasText: 'P1 Rounding Browser Patient' }).first();
  await expect(row).toBeVisible({ timeout: 10000 });
  const rowDigits = normalizeDigits(await row.innerText());
  expect(rowDigits).toContain('9000EGP0EGP9000EGP');

  // Independent authenticated API check of net commission postings = 0 cents with >= 6 ledger rows.
  const apiNet = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const res = await fetch(`${apiUrl}/accounting/commission-postings?doctor_id=${docId}`, {
        credentials: 'include',
      });
      const json = await res.json();
      const postings = json?.data?.postings ?? [];
      const sumCents = postings.reduce((acc: number, p: { delta_amount: string }) => {
        const raw = String(p.delta_amount).trim();
        const neg = raw.startsWith('-');
        const [whole, frac = ''] = (neg ? raw.slice(1) : raw).split('.');
        const cents = Number(whole) * 100 + Number(frac.padEnd(2, '0').slice(0, 2));
        return acc + (neg ? -cents : cents);
      }, 0);
      return { ok: res.ok, sumCents, count: postings.length };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(apiNet.ok).toBeTruthy();
  expect(apiNet.count).toBeGreaterThanOrEqual(6);
  expect(apiNet.sumCents).toBe(0);
});

test('R-010/R-011 (browser): model switch M3 30% -> M4 40% via RecordPaymentModal, FIFO void -> 300 -> 700 -> 400 -> 0', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'p1_msw');
  const doctorId = seedDoctor(tenantId, 'p1_msw', adminId);

  const setup = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const headers = {
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      };

      const polRes = await fetch(`${apiUrl}/accounting/doctor-policies`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          doctor_id: docId,
          model: 'earned_allocations',
          rate: '0.30',
          effective_from: '2026-01-01',
          policy_ref: 'e2e-ms-m3',
        }),
      });
      const patRes = await fetch(`${apiUrl}/patients`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          name: 'P1 Model Switch Browser Patient',
          phone: '01000009044',
          age: 44,
        }),
      });
      const patJson = await patRes.json();
      const patId = patJson?.data?.id as number;
      const txRes = await fetch(`${apiUrl}/treatments`, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({
          patient_id: patId,
          doctor_id: docId,
          lab_choice: 'in_clinic',
          procedure: 'Crown',
          cost: 9000,
          discount: 0,
        }),
      });
      const txJson = await txRes.json();
      return {
        polOk: polRes.ok,
        patOk: patRes.ok,
        txOk: txRes.ok,
        patId,
        txId: txJson?.data?.id as number,
      };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(setup.polOk && setup.patOk && setup.txOk).toBeTruthy();

  const readState = () => {
    const alloc = JSON.parse(
      execSql(
        'SELECT COALESCE(SUM(amount), 0)::numeric(14,2)::text FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE',
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    const comm = JSON.parse(
      execSql(
        "SELECT COALESCE(SUM(delta_amount), 0)::numeric(14,2)::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted'",
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    const m3 = JSON.parse(
      execSql(
        "SELECT COALESCE(SUM(delta_amount), 0)::numeric(14,2)::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted' AND model = 'earned_allocations'",
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    const m4 = JSON.parse(
      execSql(
        "SELECT COALESCE(SUM(delta_amount), 0)::numeric(14,2)::text FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s AND status = 'posted' AND model = 'earned_less_lab'",
        [tenantId, setup.txId],
        { url: APP_DB_URL, tenantId },
      ),
    )[0][0];
    return { alloc, comm, m3, m4 };
  };

  // Payment 1 (1000) under model 3 (earned_allocations @ 30%) via real RecordPaymentModal.
  await page.goto(`/finance/cash-movements/payments?patient_id=${setup.patId}`);
  const patientsRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patients') && res.request().method() === 'GET' && res.ok(),
  );
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await patientsRespPromise;
  await expect(page.getByRole('dialog').getByRole('combobox')).toHaveValue(/P1 Model Switch Browser Patient/, { timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('1000');
  const p1RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const p1Resp = await p1RespPromise;
  expect(p1Resp.status()).toBeLessThan(300);
  const p1Id = (await p1Resp.json())?.data?.id as number;
  expect(p1Id).toBeTruthy();
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  expect(readState()).toEqual({ alloc: '1000.00', comm: '300.00', m3: '300.00', m4: '0.00' });

  // Switch policy to model 4 (earned_less_lab @ 40%, zero lab cost) effective before today.
  const pol2Ok = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const res = await fetch(`${apiUrl}/accounting/doctor-policies`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
        },
        body: JSON.stringify({
          doctor_id: docId,
          model: 'earned_less_lab',
          rate: '0.40',
          effective_from: '2026-12-01',
          policy_ref: 'e2e-ms-m4',
        }),
      });
      return res.ok;
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(pol2Ok).toBeTruthy();

  // Payment 2 (1000) under model 4 via real RecordPaymentModal -> 700 cumulative (NOT 1100).
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await expect(page.getByRole('dialog').getByRole('combobox')).toHaveValue(/P1 Model Switch Browser Patient/, { timeout: 10000 });
  await page.locator('#finance-payment-amount').fill('1000');
  const p2RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const p2Resp = await p2RespPromise;
  expect(p2Resp.status()).toBeLessThan(300);
  const p2Id = (await p2Resp.json())?.data?.id as number;
  expect(p2Id).toBeTruthy();
  await expect(page.getByRole('dialog')).toHaveCount(0, { timeout: 10000 });
  expect(readState()).toEqual({ alloc: '2000.00', comm: '700.00', m3: '300.00', m4: '400.00' });

  // Void FIFO (P1 then P2) via live authenticated v2 calls -> 400 -> 0 with exact model preservation.
  for (const [pid, expected] of [
    [p1Id, { alloc: '1000.00', comm: '400.00', m3: '0.00', m4: '400.00' }],
    [p2Id, { alloc: '0.00', comm: '0.00', m3: '0.00', m4: '0.00' }],
  ] as const) {
    const voidRes = await page.evaluate(
      async ({ apiUrl, payId }) => {
        const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
        const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
        const res = await fetch(`${apiUrl}/payments/${payId}/void`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': `e2e-msw-void-${payId}-${Date.now()}`,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: JSON.stringify({ reason: 'model switch void' }),
        });
        return { ok: res.ok, status: res.status, text: await res.text() };
      },
      { apiUrl: API_URL, payId: pid },
    );
    expect(voidRes.ok, `void ${pid} failed ${voidRes.status}: ${voidRes.text}`).toBeTruthy();
    expect(readState()).toEqual(expected);
  }

  // Navigate to PatientAccountsPage, reload, and verify 9000 invoiced / 0 paid / 9000 remaining.
  await page.goto('/finance/patient-accounts');
  await page.reload();
  const row = page.locator('tr', { hasText: 'P1 Model Switch Browser Patient' }).first();
  await expect(row).toBeVisible({ timeout: 10000 });
  const rowDigits = normalizeDigits(await row.innerText());
  expect(rowDigits).toContain('9000EGP0EGP9000EGP');

  // Independent authenticated API check: 4 postings across both models, exact 0 cents net.
  const apiCheck = await page.evaluate(
    async ({ apiUrl, docId }) => {
      const res = await fetch(`${apiUrl}/accounting/commission-postings?doctor_id=${docId}`, {
        credentials: 'include',
      });
      const json = await res.json();
      const postings = json?.data?.postings ?? [];
      const sumCents = postings.reduce((acc: number, p: { delta_amount: string }) => {
        const raw = String(p.delta_amount).trim();
        const neg = raw.startsWith('-');
        const [whole, frac = ''] = (neg ? raw.slice(1) : raw).split('.');
        const cents = Number(whole) * 100 + Number(frac.padEnd(2, '0').slice(0, 2));
        return acc + (neg ? -cents : cents);
      }, 0);
      const models = Array.from(new Set(postings.map((p: { model: string }) => p.model))).sort();
      return { ok: res.ok, count: postings.length, sumCents, models };
    },
    { apiUrl: API_URL, docId: doctorId },
  );
  expect(apiCheck.ok).toBeTruthy();
  expect(apiCheck.count).toBe(4);
  expect(apiCheck.sumCents).toBe(0);
  expect(apiCheck.models).toEqual(['earned_allocations', 'earned_less_lab']);
});
