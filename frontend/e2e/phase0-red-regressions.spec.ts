/**
 * Phase 0.1 red-first real-application E2E regressions (Amendment 6).
 *
 * Runs against the ACTUAL built Dentix React app (frontend/dist) + ACTUAL
 * FastAPI backend (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15
 * with restricted NOBYPASSRLS / BYPASSRLS roles.
 *
 * ZERO synthetic HTML, ZERO mocked success responses, ZERO xfail/skip.
 * Failing assertions are intentional Phase 0.1 red-first evidence of
 * confirmed product defects awaiting Phases 1–4 remediation.
 */

import { test, expect, type Page, type APIRequestContext, type Response } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();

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

function readPatientHistoryRestricted(tenantId: number, patientId: number): string {
  const script = `
import sys, psycopg2
from backend.core.security import EncryptedString
url, tid, pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
        cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (tid,))
        cur.execute("SELECT medical_history FROM patients WHERE tenant_id = %s AND id = %s", (int(tid), pid))
        row = cur.fetchone()
    conn.rollback()
raw = row[0] if row else None
print(EncryptedString().process_result_value(raw, None) or "" if raw else "")
`;
  return execFileSync(PY_BIN, ['-c', script, APP_DB_URL, String(tenantId), String(patientId)], {
    encoding: 'utf-8',
    cwd: REPO_ROOT,
  }).trim();
}

function getClinicDateStr(timeZone = 'Africa/Cairo', dayOffset = 0): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.filter((p) => p.type !== 'literal').map((p) => [p.type, Number(p.value)]));
  const shifted = new Date(Date.UTC(map.year, map.month - 1, map.day + dayOffset));
  const y = shifted.getUTCFullYear();
  const m = String(shifted.getUTCMonth() + 1).padStart(2, '0');
  const d = String(shifted.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

async function registerAndLogin(
  page: Page,
  request: APIRequestContext,
  tag: string,
  { timezone = 'UTC' } = {},
) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-P01!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `P01 Clinic ${unique}`,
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
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = %s WHERE id = %s",
    [timezone, tenantId],
  );

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId, username, password };
}

function seedDoctor(tenantId: number, tag: string, passwordHashFromUserId: number): number {
  const uname = `doc_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  return JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee)
       SELECT %s, %s, %s, hashed_password, %s, 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 5000, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, `Dr ${tag}`, passwordHashFromUserId],
    ),
  )[0][0] as number;
}

function seedStaff(
  tenantId: number,
  tag: string,
  passwordHashFromUserId: number,
  role = 'receptionist',
): { id: number; username: string } {
  const uname = `rec_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee)
       SELECT %s, %s, %s, hashed_password, %s, %s, 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 5000, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, `Staff ${tag}`, role, passwordHashFromUserId],
    ),
  )[0][0] as number;
  return { id, username: uname };
}

function extractAppointmentIds(body: unknown): number[] {
  const rows = Array.isArray((body as { data?: unknown })?.data)
    ? (body as { data: Array<{ id?: number }> }).data
    : Array.isArray(body)
      ? (body as Array<{ id?: number }>)
      : [];
  return rows.map((r) => Number(r?.id)).filter((n) => Number.isFinite(n) && n > 0);
}

function parseCsvLine(line: string): string[] {
  const fields: string[] = [];
  let cur = '';
  let inQuotes = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuotes) {
      if (ch === '"' && line[i + 1] === '"') {
        cur += '"';
        i += 1;
      } else if (ch === '"') {
        inQuotes = false;
      } else {
        cur += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      fields.push(cur.trim());
      cur = '';
    } else {
      cur += ch;
    }
  }
  fields.push(cur.trim());
  return fields;
}

