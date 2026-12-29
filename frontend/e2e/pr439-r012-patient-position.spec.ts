/**
 * R012 Real-App E2E Regression Suite.
 *
 * Verifies exact patient account position balances (gross_receivables=1600,
 * patient_credit_liabilities=400, net_position=1200) against the REAL built
 * Dentix React app (frontend/dist) + live FastAPI + disposable PostgreSQL 15
 * with real login auth, warm-cache RBAC masking, doctor visibility scoping,
 * language formatting, and full page reload persistence.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';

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
      clinic_name: `R012 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000120',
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

function seedUser(
  tenantId: number,
  sourceUserId: number,
  role: 'receptionist' | 'doctor',
  tag: string,
  { canViewOtherDoctors = false } = {},
) {
  const username = `e2e_${role}_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (
          tenant_id, username, email, hashed_password, full_name, role,
          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
          can_view_other_doctors_history, is_active, is_deleted,
          commission_percent, fixed_salary, per_appointment_fee
       )
       SELECT %s, %s, %s, hashed_password, %s, %s, 0, FALSE, 'all_assigned', %s, TRUE, FALSE, 0, 0, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, username, `${username}@example.invalid`, `R012 ${role}`, role, canViewOtherDoctors, sourceUserId],
    ),
  )[0][0] as number;
  return { id, username };
}

function seedCanonicalR012Data(
  tenantId: number,
  { docAId, docBId }: { docAId?: number | null; docBId?: number | null } = {},
) {
  const p1 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
       VALUES (%s, 'Pos1', '01000012001', 1, %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, docAId ?? null],
    ),
  )[0][0] as number;
  const p2 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
       VALUES (%s, 'Pos2', '01000012002', 2, %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, docAId ?? null],
    ),
  )[0][0] as number;
  const p3 = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
       VALUES (%s, 'Pos3', '01000012003', 3, %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, docBId ?? null],
    ),
  )[0][0] as number;

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'T1', 1000.00, 0.00, NOW(), FALSE)`,
    [tenantId, p1, docAId ?? null],
  );
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'T3', 600.00, 0.00, NOW(), FALSE)`,
    [tenantId, p3, docBId ?? null],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 400.00, NOW(), 1, FALSE)`,
    [tenantId, p2, docAId ?? null],
  );
}

async function loginAndWaitForDashboard(page: Page, username: string, password: string, lang: 'en' | 'ar' = 'en') {
  await page.addInitScript((targetLang) => localStorage.setItem('i18nextLng', targetLang), lang);
  const statsPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET',
  );
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
  const statsRes = await statsPromise;
  expect(statsRes.status()).toBe(200);
  return (await statsRes.json()).data;
}

async function reloadAndCaptureDashboardStats(page: Page) {
  const statsPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET',
  );
  await page.reload();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
  const statsRes = await statsPromise;
  expect(statsRes.status()).toBe(200);
  return (await statsRes.json()).data;
}

test('R012 (real-app): admin sees 1600 / 400 / 1200 across login, reload, and Arabic switch', async ({ page, request }) => {
  const clinic = await seedClinicWithAdmin(request, 'r012_admin');
  seedCanonicalR012Data(clinic.tenantId);

  const initialData = await loginAndWaitForDashboard(page, clinic.username, clinic.password, 'en');
  expect(Number(initialData.outstanding)).toBe(1600);
  expect(Number(initialData.gross_receivables)).toBe(1600);
  expect(Number(initialData.patient_credit_liabilities)).toBe(400);
  expect(Number(initialData.net_position)).toBe(1200);

  const card = page.getByTestId('dashboard-patient-position-card');
  await expect(card).toBeVisible();
  await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,600');
  await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('400');
  await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText('1,200');

  const reloadedData = await reloadAndCaptureDashboardStats(page);
  expect(Number(reloadedData.gross_receivables)).toBe(1600);
  expect(Number(reloadedData.patient_credit_liabilities)).toBe(400);
  expect(Number(reloadedData.net_position)).toBe(1200);

  await expect(card).toBeVisible();
  await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,600');
  await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('400');
  await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText('1,200');

  await page.getByRole('button', { name: 'Language' }).click();
  await expect(page.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('١٬٦٠٠');
  await expect(page.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('٤٠٠');
  await expect(page.getByTestId('dashboard-patient-position-net-position')).toContainText('١٬٢٠٠');
});

test('R012 (real-app): warm cache masks receptionist and scopes restricted doctor across reload', async ({ browser, request }) => {
  const clinic = await seedClinicWithAdmin(request, 'r012_roles');
  const receptionist = seedUser(clinic.tenantId, clinic.adminId, 'receptionist', 'r1');
  const docA = seedUser(clinic.tenantId, clinic.adminId, 'doctor', 'da', { canViewOtherDoctors: false });
  const docB = seedUser(clinic.tenantId, clinic.adminId, 'doctor', 'db', { canViewOtherDoctors: false });
  seedCanonicalR012Data(clinic.tenantId, { docAId: docA.id, docBId: docB.id });

  // 1. Admin warms the dashboard cache.
  const adminCtx = await browser.newContext();
  try {
    const adminPage = await adminCtx.newPage();
    const adminStats = await loginAndWaitForDashboard(adminPage, clinic.username, clinic.password, 'en');
    expect(Number(adminStats.gross_receivables)).toBe(1600);
    expect(Number(adminStats.patient_credit_liabilities)).toBe(400);
    expect(Number(adminStats.net_position)).toBe(1200);
    await expect(adminPage.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,600');
  } finally {
    await adminCtx.close();
  }

  // 2. Receptionist hits warm cache -> all position metrics masked to 0 and card hidden across reload.
  const recCtx = await browser.newContext();
  try {
    const recPage = await recCtx.newPage();
    const recStats = await loginAndWaitForDashboard(recPage, receptionist.username, clinic.password, 'en');
    expect(Number(recStats.outstanding)).toBe(0);
    expect(Number(recStats.gross_receivables)).toBe(0);
    expect(Number(recStats.patient_credit_liabilities)).toBe(0);
    expect(Number(recStats.net_position)).toBe(0);
    await expect(recPage.getByTestId('dashboard-patient-position-card')).toHaveCount(0);

    const recReloadStats = await reloadAndCaptureDashboardStats(recPage);
    expect(Number(recReloadStats.gross_receivables)).toBe(0);
    expect(Number(recReloadStats.patient_credit_liabilities)).toBe(0);
    expect(Number(recReloadStats.net_position)).toBe(0);
    await expect(recPage.getByTestId('dashboard-patient-position-card')).toHaveCount(0);
  } finally {
    await recCtx.close();
  }

  // 3. Restricted Doctor A sees only assigned patients (P1=+1000, P2=-400 => 1000 / 400 / 600) across reload.
  const docCtx = await browser.newContext();
  try {
    const docPage = await docCtx.newPage();
    const docStats = await loginAndWaitForDashboard(docPage, docA.username, clinic.password, 'en');
    expect(Number(docStats.gross_receivables)).toBe(1000);
    expect(Number(docStats.patient_credit_liabilities)).toBe(400);
    expect(Number(docStats.net_position)).toBe(600);
    await expect(docPage.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,000');
    await expect(docPage.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('400');
    await expect(docPage.getByTestId('dashboard-patient-position-net-position')).toContainText('600');

    const docReloadStats = await reloadAndCaptureDashboardStats(docPage);
    expect(Number(docReloadStats.gross_receivables)).toBe(1000);
    expect(Number(docReloadStats.patient_credit_liabilities)).toBe(400);
    expect(Number(docReloadStats.net_position)).toBe(600);
    await expect(docPage.getByTestId('dashboard-patient-position-gross-receivables')).toContainText('1,000');
    await expect(docPage.getByTestId('dashboard-patient-position-credit-liabilities')).toContainText('400');
    await expect(docPage.getByTestId('dashboard-patient-position-net-position')).toContainText('600');
  } finally {
    await docCtx.close();
  }
});

function parseCsvRecords(rawCsv: string): string[][] {
  const text = rawCsv.replace(/^\uFEFF/, '');
  const records: string[][] = [];
  let row: string[] = [];
  let field = '';
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
      continue;
    }
    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(field);
      field = '';
    } else if (ch === '\r') {
      if (text[i + 1] === '\n') i += 1;
      row.push(field);
      records.push(row);
      row = [];
      field = '';
    } else if (ch === '\n') {
      row.push(field);
      records.push(row);
      row = [];
      field = '';
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    records.push(row);
  }
  return records;
}

function parseExportCsv(rawCsv: string): {
  metadata: Record<string, string>;
  headers: string[];
  rows: Record<string, string>[];
} {
  const records = parseCsvRecords(rawCsv);
  const metadata: Record<string, string> = {};
  let headerIdx = 0;

  for (let i = 0; i < records.length; i += 1) {
    const rec = records[i];
    if (!rec.length || rec.every((cell) => cell.trim() === '')) {
      headerIdx = i + 1;
      break;
    }
    if (rec.length >= 2) {
      metadata[rec[0].trim()] = rec[1].trim();
    }
  }

  const headers = (records[headerIdx] || []).map((h) => h.trim());
  const rows: Record<string, string>[] = [];
  for (let i = headerIdx + 1; i < records.length; i += 1) {
    const rec = records[i];
    if (!rec.length || rec.every((cell) => cell.trim() === '')) continue;
    const obj: Record<string, string> = {};
    for (let c = 0; c < headers.length; c += 1) {
      obj[headers[c]] = (rec[c] ?? '').trim();
    }
    rows.push(obj);
  }
  return { metadata, headers, rows };
}

test('R012 (real-app): React Patient Accounts CSV download exports 1600 / 400 / 1200 in EN and AR with no cross-tenant leak', async ({
  page,
  request,
}) => {
  const clinicA = await seedClinicWithAdmin(request, 'r012_csv_a');
  seedCanonicalR012Data(clinicA.tenantId);

  const clinicB = await seedClinicWithAdmin(request, 'r012_csv_b');
  const leakPatientId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'OtherTenantLeak', '01000099999', 1, FALSE, 1, NOW()) RETURNING id`,
      [clinicB.tenantId],
    ),
  )[0][0] as number;
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, NULL, 'LeakT', 8888.00, 0.00, NOW(), FALSE)`,
    [clinicB.tenantId, leakPatientId],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, NULL, 9999.00, NOW(), 1, FALSE)`,
    [clinicB.tenantId, leakPatientId],
  );

  await loginAndWaitForDashboard(page, clinicA.username, clinicA.password, 'en');

  const reportPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/accounting/patients-report') &&
      res.request().method() === 'GET' &&
      res.status() === 200,
    { timeout: 20000 },
  );
  await page.goto('/finance/patient-accounts');
  await reportPromise;

  for (const name of ['Pos1', 'Pos2', 'Pos3']) {
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible({ timeout: 15000 });
  }

  // English download via real React ExportCsvButton.
  const enExportBtn = page.getByRole('button', { name: 'Export Filtered Results' });
  await expect(enExportBtn).toBeEnabled({ timeout: 15000 });
  const enDownloadPromise = page.waitForEvent('download', { timeout: 25000 });
  await enExportBtn.click();
  const enDownload = await enDownloadPromise;
  expect(enDownload.suggestedFilename()).toBe('finance-patient-accounts.csv');
  const enPath = await enDownload.path();
  expect(enPath).toBeTruthy();
  const enRaw = fs.readFileSync(enPath!, 'utf-8');
  expect(enRaw).not.toContain('OtherTenantLeak');

  const enParsed = parseExportCsv(enRaw);
  expect(enParsed.headers).toContain('Current outstanding');
  expect(enParsed.headers).toContain('Current credit balance');
  expect(enParsed.headers).toContain('Current net position');
  expect(enParsed.metadata['Current total receivables']).toBe('1600.00');
  expect(enParsed.metadata['Current patient credit liabilities']).toBe('400.00');
  expect(enParsed.metadata['Current net patient position']).toBe('1200.00');
  expect(enParsed.rows).toHaveLength(3);

  const enByPatient = Object.fromEntries(enParsed.rows.map((r) => [r['Patient'], r]));
  expect(Object.keys(enByPatient).sort()).toEqual(['Pos1', 'Pos2', 'Pos3']);
  expect(enByPatient.Pos1['Current outstanding']).toBe('1000.00');
  expect(enByPatient.Pos1['Current credit balance']).toBe('0.00');
  expect(enByPatient.Pos1['Current net position']).toBe('1000.00');
  expect(enByPatient.Pos2['Current outstanding']).toBe('0.00');
  expect(enByPatient.Pos2['Current credit balance']).toBe('400.00');
  expect(enByPatient.Pos2['Current net position']).toBe('-400.00');
  expect(enByPatient.Pos3['Current outstanding']).toBe('600.00');
  expect(enByPatient.Pos3['Current credit balance']).toBe('0.00');
  expect(enByPatient.Pos3['Current net position']).toBe('600.00');

  expect(enParsed.rows.reduce((sum, r) => sum + Number(r['Current outstanding']), 0)).toBe(1600);
  expect(enParsed.rows.reduce((sum, r) => sum + Number(r['Current credit balance']), 0)).toBe(400);
  expect(enParsed.rows.reduce((sum, r) => sum + Number(r['Current net position']), 0)).toBe(1200);

  // Switch language to Arabic and download via the real React button.
  await page.getByRole('button', { name: 'Language' }).click();
  const arExportBtn = page.getByRole('button', { name: 'تصدير النتائج المفلترة' });
  await expect(arExportBtn).toBeVisible({ timeout: 15000 });
  await expect(arExportBtn).toBeEnabled({ timeout: 15000 });
  const arDownloadPromise = page.waitForEvent('download', { timeout: 25000 });
  await arExportBtn.click();
  const arDownload = await arDownloadPromise;
  expect(arDownload.suggestedFilename()).toBe('finance-patient-accounts.csv');
  const arPath = await arDownload.path();
  expect(arPath).toBeTruthy();
  const arRaw = fs.readFileSync(arPath!, 'utf-8');
  expect(arRaw).not.toContain('OtherTenantLeak');

  const arParsed = parseExportCsv(arRaw);
  expect(arParsed.headers).toContain('المديونية الحالية');
  expect(arParsed.headers).toContain('الرصيد الدائن الحالي');
  expect(arParsed.headers).toContain('صافي الموقف الحالي');
  expect(arParsed.metadata['إجمالي المديونية الحالية']).toBe('1600.00');
  expect(arParsed.metadata['التزامات الأرصدة الدائنة للمرضى']).toBe('400.00');
  expect(arParsed.metadata['صافي موقف المرضى الحالي']).toBe('1200.00');
  expect(arParsed.rows).toHaveLength(3);

  const arByPatient = Object.fromEntries(arParsed.rows.map((r) => [r['المريض'], r]));
  expect(Object.keys(arByPatient).sort()).toEqual(['Pos1', 'Pos2', 'Pos3']);
  expect(arByPatient.Pos1['المديونية الحالية']).toBe('1000.00');
  expect(arByPatient.Pos1['الرصيد الدائن الحالي']).toBe('0.00');
  expect(arByPatient.Pos1['صافي الموقف الحالي']).toBe('1000.00');
  expect(arByPatient.Pos2['المديونية الحالية']).toBe('0.00');
  expect(arByPatient.Pos2['الرصيد الدائن الحالي']).toBe('400.00');
  expect(arByPatient.Pos2['صافي الموقف الحالي']).toBe('-400.00');
  expect(arByPatient.Pos3['المديونية الحالية']).toBe('600.00');
  expect(arByPatient.Pos3['الرصيد الدائن الحالي']).toBe('0.00');
  expect(arByPatient.Pos3['صافي الموقف الحالي']).toBe('600.00');
});
