/**
 * Phase 1 R-004 Discount & Refund Identity Real-App Browser E2E Test.
 *
 * UI Limitation Disclosure (separate R-003 slice, intentionally untouched here):
 * `PatientAccountAdjustmentModal.jsx` currently omits `expected_clinic_file_number`
 * when submitting discount/refund requests (and therefore stops at HTTP 426 in R-003).
 * This spec exercises real React app login, real `/finance/patient-accounts` rendering
 * and reload, live authenticated browser `fetch()` v2 server contract calls (zero mocks),
 * and independent restricted-role PostgreSQL 15 persistence verification.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';

function normalizeDigits(value: string): string {
  return value
    .replace(/[٠-٩]/g, (d) => String(d.charCodeAt(0) - 0x0660))
    .replace(/[۰-۹]/g, (d) => String(d.charCodeAt(0) - 0x06f0))
    .replace(/[,\u066c]/g, '');
}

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
  const password = 'Dentix-R004!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R004 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000094',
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

test('R-004 (browser E2E): discount/refund reject colliding, assigned/unassigned, and PK mismatches with 409 zero mutation; valid controls persist across reload', async ({
  page,
  request,
}) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r004_adj');

  const idA = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R004 Patient A', '01077770198', 198, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  // Colliding Patient B: clinic_file_number == Patient A internal PK
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'R004 Patient B Collide', '01077770200', %s, FALSE, 1, NOW())`,
    [tenantId, idA],
  );
  const idC = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R004 Patient C Unassigned', '01077770300', NULL, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  for (const [idx, pid] of [
    [1, idA],
    [2, idC],
  ] as Array<[number, number]>) {
    execSql(
      `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
       VALUES (%s, %s, %s, 'Crown', 1000.00, 0.00, NOW(), 'Completed', FALSE)`,
      [tenantId, pid, adminId],
    );
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
       VALUES (%s, %s, %s, 500.00, NOW(), 'cash', %s, FALSE)`,
      [tenantId, pid, adminId, idx],
    );
  }

  await page.goto('/finance/patient-accounts');
  const rowA = page.locator('tr', { hasText: 'R004 Patient A' }).first();
  const rowC = page.locator('tr', { hasText: 'R004 Patient C Unassigned' }).first();
  await expect(rowA).toBeVisible({ timeout: 10000 });
  await expect(rowC).toBeVisible({ timeout: 10000 });
  expect(normalizeDigits(await rowA.innerText())).toContain('1000');
  expect(normalizeDigits(await rowA.innerText())).toContain('500');
  expect(normalizeDigits(await rowC.innerText())).toContain('1000');
  expect(normalizeDigits(await rowC.innerText())).toContain('500');

  const mismatchRun = await page.evaluate(
    async ({ apiUrl, patA, patC }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const cases = [
        { label: 'discount_a_collide_pk', endpoint: 'discount', patient_id: patA, expected_clinic_file_number: patA, amount: 100 },
        { label: 'refund_a_collide_pk', endpoint: 'refund', patient_id: patA, expected_clinic_file_number: patA, amount: 50 },
        { label: 'discount_a_as_unassigned', endpoint: 'discount', patient_id: patA, expected_clinic_file_number: 'unassigned', amount: 100 },
        { label: 'refund_a_as_unassigned', endpoint: 'refund', patient_id: patA, expected_clinic_file_number: 'unassigned', amount: 50 },
        { label: 'discount_c_pk_fallback', endpoint: 'discount', patient_id: patC, expected_clinic_file_number: patC, amount: 100 },
        { label: 'refund_c_pk_fallback', endpoint: 'refund', patient_id: patC, expected_clinic_file_number: patC, amount: 50 },
      ];
      const results = [];
      const keys: string[] = [];
      for (let i = 0; i < cases.length; i += 1) {
        const c = cases[i];
        const key = `e2e-r004-bad-${i}-${Date.now()}`;
        keys.push(key);
        const res = await fetch(`${apiUrl}/patient-adjustments/${c.endpoint}`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': key,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: JSON.stringify({
            patient_id: c.patient_id,
            expected_clinic_file_number: c.expected_clinic_file_number,
            amount: c.amount,
          }),
        });
        const body = await res.json().catch(() => null);
        results.push({ label: c.label, status: res.status, detail: body?.detail ?? null });
      }
      return { results, keys };
    },
    { apiUrl: API_URL, patA: idA, patC: idC },
  );

  for (const r of mismatchRun.results) {
    expect(r.status, `${r.label}: ${JSON.stringify(r.detail)}`).toBe(409);
    expect(r.detail?.code, r.label).toBe('patient_identity_mismatch');
  }

  // Reload and assert unchanged UI balances & restricted-role DB state
  await page.reload();
  await expect(rowA).toBeVisible({ timeout: 10000 });
  await expect(rowC).toBeVisible({ timeout: 10000 });
  for (const row of [rowA, rowC]) {
    const digits = normalizeDigits(await row.innerText());
    expect(digits).toContain('1000');
    expect(digits).toContain('500');
  }

  const badAdjCount = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(badAdjCount).toEqual([[0]]);

  const badIntentCount = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)',
      [tenantId, mismatchRun.keys],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(badIntentCount).toEqual([[0]]);

  const badAuditCount = JSON.parse(
    execSql(
      "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient_account_adjustment'",
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(badAuditCount).toEqual([[0]]);

  const nullAfterBad = JSON.parse(
    execSql(
      'SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s',
      [tenantId, idC],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(nullAfterBad).toEqual([[null]]);

  // Valid v2 positive controls for both assigned (Arabic-Indic + int) and unassigned
  const validRun = await page.evaluate(
    async ({ apiUrl, patA, patC }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const cases = [
        { label: 'discount_a_ok', endpoint: 'discount', patient_id: patA, expected_clinic_file_number: '١٩٨', amount: 100 },
        { label: 'refund_a_ok', endpoint: 'refund', patient_id: patA, expected_clinic_file_number: 198, amount: 50 },
        { label: 'discount_c_ok', endpoint: 'discount', patient_id: patC, expected_clinic_file_number: 'unassigned', amount: 100 },
        { label: 'refund_c_ok', endpoint: 'refund', patient_id: patC, expected_clinic_file_number: 'unassigned', amount: 50 },
      ];
      const results = [];
      const keys: string[] = [];
      for (let i = 0; i < cases.length; i += 1) {
        const c = cases[i];
        const key = `e2e-r004-ok-${i}-${Date.now()}`;
        keys.push(key);
        const res = await fetch(`${apiUrl}/patient-adjustments/${c.endpoint}`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': key,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: JSON.stringify({
            patient_id: c.patient_id,
            expected_clinic_file_number: c.expected_clinic_file_number,
            amount: c.amount,
          }),
        });
        results.push({ label: c.label, status: res.status, text: await res.text() });
      }
      return { results, keys };
    },
    { apiUrl: API_URL, patA: idA, patC: idC },
  );

  for (const r of validRun.results) {
    expect(r.status, `${r.label}: ${r.text}`).toBe(200);
  }

  // Reload and assert exact updated balances (900 invoiced, 450 paid, 450 remaining) & persisted DB rows
  await page.reload();
  await expect(rowA).toBeVisible({ timeout: 10000 });
  await expect(rowC).toBeVisible({ timeout: 10000 });
  for (const row of [rowA, rowC]) {
    const digits = normalizeDigits(await row.innerText());
    expect(digits).toContain('900');
    expect(digits).toContain('450');
  }

  const finalAdjCount = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(finalAdjCount).toEqual([[4]]);

  const finalIntents = JSON.parse(
    execSql(
      'SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)',
      [tenantId, validRun.keys],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(finalIntents).toEqual([['completed'], ['completed'], ['completed'], ['completed']]);

  const nullAfterOk = JSON.parse(
    execSql(
      'SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s',
      [tenantId, idC],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(nullAfterOk).toEqual([[null]]);
});

test('R-004 (browser E2E): bool/float expected_clinic_file_number against file=1 returns 422 with zero persisted writes across reload; valid controls persist', async ({
  page,
  request,
}) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r004_bool');

  const idOne = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R004 File One Bool Guard', '01077770001', 1, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000.00, 0.00, NOW(), 'Completed', FALSE)`,
    [tenantId, idOne, adminId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
     VALUES (%s, %s, %s, 500.00, NOW(), 'cash', 1, FALSE)`,
    [tenantId, idOne, adminId],
  );

  await page.goto('/finance/patient-accounts');
  const row = page.locator('tr', { hasText: 'R004 File One Bool Guard' }).first();
  await expect(row).toBeVisible({ timeout: 10000 });
  expect(normalizeDigits(await row.innerText())).toContain('1000');
  expect(normalizeDigits(await row.innerText())).toContain('500');

  const badRun = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const cases = [
        { label: 'discount_true', endpoint: 'discount', expectedJson: 'true', amount: 100 },
        { label: 'discount_float_1_0', endpoint: 'discount', expectedJson: '1.0', amount: 100 },
        { label: 'discount_float_1_5', endpoint: 'discount', expectedJson: '1.5', amount: 100 },
        { label: 'refund_true', endpoint: 'refund', expectedJson: 'true', amount: 50 },
        { label: 'refund_float_1_0', endpoint: 'refund', expectedJson: '1.0', amount: 50 },
        { label: 'refund_float_1_5', endpoint: 'refund', expectedJson: '1.5', amount: 50 },
      ];
      const results = [];
      const keys: string[] = [];
      for (let i = 0; i < cases.length; i += 1) {
        const c = cases[i];
        const key = `e2e-r004-bool-bad-${i}-${Date.now()}`;
        keys.push(key);
        const rawBody = `{"patient_id":${patId},"expected_clinic_file_number":${c.expectedJson},"amount":${c.amount}}`;
        const res = await fetch(`${apiUrl}/patient-adjustments/${c.endpoint}`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': key,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: rawBody,
        });
        results.push({ label: c.label, status: res.status, text: await res.text() });
      }
      return { results, keys };
    },
    { apiUrl: API_URL, patId: idOne },
  );

  for (const r of badRun.results) {
    expect(r.status, `${r.label}: ${r.text}`).toBe(422);
  }

  await page.reload();
  await expect(row).toBeVisible({ timeout: 10000 });
  const digitsBeforeOk = normalizeDigits(await row.innerText());
  expect(digitsBeforeOk).toContain('1000');
  expect(digitsBeforeOk).toContain('500');

  expect(
    JSON.parse(
      execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], {
        url: APP_DB_URL,
        tenantId,
      }),
    ),
  ).toEqual([[0]]);
  expect(
    JSON.parse(
      execSql(
        'SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)',
        [tenantId, badRun.keys],
        { url: APP_DB_URL, tenantId },
      ),
    ),
  ).toEqual([[0]]);
  expect(
    JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient_account_adjustment'",
        [tenantId],
        { url: APP_DB_URL, tenantId },
      ),
    ),
  ).toEqual([[0]]);

  // Valid controls: integer 1 and Arabic-Indic '١'
  const okRun = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const cases = [
        { label: 'discount_int_1', endpoint: 'discount', expected: 1, amount: 100 },
        { label: 'refund_ar_1', endpoint: 'refund', expected: '١', amount: 50 },
      ];
      const results = [];
      const keys: string[] = [];
      for (let i = 0; i < cases.length; i += 1) {
        const c = cases[i];
        const key = `e2e-r004-bool-ok-${i}-${Date.now()}`;
        keys.push(key);
        const res = await fetch(`${apiUrl}/patient-adjustments/${c.endpoint}`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Client-Contract-Version': '2',
            'Idempotency-Key': key,
            ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
          },
          body: JSON.stringify({
            patient_id: patId,
            expected_clinic_file_number: c.expected,
            amount: c.amount,
          }),
        });
        results.push({ label: c.label, status: res.status, text: await res.text() });
      }
      return { results, keys };
    },
    { apiUrl: API_URL, patId: idOne },
  );

  for (const r of okRun.results) {
    expect(r.status, `${r.label}: ${r.text}`).toBe(200);
  }

  await page.reload();
  await expect(row).toBeVisible({ timeout: 10000 });
  const digitsAfterOk = normalizeDigits(await row.innerText());
  expect(digitsAfterOk).toContain('900');
  expect(digitsAfterOk).toContain('450');

  expect(
    JSON.parse(
      execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], {
        url: APP_DB_URL,
        tenantId,
      }),
    ),
  ).toEqual([[2]]);
  expect(
    JSON.parse(
      execSql(
        'SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)',
        [tenantId, okRun.keys],
        { url: APP_DB_URL, tenantId },
      ),
    ),
  ).toEqual([['completed'], ['completed']]);
});