function parseExportCsvRows(csvText: string): Array<Record<string, string>> {
  const clean = csvText.replace(/^\uFEFF/, '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const rawLines = clean.split('\n').map((l) => l.trim());
  let headerIdx = -1;
  for (let i = 0; i < rawLines.length; i += 1) {
    if (rawLines[i] === '' && i + 1 < rawLines.length && rawLines[i + 1] !== '') {
      headerIdx = i + 1;
      break;
    }
  }
  if (headerIdx < 0) headerIdx = 0;
  const headers = parseCsvLine(rawLines[headerIdx] || '');
  const out: Array<Record<string, string>> = [];
  for (let i = headerIdx + 1; i < rawLines.length; i += 1) {
    if (!rawLines[i]) continue;
    const cols = parseCsvLine(rawLines[i]);
    const rec: Record<string, string> = {};
    for (let c = 0; c < headers.length; c += 1) {
      rec[headers[c]] = cols[c] ?? '';
    }
    out.push(rec);
  }
  return out;
}

function parseMoney(value: string): number {
  const normalized = String(value ?? '').replace(/[٠-٩]/g, (d) => String('٠١٢٣٤٥٦٧٨٩'.indexOf(d))).replace(/[۰-۹]/g, (d) => String('۰۱۲۳۴۵۶۷۸۹'.indexOf(d)));
  const cleaned = normalized.replace(/[^\d.-]/g, '');
  return Number(cleaned);
}

async function readPatientAccountAmounts(row: ReturnType<Page['locator']>): Promise<number[]> {
  const texts = await row.locator('td').allInnerTexts();
  return texts
    .filter((t) => /EGP|ج\.م/i.test(t))
    .map((t) => parseMoney(t));
}

// ---------------------------------------------------------------------------
// R-001: Exact id=200/file=198 vs id=202/file=200 collision + HTTP positive control
// ---------------------------------------------------------------------------
test('R-001 (browser): exact A(id=200,file=198) B(id=202,file=200) collision search, pay 50, reload persists A=500 B=450 across account/invoice/CSV', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r001');
  // Fresh isolated DB check: never collide or reset sequence backwards in a shared DB.
  const existing = JSON.parse(execSql('SELECT COUNT(*) FROM patients WHERE id IN (200, 202)'))[0][0] as number;
  expect(existing, 'Expected fresh isolated browser DB with patient IDs 200 and 202 unoccupied').toBe(0);

  const patA = JSON.parse(
    execSql(
      `INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (200, %s, 'Patient Collision A', '01000000198', 198, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const patB = JSON.parse(
    execSql(
      `INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (202, %s, 'Patient Collision B', '01000000200', 200, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql("SELECT setval('patients_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM patients), 202), true)");
  expect(patA).toBe(200);
  expect(patB).toBe(202);

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown A', 500, 0, NOW(), FALSE),
            (%s, %s, %s, 'Crown B', 500, 0, NOW(), FALSE)`,
    [tenantId, patA, adminId, tenantId, patB, adminId],
  );

  // Navigate to PatientAccounts and filter via FilterBar inside <main> (not the global header searchbox).
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Patient Collision A').first()).toBeVisible({ timeout: 10000 });
  const searchInput = page.locator('main input[type="search"], main input[type="text"]').first();
  const reportPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report'),
  );
  await searchInput.fill('200');
  const reportRes = await reportPromise;
  const reportUrl = reportRes.url();

  // Fail BEFORE paying if filter returned Patient A (id=200) instead of Patient B (file=200) so wrong patient is never paid.
  await expect(
    page.getByText('Patient Collision B').first(),
    `R-001 DEFECT: PatientAccounts filter URL ${reportUrl} did not match Patient Collision B (file=200, id=202)`,
  ).toBeVisible({ timeout: 10000 });
  await expect(
    page.getByText('Patient Collision A'),
    `R-001 DEFECT: PatientAccounts filter URL ${reportUrl} returned colliding Patient A (id=200, file=198)`,
  ).toHaveCount(0);

  // Pay 50 via real RecordPaymentModal.
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('50');
  const payPostPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const payRes = await payPostPromise;
  expect(payRes.status(), `Expected 200/201 for payment POST, got ${payRes.status()}`).toBeLessThan(300);

  // Reload and explicitly clear the persisted file_number URL filter before asserting BOTH rows A=500, B=450
  // in UI account rows (handles Arabic-Indic digits), DB (restricted role), invoices, and header-indexed parsed CSV.
  await page.reload();
  await page.goto('/finance/patient-accounts');
  const rowA = page.locator('tr', { hasText: 'Patient Collision A' }).first();
  const rowB = page.locator('tr', { hasText: 'Patient Collision B' }).first();
  await expect(rowA).toBeVisible({ timeout: 10000 });
  await expect(rowB).toBeVisible({ timeout: 10000 });
  expect(await readPatientAccountAmounts(rowA)).toEqual([500, 0, 500]);
  expect(await readPatientAccountAmounts(rowB)).toEqual([500, 50, 450]);

  const dbPays = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(dbPays).toEqual([[patB, '50.00']]);

  const invChecks = await page.evaluate(
    async ({ apiUrl, idA, idB }) => {
      const a = await fetch(`${apiUrl}/patients/${idA}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const b = await fetch(`${apiUrl}/patients/${idB}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const csvText = await fetch(`${apiUrl}/financials/reports/patient-accounts/export.csv?file_number=200&locale=en`, { credentials: 'include' }).then((r) => r.text());
      return {
        remA: Number(a?.data?.totals?.remaining_total),
        remB: Number(b?.data?.totals?.remaining_total),
        csvText,
      };
    },
    { apiUrl: API_URL, idA: patA, idB: patB },
  );
  expect(invChecks.remA).toBe(500);
  expect(invChecks.remB).toBe(450);
  const csvRows = parseExportCsvRows(invChecks.csvText);
  const csvRowsB = csvRows.filter((r) => r['Patient'] === 'Patient Collision B');
  const csvRowsA = csvRows.filter((r) => r['Patient'] === 'Patient Collision A');
  expect(csvRowsB).toHaveLength(1);
  expect(csvRowsA).toHaveLength(0);
  expect(parseMoney(csvRowsB[0]['Current outstanding'])).toBe(450);
  expect(parseMoney(csvRowsB[0]['Period balance'])).toBe(450);
  expect(parseMoney(csvRowsB[0]['Paid in period'])).toBe(50);
});

test('R-001b (browser): HTTP v2 positive control pays B=50 on generic collision, reload shows A=500 B=450 across account/invoice/parsed CSV', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r001ctrl');
  const patA = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Generic Collision A', '01000000291', 291, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const patB = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Generic Collision B', '01000000292', %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, patA],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown A', 500, 0, NOW(), FALSE),
            (%s, %s, %s, 'Crown B', 500, 0, NOW(), FALSE)`,
    [tenantId, patA, adminId, tenantId, patB, adminId],
  );

  // Navigate to app first so cookies/CSRF are live in the browser context.
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Generic Collision A').first()).toBeVisible({ timeout: 10000 });

  const payStatus = await page.evaluate(
    async ({ apiUrl, targetId, expectedFile }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const key = `e2e-r001b-${Date.now()}-${Math.floor(Math.random() * 999999)}`;
      const r = await fetch(`${apiUrl}/payments`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          'Idempotency-Key': key,
          ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
        },
        body: JSON.stringify({
          patient_id: targetId,
          expected_clinic_file_number: expectedFile,
          amount: 50,
        }),
      });
      return { status: r.status, body: await r.text() };
    },
    { apiUrl: API_URL, targetId: patB, expectedFile: patA },
  );
  expect(payStatus.status, `R-001b HTTP payment failed: ${payStatus.body}`).toBeLessThan(300);

  await page.reload();
  const rowA = page.locator('tr', { hasText: 'Generic Collision A' }).first();
  const rowB = page.locator('tr', { hasText: 'Generic Collision B' }).first();
  await expect(rowA).toBeVisible({ timeout: 10000 });
  await expect(rowB).toBeVisible({ timeout: 10000 });
  expect(await readPatientAccountAmounts(rowA)).toEqual([500, 0, 500]);
  expect(await readPatientAccountAmounts(rowB)).toEqual([500, 50, 450]);

  const dbPays = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(dbPays).toEqual([[patB, '50.00']]);

  const invChecks = await page.evaluate(
    async ({ apiUrl, idA, idB }) => {
      const a = await fetch(`${apiUrl}/patients/${idA}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const b = await fetch(`${apiUrl}/patients/${idB}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const csvText = await fetch(`${apiUrl}/financials/reports/patient-accounts/export.csv?file_number=${idA}&locale=en`, { credentials: 'include' }).then((r) => r.text());
      return {
        remA: Number(a?.data?.totals?.remaining_total),
        remB: Number(b?.data?.totals?.remaining_total),
        csvText,
      };
    },
    { apiUrl: API_URL, idA: patA, idB: patB },
  );
  expect(invChecks.remA).toBe(500);
  expect(invChecks.remB).toBe(450);

  const csvRows = parseExportCsvRows(invChecks.csvText);
  const csvRowsB = csvRows.filter((r) => r['Patient'] === 'Generic Collision B');
  const csvRowsA = csvRows.filter((r) => r['Patient'] === 'Generic Collision A');
  expect(csvRowsB).toHaveLength(1);
  expect(csvRowsA).toHaveLength(0);
  expect(parseMoney(csvRowsB[0]['Current outstanding'])).toBe(450);
  expect(parseMoney(csvRowsB[0]['Period balance'])).toBe(450);
  expect(parseMoney(csvRowsB[0]['Paid in period'])).toBe(50);
});

// ---------------------------------------------------------------------------
// R-002: Arabic digits, Persian digits, single-digit/off-page/similar/unassigned
// ---------------------------------------------------------------------------
test('R-002 (browser): Arabic digits ٢٠٠ filter PatientAccounts strictly (distractor keeps balance 300)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r002ar');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Arabic File Target', '01000002000', 200, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const otherPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Distractor Patient 201', '01000002001', 201, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 400, 0, NOW(), FALSE),
            (%s, %s, %s, 'Scaling', 300, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId, tenantId, otherPid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Arabic File Target').first()).toBeVisible({ timeout: 10000 });
  const searchInput = page.locator('main input[type="search"], main input[type="text"]').first();
  const reportPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report'),
  );
  await searchInput.fill('٢٠٠');
  await reportPromise;

  await expect(page.getByText('Arabic File Target').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Distractor Patient 201')).toHaveCount(0);
});

test('R-002 (browser): Persian digits ۲۰۰ filter PatientAccounts strictly', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r002fa');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Persian File Target', '01000002100', 200, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const otherPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Distractor Persian 201', '01000002101', 201, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 400, 0, NOW(), FALSE),
            (%s, %s, %s, 'Scaling', 300, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId, tenantId, otherPid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Persian File Target').first()).toBeVisible({ timeout: 10000 });
  const searchInput = page.locator('main input[type="search"], main input[type="text"]').first();
  const reportPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report'),
  );
  await searchInput.fill('۲۰۰');
  await reportPromise;

  await expect(page.getByText('Persian File Target').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Distractor Persian 201')).toHaveCount(0);
});

test('R-002 (browser): single-digit, off-page similar names, and unassigned file patients in PatientSelect', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r002ps');
  // Seed 110 patients with file=5 and file=NULL inserted FIRST so ORDER BY id DESC LIMIT 100
  // strictly excludes both from the initial fetched page of GET /api/v1/patients.
  const pid5 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Similar Name 5', '01022220005', 5, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const pidUnassigned = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Similar Name Unassigned', '01022220099', NULL, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     SELECT %s, 'Similar Name ' || (1000 + g), '0102223' || LPAD(g::text, 4, '0'), 1000 + g, FALSE, 1, NOW()
     FROM generate_series(1, 108) AS g`,
    [tenantId],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Check', 200, 0, NOW(), FALSE)`,
    [tenantId, pid5, adminId],
  );

  await page.goto('/finance/payments');
  // Confirm both target patients are strictly off-page from default GET /api/v1/patients?limit=100.
  const page1Check = await page.evaluate(
    async ({ apiUrl }) => {
      const r = await fetch(`${apiUrl}/patients?limit=100`, { credentials: 'include' });
      const body = await r.json();
      const rows = Array.isArray(body?.data) ? body.data : [];
      return { status: r.status, count: rows.length, ids: rows.map((x: { id: number }) => Number(x.id)) };
    },
    { apiUrl: API_URL },
  );
  expect(page1Check.status).toBe(200);
  expect(page1Check.count).toBe(100);
  expect(page1Check.ids).not.toContain(pid5);
  expect(page1Check.ids).not.toContain(pidUnassigned);

  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();

  // Exercise real PatientSelect search inside RecordPaymentModal (HeadlessUI combobox).
  const modalSearch = page.getByRole('dialog').getByRole('combobox').first();
  await modalSearch.fill('5');
  await expect(page.getByRole('dialog').getByRole('option', { name: /Similar Name 5/i }).first()).toBeVisible({ timeout: 10000 });

  await modalSearch.fill('Similar Name Unassigned');
  const unassignedOpt = page.getByRole('dialog').getByRole('option', { name: /Similar Name Unassigned/i }).first();
  await expect(unassignedOpt).toBeVisible({ timeout: 10000 });
  await expect(unassignedOpt).toContainText(/غير مخصص|Unassigned/i);

  // Confirm DB clinic_file_number remained NULL via restricted role read.
  const dbNull = JSON.parse(
    execSql(
      'SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s',
      [tenantId, pidUnassigned],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(dbNull).toEqual([[null]]);
});

// ---------------------------------------------------------------------------
// R-003: All 7 actual UI callers + RecordPaymentModal control (NEVER accept 426/500!)
// ---------------------------------------------------------------------------
test('R-003 (browser): PatientDetails PaymentModal succeeds (must NOT return 426)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_pm');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'PayModal Patient', '01000003001', 301, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByRole('button', { name: /دفعة|Payment/i }).first().click();
  await page.locator('input[type="number"]').first().fill('100');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.getByRole('button', { name: /حفظ|Save|إضافة|تسجيل/i }).last().click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT PaymentModal returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s AND amount = 100', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

test('R-003 (browser): PatientAccounts RecordPaymentModal succeeds (control)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_rpm');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'RPM Control Patient', '01000003002', 302, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('RPM Control Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('150');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status()).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM payments WHERE tenant_id = %s AND amount = 150', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

test('R-003 (browser): PatientAccountAdjustmentModal general discount succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_disc');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Adj Discount Patient', '01000003011', 311, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-general-discount').click();
  await page.getByRole('dialog').locator('input[type="number"]').first().fill('50');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/discount') && res.request().method() === 'POST',
  );
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT discount modal returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

test('R-003 (browser): PatientAccountAdjustmentModal refund succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_ref');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Adj Refund Patient', '01000003012', 312, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 500, NOW(), 1, FALSE)`,
    [tenantId, pid, adminId],
  );

  await page.goto(`/patients/${pid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-refund').click();
  await page.getByRole('dialog').locator('input[type="number"]').first().fill('50');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/refund') && res.request().method() === 'POST',
  );
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT refund modal returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

test('R-003 (browser): PatientAccountAdjustmentModal credit transfer succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_xfer');
  const srcPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Transfer Source', '01000003013', 313, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'Transfer Dest', '01000003014', 314, FALSE, 1, NOW())`,
    [tenantId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 500, NOW(), 1, FALSE)`,
    [tenantId, srcPid, adminId],
  );

  await page.goto(`/patients/${srcPid}?tab=billing`);
  await page.getByTestId('btn-account-adjustments-menu').click();
  await page.getByTestId('btn-credit-transfer').click();
  const dialog = page.getByRole('dialog');
  const combo = dialog.getByRole('combobox').first();
  await expect(combo).toBeVisible({ timeout: 10000 });
  const searchPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patients') && res.url().includes('Transfer') && res.request().method() === 'GET',
  );
  await combo.fill('Transfer Dest');
  await searchPromise;
  await dialog.getByRole('option', { name: /Transfer Dest/i }).first().click();
  await expect(dialog.getByRole('listbox')).toBeHidden({ timeout: 5000 });
  await expect(combo).toHaveValue('Transfer Dest');
  const amountInput = dialog.locator('input[type="number"]').first();
  await amountInput.click();
  await amountInput.fill('50');
  const submitBtn = dialog.locator('form button[type="submit"]');
  await expect(submitBtn).toBeEnabled({ timeout: 10000 });
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patient-adjustments/transfer') && res.request().method() === 'POST',
  );
  await submitBtn.click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT transfer modal returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(2);
});

test('R-003 (browser): PayrollPage SalaryPaymentDrawer create succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_salc');
  // Must use a role in PAYROLL_ELIGIBLE_ROLES (doctors are excluded from payroll).
  const staff = seedStaff(tenantId, 'SalCreate', adminId, 'receptionist');

  await page.goto('/finance/team/payroll');
  await expect(page.getByText(staff.username).first()).toBeVisible({ timeout: 15000 });
  const staffRow = page.locator('tr', { hasText: staff.username }).first();
  await staffRow.getByRole('button', { name: /صرف الراتب|Pay salary/i }).first().click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/salaries') && res.request().method() === 'POST',
  );
  // Submit button lives outside <form id="salary-payment-form"> and uses form="salary-payment-form".
  await dialog.locator('button[type="submit"][form="salary-payment-form"]').click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT salary create returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

test('R-003 (browser): PayrollPage reverse salary payment succeeds', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r003_salr');
  // Must use a role in PAYROLL_ELIGIBLE_ROLES (doctors are excluded from payroll).
  const staff = seedStaff(tenantId, 'SalRev', adminId, 'receptionist');
  const currentMonth = getClinicDateStr('UTC').slice(0, 7);
  const salId = JSON.parse(
    execSql(
      `INSERT INTO salary_payments (tenant_id, user_id, month, amount, allowances, bonuses, deductions, overtime, net_amount, payment_date, is_partial, days_worked, is_reversed)
       VALUES (%s, %s, %s, 500, 0, 0, 0, 0, 500, NOW(), FALSE, 30, FALSE) RETURNING id`,
      [tenantId, staff.id, currentMonth],
    ),
  )[0][0] as number;

  await page.goto('/finance/team/payroll');
  const revBtn = page.getByTestId(`reverse-salary-payment-${salId}`).locator('visible=true').first();
  await expect(revBtn).toBeVisible({ timeout: 15000 });
  await revBtn.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/accounting/salaries/${salId}/reverse`) && res.request().method() === 'POST',
  );
  await dialog.getByRole('button', { name: /تأكيد عكس الصرف|Confirm/i }).last().click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT salary reverse returned HTTP ${resp.status()}`).toBeLessThan(300);

  const rev = JSON.parse(
    execSql('SELECT is_reversed FROM salary_payments WHERE id = %s', [salId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(rev).toBe(true);
});

test('R-003 (browser): LabDetailsModal record lab payment succeeds', async ({ page, request }) => {
  const { tenantId } = await registerAndLogin(page, request, 'r003_labp');
  const labId = JSON.parse(
    execSql(
      `INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'R003 Test Lab', TRUE, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  await page.goto('/labs');
  await expect(page.getByText('R003 Test Lab').first()).toBeVisible({ timeout: 10000 });
  await page.getByText('R003 Test Lab').first().click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible({ timeout: 10000 });
  // ar/translation.json: labs.details.tabs.payments = "المعاملات المالية"
  await dialog.getByRole('button', { name: /المعاملات المالية|Payments/i }).first().click();
  await dialog.getByRole('button', { name: /إضافة دفعة|Add Payment/i }).first().click();
  await dialog.locator('#lab-payment-amount').fill('100');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/laboratories/${labId}/payments`) && res.request().method() === 'POST',
  );
  await dialog.locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status(), `R-003 DEFECT lab payment returned HTTP ${resp.status()}`).toBeLessThan(300);

  const cnt = JSON.parse(
    execSql('SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s AND amount = 100', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0];
  expect(cnt).toBe(1);
});

// ---------------------------------------------------------------------------
// R-005: Void from BOTH UIs (PaymentsPage & PatientBilling) preserves receipt & updates reports
// ---------------------------------------------------------------------------
test('R-005 (browser): PaymentsPage voids payment (must call POST /void, never hard DELETE)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r005_pp');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Void UI Payments', '01000005001', 501, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );
  const payId = JSON.parse(
    execSql(
      `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
       VALUES (%s, %s, %s, 400, NOW(), 7, FALSE) RETURNING id`,
      [tenantId, pid, adminId],
    ),
  )[0][0] as number;

  let hitMethod = '';
  let hitUrl = '';
  let hitStatus = 0;
  page.on('response', (res) => {
    if (res.url().includes(`/api/v1/payments/${payId}`)) {
      hitMethod = res.request().method();
      hitUrl = res.url();
      hitStatus = res.status();
    }
  });

  await page.goto('/finance/payments');
  await expect(page.getByText('Void UI Payments').first()).toBeVisible({ timeout: 10000 });
  await page.getByText('Void UI Payments').first().click();
  await page.getByRole('button', { name: /حذف سند التحصيل|إلغاء|Void|Delete/i }).first().click();
  await page.getByRole('alert').getByRole('button', { name: /حذف|تأكيد|Void|Delete/i }).first().click();
  await expect.poll(() => hitStatus, { timeout: 10000 }).toBeGreaterThan(0);

  expect(hitUrl, `R-005 DEFECT: PaymentsPage called ${hitMethod} ${hitUrl} (HTTP ${hitStatus}) instead of POST /void`).toContain('/void');
  expect(hitStatus).toBe(200);
  const row = JSON.parse(execSql('SELECT receipt_number, is_voided FROM payments WHERE id = %s', [payId], { url: APP_DB_URL, tenantId }))[0];
  expect(row).toEqual([7, true]);

  const totals = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const inv = await fetch(`${apiUrl}/patients/${patId}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const dash = await fetch(`${apiUrl}/stats/dashboard`, { credentials: 'include' }).then((r) => r.json());
      const comp = await fetch(`${apiUrl}/accounting/comprehensive-stats`, { credentials: 'include' }).then((r) => r.json());
      return {
        paid: Number(inv?.data?.totals?.paid_total),
        remaining: Number(inv?.data?.totals?.remaining_total),
        dashReceived: Number(dash?.data?.total_received),
        compCollected: Number(comp?.data?.income?.total_collected),
      };
    },
    { apiUrl: API_URL, patId: pid },
  );
  expect(totals).toEqual({ paid: 0, remaining: 1000, dashReceived: 0, compCollected: 0 });
});

test('R-005 (browser): PatientBilling voids payment (must call POST /void, never hard DELETE)', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r005_pb');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Void UI Billing', '01000005002', 502, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 1000, 0, NOW(), FALSE)`,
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
  page.on('response', (res) => {
    if (res.url().includes(`/api/v1/payments/${payId}`)) {
      hitMethod = res.request().method();
      hitUrl = res.url();
      hitStatus = res.status();
    }
  });

  await page.goto(`/patients/${pid}?tab=billing`);
  // TabGroup renders sub-tabs with role="tab" (ar: "سجل المدفوعات", en: "Payments Record").
  await page.getByRole('tab', { name: /سجل المدفوعات|Payments/i }).first().click();
  await expect(page.getByText('#8').first()).toBeVisible({ timeout: 10000 });
  await page.locator('tr', { hasText: '#8' }).locator('button').first().click();
  const confirmDialog = page.getByRole('dialog');
  await expect(confirmDialog).toBeVisible({ timeout: 10000 });
  await confirmDialog.getByRole('button', { name: /حذف|Delete|تأكيد|Confirm/i }).last().click();
  await expect.poll(() => hitStatus, { timeout: 10000 }).toBeGreaterThan(0);

  expect(hitUrl, `R-005 DEFECT: PatientBilling called ${hitMethod} ${hitUrl} (HTTP ${hitStatus}) instead of POST /void`).toContain('/void');
  expect(hitStatus).toBe(200);
  const row = JSON.parse(execSql('SELECT receipt_number, is_voided FROM payments WHERE id = %s', [payId], { url: APP_DB_URL, tenantId }))[0];
  expect(row).toEqual([8, true]);

  const totals = await page.evaluate(
    async ({ apiUrl, patId }) => {
      const inv = await fetch(`${apiUrl}/patients/${patId}/invoice`, { credentials: 'include' }).then((r) => r.json());
      const dash = await fetch(`${apiUrl}/stats/dashboard`, { credentials: 'include' }).then((r) => r.json());
      const comp = await fetch(`${apiUrl}/accounting/comprehensive-stats`, { credentials: 'include' }).then((r) => r.json());
      return {
        paid: Number(inv?.data?.totals?.paid_total),
        remaining: Number(inv?.data?.totals?.remaining_total),
        dashReceived: Number(dash?.data?.total_received),
        compCollected: Number(comp?.data?.income?.total_collected),
      };
    },
    { apiUrl: API_URL, patId: pid },
  );
  expect(totals).toEqual({ paid: 0, remaining: 1000, dashReceived: 0, compCollected: 0 });
});

// ---------------------------------------------------------------------------
// R-006: Fresh payment after restore_epoch advances to 1
// ---------------------------------------------------------------------------
test('R-006 (browser): fresh payment succeeds after tenant restore_epoch advances to 1', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r006');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'PostRestore Patient', '01000006001', 601, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Filling', 800, 0, NOW(), FALSE)`,
    [tenantId, pid, adminId],
  );
  execSql('UPDATE tenants SET restore_epoch = 1 WHERE id = %s', [tenantId]);

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('PostRestore Patient').first()).toBeVisible({ timeout: 10000 });
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  await page.locator('#finance-payment-amount').fill('100');
  const respPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await page.locator('form button[type="submit"]').click();
  const resp = await respPromise;
  expect(resp.status(), `R-006 DEFECT: post-restore payment returned HTTP ${resp.status()}`).toBeLessThan(300);
});

// ---------------------------------------------------------------------------
// R-009: Separate dirty-only payload test AND 409 conflict edit-retention test
// ---------------------------------------------------------------------------
test('R-009a (browser): EditPatientModal submits dirty-only fields when only phone is edited', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r009a');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at)
       VALUES (%s, 'DirtyOnly Modal Patient', '01000009011', 911, %s, '', FALSE, 1, NOW()) RETURNING id`,
      [tenantId, adminId],
    ),
  )[0][0] as number;

  // Seed encrypted allergy through the real API so uvicorn's key is used.
  const seedStatus = await page.evaluate(
    async ({ apiUrl, id }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const r = await fetch(`${apiUrl}/patients/${id}`, {
        method: 'PUT',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRF-Token': csrf } : {}) },
        body: JSON.stringify({ medical_history: 'Penicillin allergy', version: 1 }),
      });
      return r.status;
    },
    { apiUrl: API_URL, id: pid },
  );
  expect(seedStatus).toBe(200);

  await page.goto(`/patients/${pid}`);
  await expect(page.getByText('DirtyOnly Modal Patient').first()).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();
  const phoneInput = page.getByRole('dialog').locator('input[type="tel"]').first();
  await expect(phoneInput).toHaveValue('01000009011');
  await phoneInput.fill('01099991111');

  const putReqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/patients/${pid}`) && req.method() === 'PUT',
  );
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const putReq = await putReqPromise;
  const payload = putReq.postDataJSON() as Record<string, unknown>;

  expect(
    Object.prototype.hasOwnProperty.call(payload, 'medical_history'),
    `R-009a DEFECT: EditPatientModal included untouched medical_history in phone-only PUT payload (keys=${Object.keys(payload).sort().join(',')})`,
  ).toBe(false);
});

test('R-009b (browser): EditPatientModal retains dirty phone input on 409 conflict and preserves allergy', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r009b');
  const pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at)
       VALUES (%s, 'Conflict Modal Patient', '01000009001', 901, %s, '', FALSE, 1, NOW()) RETURNING id`,
      [tenantId, adminId],
    ),
  )[0][0] as number;

  await page.goto(`/patients/${pid}`);
  await expect(page.getByText('Conflict Modal Patient').first()).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();
  const phoneInput = page.getByRole('dialog').locator('input[type="tel"]').first();
  await expect(phoneInput).toHaveValue('01000009001');

  // Second concurrent update sets allergy and advances version to 2 while modal is open at version 1.
  const updRes = await page.evaluate(
    async ({ apiUrl, id }) => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : '';
      const r = await fetch(`${apiUrl}/patients/${id}`, {
        method: 'PUT',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRF-Token': csrf } : {}) },
        body: JSON.stringify({ medical_history: 'Penicillin allergy', version: 1 }),
      });
      return r.status;
    },
    { apiUrl: API_URL, id: pid },
  );
  expect(updRes).toBe(200);

  // User modifies phone and submits stale modal -> must get 409, show error feedback, keep modal open, and RETAIN typed phone!
  await phoneInput.fill('01099997777');
  const conflictPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await page.getByRole('dialog').locator('form button[type="submit"]').click();
  const conflictRes = await conflictPromise;
  expect(conflictRes.status()).toBe(409);
  await expect(page.getByRole('dialog')).toBeVisible({ timeout: 10000 });
  await expect(page.locator('[role="alert"], [role="status"], [data-sonner-toast]').first()).toBeVisible({ timeout: 10000 });
  await expect(phoneInput).toHaveValue('01099997777');

  // Verify allergy via BOTH authenticated API reread AND independent restricted typed DB read.
  const apiHist = await page.evaluate(
    async ({ apiUrl, id }) => {
      const r = await fetch(`${apiUrl}/patients/${id}`, { credentials: 'include' });
      const body = await r.json();
      return { status: r.status, medical_history: body?.data?.medical_history ?? body?.medical_history ?? '' };
    },
    { apiUrl: API_URL, id: pid },
  );
  expect(apiHist.status).toBe(200);
  expect(apiHist.medical_history).toBe('Penicillin allergy');
  expect(readPatientHistoryRestricted(tenantId, pid)).toBe('Penicillin allergy');
});

// ---------------------------------------------------------------------------
// R-015: Split Calendar & Dashboard, Cairo overnight 1x60m, distinct page-2 retry & deep link
// ---------------------------------------------------------------------------
function getUtcInstantForClinicWallClock(
  timeZone: string,
  dateStr: string,
  hour: number,
  minute: number,
  second: number,
): Date {
  const [y, m, d] = dateStr.split('-').map(Number);
  const targetUtcMs = Date.UTC(y, m - 1, d, hour, minute, second);
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  });
  let guess = targetUtcMs;
  for (let i = 0; i < 3; i += 1) {
    const parts = Object.fromEntries(
      fmt.formatToParts(new Date(guess)).filter((p) => p.type !== 'literal').map((p) => [p.type, Number(p.value)]),
    );
    const asUtcMs = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
    const diff = targetUtcMs - asUtcMs;
    if (diff === 0) break;
    guess += diff;
  }
  return new Date(guess);
}

function seedTodayAnd120Future(tenantId: number, adminId: number) {
  const cairoYesterday = getClinicDateStr('Africa/Cairo', -1);
  const cairoToday = getClinicDateStr('Africa/Cairo', 0);
  const cairoFuture = getClinicDateStr('Africa/Cairo', 30);
  const doc2 = seedDoctor(tenantId, 'R15D2', adminId);
  const doc3 = seedDoctor(tenantId, 'R15D3', adminId);
  const doctors = [adminId, doc2, doc3];

  // Seed 5 old patients created 180 days ago so they fall strictly past the
  // default GET /api/v1/patients LIMIT 100 (created_at DESC) page once 110+
  // newer patients exist.
  const todaySpecs: Array<{
    name: string;
    phone: string;
    fileNum: number;
    status: string;
    oldOffset: boolean;
  }> = [
    { name: 'OLD_OFFSET_PAT_1', phone: '01015000001', fileNum: 1, status: 'Waiting', oldOffset: true },
    { name: 'OLD_OFFSET_PAT_2', phone: '01015000002', fileNum: 2, status: 'Arrived', oldOffset: true },
    { name: 'OLD_OFFSET_PAT_3', phone: '01015000003', fileNum: 3, status: 'In-Chair', oldOffset: true },
    { name: 'OLD_OFFSET_PAT_4', phone: '01015000004', fileNum: 4, status: 'In Progress', oldOffset: true },
    { name: 'OLD_OFFSET_PAT_5', phone: '01015000005', fileNum: 5, status: 'Completed', oldOffset: true },
    { name: 'TODAY_PAT_6', phone: '01015000006', fileNum: 6, status: 'Waiting', oldOffset: false },
    { name: 'TODAY_PAT_7', phone: '01015000007', fileNum: 7, status: 'Completed', oldOffset: false },
    ...Array.from({ length: 8 }, (_, idx) => {
      const n = 8 + idx;
      return {
        name: `TODAY_PAT_${n}`,
        phone: `010150000${String(n).padStart(2, '0')}`,
        fileNum: n,
        status: 'Scheduled',
        oldOffset: false,
      };
    }),
  ];

  // Insert today's patients FIRST so the 5 old patients receive lower IDs,
  // then insert 110 newer distractor patients with higher IDs so the 5 old
  // patients fall strictly past the default GET /api/v1/patients LIMIT 100
  // (ORDER BY id DESC) page.
  const todayIds: number[] = [];
  const oldPatients: Array<{ id: number; name: string; status: string; apptId: number }> = [];
  for (let i = 1; i <= todaySpecs.length; i += 1) {
    const spec = todaySpecs[i - 1];
    const createdExpr = spec.oldOffset ? "NOW() - INTERVAL '180 days'" : 'NOW()';
    const pid = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, %s, %s, %s, FALSE, 1, ${createdExpr}) RETURNING id`,
        [tenantId, spec.name, spec.phone, spec.fileNum],
      ),
    )[0][0] as number;
    const doc = doctors[(i - 1) % doctors.length];
    const hourOffset = 8 + Math.floor((i - 1) / doctors.length);
    const ts = `${cairoToday} ${String(hourOffset).padStart(2, '0')}:00:00`;
    const aid = JSON.parse(
      execSql(
        `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
         VALUES (%s, %s, %s, %s::timestamp, 30, %s, %s, FALSE, 1)
         RETURNING id`,
        [tenantId, pid, doc, ts, spec.status, `TODAY_EXACT_${i}`],
      ),
    )[0][0] as number;
    todayIds.push(aid);
    if (spec.oldOffset) {
      oldPatients.push({ id: pid, name: spec.name, status: spec.status, apptId: aid });
    }
  }

  // Push the 5 old patients strictly past offset 100 (id DESC) with 110 higher-ID distractors.
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     SELECT %s, 'NEWER_DIST_PAT_' || g, '01015100' || lpad(g::text, 3, '0'), 100 + g, FALSE, 1, NOW()
     FROM generate_series(1, 110) AS g`,
    [tenantId],
  );

  // Seed stale prior-day Waiting and Arrived appointments that must be excluded from Today.
  const staleYesterdayPatientName = 'STALE_YESTERDAY_WAIT_PAT';
  const stalePid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, %s, '01015888888', 900, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, staleYesterdayPatientName],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     VALUES
       (%s, %s, %s, %s::timestamp, 30, 'Waiting', 'STALE_YESTERDAY_WAITING', FALSE, 1),
       (%s, %s, %s, %s::timestamp, 30, 'Arrived', 'STALE_YESTERDAY_ARRIVED', FALSE, 1)`,
    [
      tenantId, stalePid, adminId, `${cairoYesterday} 10:00:00`,
      tenantId, stalePid, doc2, `${cairoYesterday} 11:00:00`,
    ],
  );

  const futurePid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'FUTURE_ONLY_PAT', '01015999999', 999, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     SELECT %s, %s, (ARRAY[%s, %s, %s])[1 + (g %% 3)],
            (%s::date + make_interval(hours => 8 + (g / 3)::int, mins => (g %% 2) * 30))::timestamp,
            30, 'Scheduled', 'FUTURE_' || g, FALSE, 1
     FROM generate_series(1, 120) AS g`,
    [tenantId, futurePid, adminId, doc2, doc3, cairoFuture],
  );
  return {
    todayIds,
    oldPatients,
    staleYesterdayPatientName,
    expectedCounts: { total: 15, waiting: 3, inChair: 2, completed: 2 },
  };
}

test('R-015a1 (browser): Calendar loads all 15 exact today appointments, resolves >100 offset old-patient names, excludes stale Waiting, and groups status aliases', async ({ page, request }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('i18nextLng', 'en');
  });
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r015a1', { timezone: 'Africa/Cairo' });
  const { todayIds, oldPatients, expectedCounts } = seedTodayAnd120Future(tenantId, adminId);

  // Confirm old patients are genuinely omitted from the default first 100 patients page (>100 offset).
  const firstPagePatientIds = await page.evaluate(async (apiUrl) => {
    const res = await fetch(`${apiUrl}/patients`, { credentials: 'include' });
    const body = await res.json();
    const rows = Array.isArray(body?.data) ? body.data : Array.isArray(body) ? body : [];
    return rows.map((p: { id?: number }) => Number(p?.id));
  }, API_URL);
  expect(firstPagePatientIds.length).toBe(100);
  for (const oldPat of oldPatients) {
    expect(
      firstPagePatientIds.includes(oldPat.id),
      `Fixture check: ${oldPat.name} (id=${oldPat.id}) must sit past offset 100`,
    ).toBe(false);
  }

  const calLoadedIds = new Set<number>();
  const apptRespPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/appointments')
      && !res.url().includes('/summary')
      && res.request().method() === 'GET'
      && res.status() === 200,
  );
  page.on('response', async (res) => {
    if (
      res.url().includes('/api/v1/appointments')
      && !res.url().includes('/summary')
      && res.request().method() === 'GET'
      && res.status() === 200
    ) {
      try {
        for (const id of extractAppointmentIds(await res.json())) calLoadedIds.add(id);
      } catch {
        // ignore non-JSON
      }
    }
  });

  await page.goto('/appointments');
  const firstRes = await apptRespPromise;
  for (const id of extractAppointmentIds(await firstRes.json())) calLoadedIds.add(id);
  await expect(page.locator('.fc, [data-testid="appointments-incomplete-banner"]').first()).toBeVisible({ timeout: 15000 });

  const missingCal = todayIds.filter((id) => !calLoadedIds.has(id));
  expect(missingCal, `R-015a1 DEFECT (Calendar): missing today appointment IDs ${JSON.stringify(missingCal)}`).toEqual([]);

  // Today StatCards must exclude stale prior-day Waiting/Arrived and group aliases.
  const readStatCard = async (label: string) => {
    const card = page.locator('h3', { hasText: new RegExp(`^${label}$`) }).locator('..');
    await expect(card).toBeVisible({ timeout: 10000 });
    return (await card.locator('p').first().innerText()).trim();
  };
  expect(await readStatCard('Total Today')).toBe(String(expectedCounts.total));
  expect(await readStatCard('Waiting')).toBe(String(expectedCounts.waiting));
  expect(await readStatCard('In-Chair')).toBe(String(expectedCounts.inChair));
  expect(await readStatCard('Completed Today')).toBe(String(expectedCounts.completed));

  // Verify old-patient name resolves in Calendar view (including dayGrid "+more" popover if collapsed).
  const cairoToday = getClinicDateStr('Africa/Cairo', 0);
  const todayCell = page.locator(`.fc-daygrid-day[data-date="${cairoToday}"]`);
  await expect(todayCell).toBeVisible({ timeout: 10000 });
  const moreLink = todayCell.locator('.fc-daygrid-more-link');
  if (await moreLink.count()) {
    await moreLink.first().click();
    const popover = page.locator('.fc-popover');
    await expect(popover).toBeVisible({ timeout: 10000 });
    await expect(popover.getByText('OLD_OFFSET_PAT_1')).toBeVisible();
    await popover.locator('.fc-popover-close').click();
  } else {
    await expect(todayCell.getByText('OLD_OFFSET_PAT_1')).toBeVisible();
  }

  // Verify List view resolves >100 offset old-patient names (never "Unknown").
  await page.getByRole('button', { name: 'List View' }).click();
  const listSearch = page.getByPlaceholder('Search by patient name or notes...');
  await expect(listSearch).toBeVisible({ timeout: 10000 });
  for (const oldPat of oldPatients) {
    await listSearch.fill(oldPat.name);
    const matchingRow = page.locator('tbody tr', { hasText: oldPat.name }).first();
    await expect(matchingRow, `List view must resolve ${oldPat.name}`).toBeVisible({ timeout: 10000 });
    await expect(matchingRow).not.toContainText('Unknown');
  }
  await listSearch.fill('');

  // Verify Board view groups aliases (Arrived -> Waiting, In Progress -> In-Chair) AND resolves >100 offset names.
  await page.getByRole('button', { name: 'Board View' }).click();
  const waitingCol = page.locator('section', { has: page.locator('span', { hasText: /^Waiting$/ }) }).first();
  const inChairCol = page.locator('section', { has: page.locator('span', { hasText: /^In-Chair$/ }) }).first();
  const completedCol = page.locator('section', { has: page.locator('span', { hasText: /^Completed$/ }) }).first();
  await expect(waitingCol).toBeVisible({ timeout: 10000 });
  await expect(waitingCol.getByText('OLD_OFFSET_PAT_1'), 'Board Waiting column must resolve OLD_OFFSET_PAT_1').toBeVisible();
  await expect(waitingCol.getByText('OLD_OFFSET_PAT_2'), 'Board Waiting column must include Arrived alias OLD_OFFSET_PAT_2').toBeVisible();
  await expect(inChairCol.getByText('OLD_OFFSET_PAT_3'), 'Board In-Chair column must resolve OLD_OFFSET_PAT_3').toBeVisible();
  await expect(inChairCol.getByText('OLD_OFFSET_PAT_4'), 'Board In-Chair column must include In Progress alias OLD_OFFSET_PAT_4').toBeVisible();
  await expect(completedCol.getByText('OLD_OFFSET_PAT_5'), 'Board Completed column must resolve OLD_OFFSET_PAT_5').toBeVisible();
});

test('R-015a2 (browser): Dashboard loads all 15 exact today appointments, resolves >100 offset names, excludes stale Waiting, and groups status alias badges', async ({ page, request }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('i18nextLng', 'en');
  });
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r015a2', { timezone: 'Africa/Cairo' });
  const { todayIds, oldPatients, staleYesterdayPatientName } = seedTodayAnd120Future(tenantId, adminId);

  const dashLoadedIds = new Set<number>();
  const apptRespPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/appointments')
      && !res.url().includes('/summary')
      && res.request().method() === 'GET'
      && res.status() === 200,
  );
  const statsRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
  );
  page.on('response', async (res) => {
    if (
      res.url().includes('/api/v1/appointments')
      && !res.url().includes('/summary')
      && res.request().method() === 'GET'
      && res.status() === 200
    ) {
      try {
        for (const id of extractAppointmentIds(await res.json())) dashLoadedIds.add(id);
      } catch {
        // ignore
      }
    }
  });

  await page.goto('/dashboard');
  const [firstApptRes] = await Promise.all([apptRespPromise, statsRespPromise]);
  for (const id of extractAppointmentIds(await firstApptRes.json())) dashLoadedIds.add(id);
  await expect(page.getByTestId('dashboard-today-count')).toBeVisible({ timeout: 15000 });

  const missingDash = todayIds.filter((id) => !dashLoadedIds.has(id));
  expect(missingDash, `R-015a2 DEFECT (Dashboard): missing today appointment IDs ${JSON.stringify(missingDash)}`).toEqual([]);
  await expect(page.getByTestId('dashboard-today-count')).toContainText('15');

  const todayList = page.getByTestId('dashboard-today-list');
  await expect(todayList).not.toContainText(staleYesterdayPatientName);
  for (const oldPat of oldPatients) {
    await expect(todayList.getByText(oldPat.name), `Dashboard today list must resolve ${oldPat.name}`).toBeVisible();
  }

  // Status alias grouping in Dashboard Today badges:
  // Arrived -> Waiting, In Progress -> In-Chair.
  const arrivedRow = todayList.locator('button', { hasText: 'OLD_OFFSET_PAT_2' }).first();
  const inProgressRow = todayList.locator('button', { hasText: 'OLD_OFFSET_PAT_4' }).first();
  await expect(arrivedRow, 'Dashboard Arrived alias row must display Waiting badge').toContainText('Waiting');
  await expect(arrivedRow, 'Dashboard Arrived alias row must not fall back to Scheduled').not.toContainText('Scheduled');
  await expect(inProgressRow, 'Dashboard In Progress alias row must display In-Chair badge').toContainText('In-Chair');
  await expect(inProgressRow, 'Dashboard In Progress alias row must not fall back to Scheduled').not.toContainText('Scheduled');
});

test('R-015b (browser): single 60m overnight appointment (23:30-00:30 Africa/Cairo) overlaps both days, counted once, honors clinic timezone, and refreshes automatically at Cairo midnight', async ({ browser, request }) => {
  const cairoToday = getClinicDateStr('Africa/Cairo', 0);
  const cairoTomorrow = getClinicDateStr('Africa/Cairo', 1);
  const cairoDayAfter = getClinicDateStr('Africa/Cairo', 2);
  const beforeCairoMidnight = getUtcInstantForClinicWallClock('Africa/Cairo', cairoToday, 23, 59, 0);

  // Use a browser timezone strictly different from clinic timezone (Africa/Cairo).
  const context = await browser.newContext({ timezoneId: 'America/New_York' });
  const page = await context.newPage();
  try {
    await page.addInitScript(() => {
      window.localStorage.setItem('i18nextLng', 'en');
    });
    const viewerTz = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
    expect(viewerTz).toBe('America/New_York');

    const { tenantId, adminId } = await registerAndLogin(page, request, 'r015b', { timezone: 'Africa/Cairo' });
    const patId = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, 'Overnight Cairo 2330', '01015002330', 1, FALSE, 1, NOW()) RETURNING id`,
        [tenantId],
      ),
    )[0][0] as number;
    // Exactly ONE 60-minute appointment crossing Cairo midnight: 23:30 -> 00:30 next day.
    const apptId = JSON.parse(
      execSql(
        `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
         VALUES (%s, %s, %s, %s::timestamp, 60, 'Scheduled', 'OVERNIGHT_60M', FALSE, 1) RETURNING id`,
        [tenantId, patId, adminId, `${cairoToday} 23:30:00`],
      ),
    )[0][0] as number;

    // Isolate prior post-login document so its pre-seed /appointments GET cannot resolve apptRespPromise.
    await page.goto('about:blank');
    await page.clock.install({ time: beforeCairoMidnight });
    const apptRespPromise = page.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/appointments')
        && !res.url().includes('/summary')
        && res.request().method() === 'GET'
        && res.status() === 200,
    );
    await page.goto('/appointments');
    const apptRes = await apptRespPromise;
    const loadedIds = extractAppointmentIds(await apptRes.json());
    expect(loadedIds.filter((id) => id === apptId)).toHaveLength(1);

    // Backend overlap & deduplication checks across Cairo day boundaries (run before dayGrid cell assertions).
    const overlapCheck = await page.evaluate(
      async ({ apiUrl, today, tomorrow, dayAfter }) => {
        const rTomorrow = await fetch(
          `${apiUrl}/appointments?start_date=${tomorrow}&end_date=${dayAfter}&include_overlapping=true`,
          { credentials: 'include' },
        ).then((r) => r.json());
        const rBoth = await fetch(
          `${apiUrl}/appointments?start_date=${today}&end_date=${dayAfter}&include_overlapping=true`,
          { credentials: 'include' },
        ).then((r) => r.json());
        return {
          tomorrowIds: Array.isArray(rTomorrow?.data) ? rTomorrow.data.map((a: { id: number }) => a.id) : [],
          bothIds: Array.isArray(rBoth?.data) ? rBoth.data.map((a: { id: number }) => a.id) : [],
        };
      },
      { apiUrl: API_URL, today: cairoToday, tomorrow: cairoTomorrow, dayAfter: cairoDayAfter },
    );
    expect(overlapCheck.tomorrowIds).toEqual([apptId]);
    expect(overlapCheck.bothIds).toEqual([apptId]);

    // FullCalendar must show the overnight event in BOTH today and tomorrow day buckets.
    const todayCell = page.locator(`.fc-daygrid-day[data-date="${cairoToday}"]`);
    const tomorrowCell = page.locator(`.fc-daygrid-day[data-date="${cairoTomorrow}"]`);
    await expect(todayCell).toBeVisible({ timeout: 15000 });
    await expect(tomorrowCell).toBeVisible({ timeout: 15000 });
    await expect(todayCell.locator('.fc-event', { hasText: 'Overnight Cairo 2330' })).toHaveCount(1);
    await expect(
      tomorrowCell.locator('.fc-event', { hasText: 'Overnight Cairo 2330' }),
      'R-015b DEFECT: WeeklyCalendar.jsx omits nextDayThreshold="00:00:00", suppressing 23:30-00:30 spillover into tomorrow dayGridMonth cell',
    ).toHaveCount(1);

    // Before Cairo midnight: counted once on start date (cairoToday), highlighted as today.
    const totalTodayCard = page.locator('h3', { hasText: /^Total Today$/ }).locator('..');
    await expect(totalTodayCard.locator('p').first()).toHaveText('1');
    await expect(page.locator(`.fc-daygrid-day[data-date="${cairoToday}"].fc-day-today`)).toHaveCount(1);

    // Advance 62s across Cairo midnight while America/New_York is still on cairoToday.
    const midnightApptRefreshPromise = page.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/appointments')
        && !res.url().includes('/summary')
        && res.request().method() === 'GET'
        && res.status() === 200,
      { timeout: 10000 },
    );
    await page.clock.fastForward(62000);
    const datesAfterMidnight = await page.evaluate(() => {
      const fmt = (tz: string) => new Intl.DateTimeFormat('en-CA', {
        timeZone: tz,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).format(new Date());
      return { cairo: fmt('Africa/Cairo'), ny: fmt('America/New_York') };
    });
    expect(datesAfterMidnight.cairo).toBe(cairoTomorrow);
    expect(datesAfterMidnight.ny).toBe(cairoToday);

    await midnightApptRefreshPromise;
    await expect(totalTodayCard.locator('p').first()).toHaveText('0');
    await expect(page.locator(`.fc-daygrid-day[data-date="${cairoTomorrow}"].fc-day-today`)).toHaveCount(1);

    // Verify Dashboard also refreshes automatically at Cairo midnight without manual reload.
    const dashPage = await context.newPage();
    await dashPage.addInitScript(() => {
      window.localStorage.setItem('i18nextLng', 'en');
    });
    await dashPage.clock.install({ time: beforeCairoMidnight });
    const initStats = dashPage.waitForResponse(
      (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
    );
    const initAppts = dashPage.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/appointments')
        && !res.url().includes('/summary')
        && res.request().method() === 'GET'
        && res.status() === 200,
    );
    await dashPage.goto('/dashboard');
    await Promise.all([initStats, initAppts]);
    await expect(dashPage.getByTestId('dashboard-today-count')).toContainText('1');

    const midnightDashStats = dashPage.waitForResponse(
      (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
      { timeout: 10000 },
    );
    const midnightDashAppts = dashPage.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/appointments')
        && !res.url().includes('/summary')
        && res.request().method() === 'GET'
        && res.status() === 200,
      { timeout: 10000 },
    );
    await dashPage.clock.fastForward(62000);
    await Promise.all([midnightDashStats, midnightDashAppts]);
    await dashPage.close();
  } finally {
    await context.close();
  }
});

test('R-015c (browser): page-2 503 failure shows retryable banner and retry recovers page-2-only appointment PG_105', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r015c', { timezone: 'Africa/Cairo' });
  const cairoToday = getClinicDateStr('Africa/Cairo', 0);

  const p1Pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Page1 Distractor Pat', '01015009991', 1, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const p2Pid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Page2 Only Target PG_105', '01015009992', 2, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  // API default ordering is date_time DESC, id DESC:
  // Put 104 distractor rows on days +1..+104 (page 1 = days +104..+5), and target row at day +0 (strictly page 2!).
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     SELECT %s, %s, %s, (%s::date + make_interval(days => g, hours => 9))::timestamp, 30, 'Scheduled', 'PG1_' || g, FALSE, 1
     FROM generate_series(1, 104) AS g`,
    [tenantId, p1Pid, adminId, cairoToday],
  );
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     VALUES (%s, %s, %s, (%s::date + TIME '08:00')::timestamp, 30, 'Scheduled', 'PG_105', FALSE, 1)`,
    [tenantId, p2Pid, adminId, cairoToday],
  );

  let injectedFailure = false;
  let page1Done = false;
  const firstPagePromise = new Promise<void>((resolve) => {
    const check = (res: Response) => {
      const url = res.url();
      if (url.includes('/api/v1/appointments') && !url.includes('/summary') && res.request().method() === 'GET') {
        page1Done = true;
        page.off('response', check);
        resolve();
      }
    };
    page.on('response', check);
  });

  await page.route('**/api/v1/appointments**', async (route) => {
    const url = route.request().url();
    if (!injectedFailure && (url.includes('cursor=') || url.includes('skip=100'))) {
      injectedFailure = true;
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Transient page-2 error' }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto('/appointments?view=list');
  await firstPagePromise;
  expect(page1Done).toBe(true);
  await expect(page.locator('text=Page1 Distractor Pat >> visible=true').first()).toBeVisible({ timeout: 15000 });
  // Allow any immediate chained page-2 request to fire (if UI implements pagination).
  await page.waitForLoadState('networkidle');

  expect(injectedFailure, 'R-015c DEFECT: UI never requested page 2 of appointments (cursor/skip=100)').toBe(true);
  await expect(page.getByTestId('appointments-incomplete-banner')).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Page2 Only Target PG_105')).toHaveCount(0);

  const retryRespPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/appointments')
      && (res.url().includes('cursor=') || res.url().includes('skip=100'))
      && res.status() === 200,
  );
  await page.getByTestId('appointments-incomplete-banner').getByRole('button', { name: /إعادة المحاولة|Retry/i }).first().click();
  await retryRespPromise;
  await expect(page.getByText('Page2 Only Target PG_105').first()).toBeVisible({ timeout: 15000 });
});

test('R-015d (browser): deep link ?appointment=<todayId> opens exact appointment detail modal (DEEPLINK_MARKER) despite 120 future appointments of other patients', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r015d', { timezone: 'Africa/Cairo' });
  const cairoToday = getClinicDateStr('Africa/Cairo', 0);
  const cairoFuture = getClinicDateStr('Africa/Cairo', 30);

  const targetPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'DeepLink Unique Target', '01015008881', 1, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const distractorPid = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'Future Distractor Patient', '01015008882', 2, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  const targetApptId = JSON.parse(
    execSql(
      `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
       VALUES (%s, %s, %s, %s::timestamp, 30, 'Scheduled', 'DEEPLINK_MARKER', FALSE, 1) RETURNING id`,
      [tenantId, targetPid, adminId, `${cairoToday} 10:00:00`],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
     SELECT %s, %s, %s, (%s::date + make_interval(hours => 8 + (g / 2)::int, mins => (g %% 2) * 30))::timestamp, 30, 'Scheduled', 'FUTURE_' || g, FALSE, 1
     FROM generate_series(1, 120) AS g`,
    [tenantId, distractorPid, adminId, cairoFuture],
  );

  const apptRespPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/appointments')
      && !res.url().includes('/summary')
      && res.request().method() === 'GET',
  );
  await page.goto(`/appointments?appointment=${targetApptId}`);
  await apptRespPromise;

  // Must open the Edit Appointment modal bound to the EXACT target appointment (DEEPLINK_MARKER).
  const dialog = page.getByRole('dialog');
  await expect(dialog, 'R-015d DEFECT: deep link did not open appointment edit modal').toBeVisible({ timeout: 15000 });
  await expect(dialog.getByText('DeepLink Unique Target')).toBeVisible({ timeout: 10000 });
  await expect(dialog.locator('textarea').first()).toHaveValue('DEEPLINK_MARKER');
});
