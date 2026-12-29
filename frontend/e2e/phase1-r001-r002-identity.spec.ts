/**
 * Phase 1 R-001 / R-002 Identity Real-App E2E Tests.
 *
 * Runs against the actual built Dentix React app (frontend/dist) + live FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15. Zero mocks.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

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

function seedNormalizedPatient(
  tenantId: number,
  name: string,
  phone: string,
  clinicFileNumber: number | null,
): number {
  const script = `
import json, sys, psycopg2
from backend.utils.patient_search_normalization import normalize_patient_name_for_search, patient_phone_search_hash
url, tid, name, phone, file_raw = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
file_num = None if file_raw == "NULL" else int(file_raw)
norm_name = normalize_patient_name_for_search(name)
phone_hash = patient_phone_search_hash(phone)
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO patients (tenant_id, name, name_search_normalized, phone, phone_search_hash, clinic_file_number, is_deleted, version, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, FALSE, 1, NOW()) RETURNING id""",
            (tid, name, norm_name, phone, phone_hash, file_num),
        )
        print(json.dumps(cur.fetchone()[0]))
    conn.commit()
`;
  return JSON.parse(
    execFileSync(
      PY_BIN,
      [
        '-c',
        script,
        OWNER_DB_URL,
        String(tenantId),
        name,
        phone,
        clinicFileNumber === null ? 'NULL' : String(clinicFileNumber),
      ],
      { encoding: 'utf-8', cwd: REPO_ROOT },
    ).trim(),
  ) as number;
}

function seedBulkNormalizedPatients(
  tenantId: number,
  rows: Array<{ name: string; phone: string; clinicFileNumber: number | null }>,
): number[] {
  const script = `
import json, sys, psycopg2
from backend.utils.patient_search_normalization import normalize_patient_name_for_search, patient_phone_search_hash
url, tid = sys.argv[1], int(sys.argv[2])
rows = json.loads(sys.stdin.read())
ids = []
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        for r in rows:
            name = r["name"]
            phone = r["phone"]
            file_num = r["clinicFileNumber"]
            norm_name = normalize_patient_name_for_search(name)
            phone_hash = patient_phone_search_hash(phone)
            cur.execute(
                """INSERT INTO patients (tenant_id, name, name_search_normalized, phone, phone_search_hash, clinic_file_number, is_deleted, version, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, FALSE, 1, NOW()) RETURNING id""",
                (tid, name, norm_name, phone, phone_hash, file_num),
            )
            ids.append(cur.fetchone()[0])
    conn.commit()
print(json.dumps(ids))
`;
  return JSON.parse(
    execFileSync(PY_BIN, ['-c', script, OWNER_DB_URL, String(tenantId)], {
      input: JSON.stringify(rows),
      encoding: 'utf-8',
      cwd: REPO_ROOT,
      maxBuffer: 10 * 1024 * 1024,
    }).trim(),
  ) as number[];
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
  const normalized = String(value ?? '')
    .replace(/[٠-٩]/g, (d) => String('٠١٢٣٤٥٦٧٨٩'.indexOf(d)))
    .replace(/[۰-۹]/g, (d) => String('۰۱۲۳۴۵۶۷۸۹'.indexOf(d)));
  const cleaned = normalized.replace(/[^\d.-]/g, '');
  return Number(cleaned);
}

async function readPatientAccountAmounts(row: ReturnType<Page['locator']>): Promise<number[]> {
  const texts = await row.locator('td').allInnerTexts();
  return texts
    .filter((t) => /EGP|ج\.م/i.test(t))
    .map((t) => parseMoney(t));
}

async function registerAndLogin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-Id1!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `ID1 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000099',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const tenantRows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = tenantRows[0] as [number, number];
  execSql("UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0 WHERE id = %s", [tenantId]);

  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });

  return { tenantId, adminId };
}

test('R-002 (identity E2E): off-page Arabic single-digit file, unassigned pay/NULL guard, Arabic phone search, and invalid file_number error', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'id1_pa');

  const idFile5 = seedNormalizedPatient(tenantId, 'Zeta Single File 5', '01044440005', 5);
  const idUnassigned = seedNormalizedPatient(tenantId, 'Zeta Unassigned Patient', '01044440099', null);
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 300, 0, NOW(), FALSE),
            (%s, %s, %s, 'Filling', 500, 0, NOW(), FALSE)`,
    [tenantId, idFile5, adminId, tenantId, idUnassigned, adminId],
  );

  // Seed 22 earlier-sorting patients so both Zeta rows fall strictly off page 1 (limit=20).
  for (let i = 1; i <= 22; i += 1) {
    const pid = seedNormalizedPatient(
      tenantId,
      `Alpha Filler ${String(i).padStart(2, '0')}`,
      `01044441${String(i).padStart(3, '0')}`,
      500 + i,
    );
    execSql(
      `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
       VALUES (%s, %s, %s, 'Check', 100, 0, NOW(), FALSE)`,
      [tenantId, pid, adminId],
    );
  }

  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Alpha Filler 01').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Zeta Single File 5')).toHaveCount(0);

  // 1. Arabic single-digit file ٥ reaches off-page patient #5.
  const searchInput = page.locator('main input[type="search"], main input[type="text"]').first();
  const singleResPromise = page.waitForResponse((res) => res.url().includes('/api/v1/accounting/patients-report') && res.url().includes('file_number=5'));
  await searchInput.fill('٥');
  await singleResPromise;
  await expect(page.getByText('Zeta Single File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Alpha Filler 01')).toHaveCount(0);

  // 2. Arabic phone search stays on `search` param (never file_number) and finds unassigned patient.
  const phoneResPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && !res.url().includes('file_number='),
  );
  await searchInput.fill('٠١٠٤٤٤٤٠٠٩٩');
  const phoneRes = await phoneResPromise;
  expect(phoneRes.url()).toContain('search=');
  const unassignedRow = page.locator('tr', { hasText: 'Zeta Unassigned Patient' }).first();
  await expect(unassignedRow).toBeVisible({ timeout: 10000 });
  await expect(unassignedRow).toContainText(/غير مخصص|Unassigned/i);
  await expect(unassignedRow).not.toContainText(`#${idUnassigned}`);

  // 3. Pay unassigned patient 50 via real RecordPaymentModal -> sends expected_clinic_file_number='unassigned'.
  await unassignedRow.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).click();
  await page.locator('#finance-payment-amount').fill('50');
  let capturedBody: Record<string, unknown> | null = null;
  const payPostPromise = page.waitForResponse((res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST');
  await page.locator('form button[type="submit"]').click();
  const payRes = await payPostPromise;
  capturedBody = payRes.request().postDataJSON() as Record<string, unknown>;
  expect(payRes.status(), await payRes.text()).toBeLessThan(300);
  expect(capturedBody?.patient_id).toBe(idUnassigned);
  expect(capturedBody?.expected_clinic_file_number).toBe('unassigned');

  const dbNull = JSON.parse(
    execSql('SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s', [tenantId, idUnassigned], { url: APP_DB_URL, tenantId }),
  );
  expect(dbNull).toEqual([[null]]);

  // 4. Invalid explicit file_number=abc shows error state (never silently broadens).
  const badPromise = page.waitForResponse((res) => res.url().includes('/api/v1/accounting/patients-report') && res.url().includes('file_number=abc'));
  await page.goto('/finance/patient-accounts?file_number=abc');
  const badRes = await badPromise;
  expect(badRes.status()).toBe(400);
  await expect(page.getByText('Alpha Filler 01')).toHaveCount(0);

  // 5. Internal PK passed as file_number for unassigned patient returns 0 rows.
  const pkFilePromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && res.url().includes(`file_number=${idUnassigned}`),
  );
  await page.goto(`/finance/patient-accounts?file_number=${idUnassigned}`);
  const pkFileRes = await pkFilePromise;
  expect(pkFileRes.status()).toBe(200);
  await expect(page.getByText('Zeta Unassigned Patient')).toHaveCount(0);
});

test('R-001 (identity E2E): PaymentsPage ?file_number=<patA> shows only colliding B and never pre-selects A in RecordPaymentModal', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'id1_pay');
  const patA = seedNormalizedPatient(tenantId, 'PayCollision Patient A', '01099000111', 111);
  const patB = seedNormalizedPatient(tenantId, 'PayCollision Patient B', '01099000222', patA);
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 111, NOW(), 1, FALSE),
            (%s, %s, %s, 222, NOW(), 2, FALSE)`,
    [tenantId, patA, adminId, tenantId, patB, adminId],
  );

  const listPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.url().includes(`file_number=${patA}`),
  );
  await page.goto(`/finance/payments?file_number=${patA}`);
  const listRes = await listPromise;
  expect(listRes.status()).toBe(200);

  await expect(page.getByText('PayCollision Patient B').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('PayCollision Patient A')).toHaveCount(0);

  // Clicking "Record payment" must NOT pre-select colliding Patient A (id === patA).
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  const combo = page.getByRole('dialog').getByRole('combobox').first();
  await expect(combo).toBeVisible({ timeout: 10000 });
  await expect(combo).toHaveValue('');
});

test('R-002 (identity E2E): PatientAccounts warm-cache SPA transition to explicit empty ?file_number= sends 400 and hides stale rows/actions', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'id2_pa_cache');

  const idFile5 = seedNormalizedPatient(tenantId, 'Zeta Single File 5', '01044440005', 5);
  const idUnassigned = seedNormalizedPatient(tenantId, 'Zeta Unassigned Patient', '01044440099', null);
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown', 300, 0, NOW(), FALSE),
            (%s, %s, %s, 'Filling', 500, 0, NOW(), FALSE)`,
    [tenantId, idFile5, adminId, tenantId, idUnassigned, adminId],
  );

  async function spaNavigate(query: string) {
    await page.evaluate((q) => {
      window.history.pushState({ ...history.state, key: Math.random().toString() }, '', `/finance/patient-accounts${q}`);
      window.dispatchEvent(new PopStateEvent('popstate', { state: history.state }));
    }, query);
  }

  // Warm unfiltered cache.
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Zeta Single File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Zeta Unassigned Patient').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByLabel('800 EGP')).toBeVisible({ timeout: 10000 });

  // Filter to ?file_number=5 within warm cache.
  const file5RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && res.url().includes('file_number=5'),
  );
  await spaNavigate('?file_number=5');
  const file5Resp = await file5RespPromise;
  expect(file5Resp.status()).toBe(200);
  await expect(page).toHaveURL(/file_number=5$/);
  await expect(page.getByText('Zeta Single File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Zeta Unassigned Patient')).toHaveCount(0);

  // Navigate to explicit empty ?file_number= without reload -> MUST hit server (400), never serve warm unfiltered rows.
  const emptyReqUrls: string[] = [];
  const onEmptyReq = (req: { url: () => string }) => {
    if (req.url().includes('/api/v1/accounting/patients-report')) emptyReqUrls.push(req.url());
  };
  page.on('request', onEmptyReq);
  const emptyRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && /[?&]file_number=(&|$)/.test(res.url()),
    { timeout: 10000 },
  );
  await spaNavigate('?file_number=');
  await expect(page).toHaveURL(/file_number=$/);
  const emptyResp = await emptyRespPromise;
  page.off('request', onEmptyReq);
  expect(emptyResp.status(), `Expected 400 for explicit empty file_number=, saw requests: ${JSON.stringify(emptyReqUrls)}`).toBe(400);

  await expect(page.getByText('Zeta Single File 5')).toHaveCount(0);
  await expect(page.getByText('Zeta Unassigned Patient')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /تسجيل دفعة|Record payment/i })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /تصدير النتائج المفلترة|Export/i })).toBeDisabled();
  await expect(page.getByLabel('0 EGP')).toBeVisible({ timeout: 10000 });

  // Clear filter cleanly -> both rows and 800 EGP restored.
  await spaNavigate('');
  await expect(page).toHaveURL(/\/finance\/patient-accounts$/);
  await expect(page.getByText('Zeta Single File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Zeta Unassigned Patient').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByLabel('800 EGP')).toBeVisible({ timeout: 10000 });
});

test('R-002 (identity E2E): PaymentsPage warm-cache SPA transition to explicit empty ?file_number= sends 400 and clearing restores rows', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 'id2_pay_cache');

  const pat5 = seedNormalizedPatient(tenantId, 'CachePay File 5', '01066660005', 5);
  const patUnass = seedNormalizedPatient(tenantId, 'CachePay Unassigned', '01066660099', null);
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 111, NOW(), 1, FALSE),
            (%s, %s, %s, 222, NOW(), 2, FALSE)`,
    [tenantId, pat5, adminId, tenantId, patUnass, adminId],
  );

  async function spaNavigate(query: string) {
    await page.evaluate((q) => {
      const basePath = window.location.pathname;
      window.history.pushState({ ...history.state, key: Math.random().toString() }, '', `${basePath}${q}`);
      window.dispatchEvent(new PopStateEvent('popstate', { state: history.state }));
    }, query);
  }

  // Warm unfiltered cache.
  await page.goto('/finance/payments');
  await expect(page.getByText('CachePay File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('CachePay Unassigned').first()).toBeVisible({ timeout: 10000 });

  // Filter to ?file_number=5 within warm cache.
  const file5RespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.url().includes('file_number=5'),
  );
  await spaNavigate('?file_number=5');
  const file5Resp = await file5RespPromise;
  expect(file5Resp.status()).toBe(200);
  await expect(page).toHaveURL(/file_number=5$/);
  await expect(page.getByText('CachePay File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('CachePay Unassigned')).toHaveCount(0);

  // Navigate to explicit empty ?file_number= without reload -> MUST hit server (400).
  const emptyRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && /[?&]file_number=(&|$)/.test(res.url()),
    { timeout: 10000 },
  );
  await spaNavigate('?file_number=');
  await expect(page).toHaveURL(/file_number=$/);
  const emptyResp = await emptyRespPromise;
  expect(emptyResp.status()).toBe(400);

  await expect(page.getByText('CachePay File 5')).toHaveCount(0);
  await expect(page.getByText('CachePay Unassigned')).toHaveCount(0);
  await expect(page.getByLabel('0 EGP')).toBeVisible({ timeout: 10000 });

  // Click Clear filter button -> clears file_number and restores both payments.
  await page.getByRole('button', { name: /مسح|Clear/i }).first().click();
  await expect(page).toHaveURL(/\/finance\/(?:cash-movements\/)?payments$/);
  await expect(page.getByText('CachePay File 5').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('CachePay Unassigned').first()).toBeVisible({ timeout: 10000 });
});

test('T-020 (identity E2E): 240 patients, 1-9, Arabic/Persian digits, delayed out-of-order real responses, stale selection, close retains, loading blocks payment', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 't020_search');

  const seedRows: Array<{ name: string; phone: string; clinicFileNumber: number | null }> = [];
  for (let d = 1; d <= 9; d += 1) {
    seedRows.push({
      name: `Old Record File ${d}`,
      phone: `0107700000${d}`,
      clinicFileNumber: d,
    });
  }
  seedRows.push({
    name: 'Old Record File 200',
    phone: '01077000200',
    clinicFileNumber: 200,
  });
  for (let f = 10; f <= 240; f += 1) {
    if (f === 200) continue;
    seedRows.push({
      name: `Filler Patient ${f}`,
      phone: `01077100${String(f).padStart(3, '0')}`,
      clinicFileNumber: f,
    });
  }
  expect(seedRows).toHaveLength(240);

  const seededIds = seedBulkNormalizedPatients(tenantId, seedRows);
  expect(seededIds).toHaveLength(240);
  const oldIds = seededIds.slice(0, 10);
  const pid3 = seededIds[2];
  const pid200 = seededIds[9];

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown 3', 500, 0, NOW(), FALSE),
            (%s, %s, %s, 'Crown 200', 500, 0, NOW(), FALSE)`,
    [tenantId, pid3, adminId, tenantId, pid200, adminId],
  );

  const dbCount = JSON.parse(
    execSql('SELECT COUNT(*) FROM patients WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  )[0][0] as number;
  expect(dbCount).toBe(240);

  await page.goto('/finance/payments');

  // Verify all 10 old targets (1..9 and 200) are strictly off page 1 of GET /api/v1/patients?limit=100.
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
  for (const oldId of oldIds) {
    expect(page1Check.ids).not.toContain(oldId);
  }

  // 1. Full 1-9 single-digit search against real finance-lookup.
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  let dialog = page.getByRole('dialog');
  let combo = dialog.getByRole('combobox').first();
  await expect(combo).toBeVisible({ timeout: 10000 });

  for (let d = 1; d <= 9; d += 1) {
    const respPromise = page.waitForResponse((res) => {
      if (!res.url().includes('/api/v1/patients/finance-lookup')) return false;
      return new URL(res.url()).searchParams.get('q') === String(d) && res.status() === 200;
    });
    await combo.fill(String(d));
    await respPromise;
    const targetOpt = dialog.getByRole('option', { name: new RegExp(`Old Record File ${d}\\b`) }).first();
    await expect(targetOpt).toBeVisible({ timeout: 10000 });
    await expect(targetOpt).toContainText(`#${d}`);
  }

  // 2. Reload to clear TanStack Query's 15s search cache, then test delayed out-of-order real responses + loading blocks payment.
  await page.reload();
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  dialog = page.getByRole('dialog');
  combo = dialog.getByRole('combobox').first();
  const submitBtn = dialog.locator('form button[type="submit"]');
  await expect(combo).toBeVisible({ timeout: 10000 });
  await dialog.locator('#finance-payment-amount').fill('50');

  let resolveFirst200InFlight!: () => void;
  const first200InFlight = new Promise<void>((resolve) => {
    resolveFirst200InFlight = resolve;
  });
  let release200!: () => void;
  const release200Promise = new Promise<void>((resolve) => {
    release200 = resolve;
  });
  let held200 = false;

  await page.route('**/api/v1/patients/finance-lookup**', async (route) => {
    const q = new URL(route.request().url()).searchParams.get('q');
    if (q === '200' && !held200) {
      held200 = true;
      resolveFirst200InFlight();
      await release200Promise;
    }
    await route.continue();
  });

  try {
    await combo.fill('٢٠٠');
    await first200InFlight;

    // While delayed real q=200 request is in flight: resolving state is active and payment submit is blocked.
    await expect(dialog.locator('[data-resolving="true"]')).toBeVisible({ timeout: 10000 });
    await expect(submitBtn).toBeDisabled();

    // Issue newer query '3' while '200' is still held, wait for real '3' response, then release '200'.
    const resp3Promise = page.waitForResponse((res) => {
      if (!res.url().includes('/api/v1/patients/finance-lookup')) return false;
      return new URL(res.url()).searchParams.get('q') === '3' && res.status() === 200;
    });
    const resp200Promise = page.waitForResponse((res) => {
      if (!res.url().includes('/api/v1/patients/finance-lookup')) return false;
      return new URL(res.url()).searchParams.get('q') === '200' && res.status() === 200;
    });

    await combo.fill('3');
    await resp3Promise;
    const opt3 = dialog.getByRole('option', { name: /Old Record File 3\b/ }).first();
    await expect(opt3).toBeVisible({ timeout: 10000 });

    release200();
    await resp200Promise;

    // Older delayed response arriving AFTER newer query must not overwrite current options.
    await expect(opt3).toBeVisible({ timeout: 10000 });
    await expect(dialog.getByRole('option', { name: /Old Record File 200\b/ })).toHaveCount(0);
  } finally {
    release200();
    await page.unroute('**/api/v1/patients/finance-lookup**');
  }

  // 3. Old record selectable + close retains selection + editing clears stale target.
  await dialog.getByRole('option', { name: /Old Record File 3\b/ }).first().click();
  await expect(combo).toHaveValue('Old Record File 3');
  await expect(submitBtn, 'T-020 payment enabled after selecting file 3').toBeEnabled();

  // Wait for selection to finish closing the previous options before reopening.
  await expect(dialog.getByRole("listbox", { includeHidden: true })).toHaveCount(0);
  // Close dropdown via blurring combobox (Headless UI v2 marks siblings inert while open; Escape dismisses Radix DentixDialog) -> retains selection.
  await combo.focus();
  await combo.press('ArrowDown');
  await expect(combo).toBeFocused();
  await expect(dialog.getByRole('listbox')).toBeVisible({ timeout: 10000 });
  await combo.blur();
  await expect(dialog.getByRole('listbox')).toBeHidden({ timeout: 10000 });
  await expect(dialog).toBeVisible();
  await expect(combo).toHaveValue('Old Record File 3');
  await expect(submitBtn, 'T-020 payment enabled after closing the picker for file 3').toBeEnabled();

  // Editing clears stale target immediately; closing without selecting keeps it cleared.
  await combo.click();
  await combo.fill('Old Record File 3 edited');
  await expect(submitBtn).toBeDisabled();
  await combo.blur();
  await expect(dialog.getByRole('listbox')).toBeHidden({ timeout: 10000 });
  await expect(submitBtn).toBeDisabled();
  await expect(combo).toHaveValue('');

  // 4. Reload to clear search cache, verify Persian digits ۲۰۰ reach real backend q=200 and pay old record #200.
  await page.reload();
  await page.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).first().click();
  dialog = page.getByRole('dialog');
  combo = dialog.getByRole('combobox').first();
  const finalSubmitBtn = dialog.locator('form button[type="submit"]');
  await expect(combo).toBeVisible({ timeout: 10000 });

  const persianRespPromise = page.waitForResponse((res) => {
    if (!res.url().includes('/api/v1/patients/finance-lookup')) return false;
    return new URL(res.url()).searchParams.get('q') === '200' && res.status() === 200;
  });
  await combo.fill('۲۰۰');
  await persianRespPromise;

  const opt200 = dialog.getByRole('option', { name: /Old Record File 200\b/ }).first();
  await expect(opt200).toBeVisible({ timeout: 10000 });
  await expect(opt200).toContainText('#200');
  await opt200.click();
  // Wait for the picker to commit its selection and release focus before editing the amount.
  await expect(combo, 'T-020 selected Persian search result').toHaveValue('Old Record File 200');
  await expect(dialog.getByRole('listbox', { includeHidden: true }), 'T-020 file 200 picker closed').toHaveCount(0);
  await expect(dialog.locator('[data-resolving]'), 'T-020 file 200 lookup settled').toHaveAttribute('data-resolving', 'false');

  await dialog.locator('#finance-payment-amount').fill('50');
  await expect(dialog.locator('#finance-payment-amount')).toHaveValue('50');
  await expect(combo, 'T-020 file 200 retained after entering amount').toHaveValue('Old Record File 200');
  await expect(finalSubmitBtn, 'T-020 payment enabled for file 200').toBeEnabled();

  const payPostPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await finalSubmitBtn.click();
  const payRes = await payPostPromise;
  expect(payRes.status(), await payRes.text()).toBeLessThan(300);
  const payBody = payRes.request().postDataJSON() as Record<string, unknown>;
  expect(payBody.patient_id).toBe(pid200);
  expect(payBody.expected_clinic_file_number).toBe(200);

  const dbPays = JSON.parse(
    execSql('SELECT patient_id, amount FROM payments WHERE tenant_id = %s', [tenantId], { url: APP_DB_URL, tenantId }),
  );
  expect(dbPays).toEqual([[pid200, '50.00']]);
});

test('T-021 (identity E2E): full file collision trail across accounts search, row plus, invoice, receipt search, and CSV with distinct receipt and payment IDs', async ({ page, request }) => {
  const { tenantId, adminId } = await registerAndLogin(page, request, 't021_trail');

  const patA = seedNormalizedPatient(tenantId, 'Collision Trail Patient A', '01088000198', 198);
  let fileA = 198;
  if (patA === 198) {
    fileA = 197;
    execSql('UPDATE patients SET clinic_file_number = %s WHERE id = %s AND tenant_id = %s', [fileA, patA, tenantId]);
  }
  const patB = seedNormalizedPatient(tenantId, 'Collision Trail Patient B', '01088000200', patA);
  const patC = seedNormalizedPatient(tenantId, 'Collision Trail Distractor C', '01088000300', patA + 500);
  const patUnassigned = seedNormalizedPatient(tenantId, 'Collision Trail Unassigned U', '01088000400', null);
  expect(patB).not.toBe(patA);
  expect(fileA).not.toBe(patA);

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown A', 500, 0, NOW(), FALSE),
            (%s, %s, %s, 'Crown B', 500, 0, NOW(), FALSE),
            (%s, %s, %s, 'Crown C', 500, 0, NOW(), FALSE)`,
    [tenantId, patA, adminId, tenantId, patB, adminId, tenantId, patC, adminId],
  );

  // Advance payments_id_seq and add a prior payment for C so B's payment gets receipt_number=11 and distinct payment.id >= 702.
  execSql("SELECT setval('payments_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM payments), 700), true)");
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 25, NOW(), 10, FALSE)`,
    [tenantId, patC, adminId],
  );

  // 1. Accounts search strictly resolves file_number=patA to Patient B (never A).
  await page.goto('/finance/patient-accounts');
  await expect(page.getByText('Collision Trail Patient A').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Collision Trail Patient B').first()).toBeVisible({ timeout: 10000 });

  const accountsSearch = page.locator('main input[type="search"], main input[type="text"]').first();
  const reportRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && res.url().includes(`file_number=${patA}`),
  );
  await accountsSearch.fill(String(patA));
  const reportResp = await reportRespPromise;
  expect(reportResp.status()).toBe(200);
  expect(reportResp.url()).not.toContain('patient_id=');

  const rowB = page.locator('tr', { hasText: 'Collision Trail Patient B' }).first();
  await expect(rowB).toBeVisible({ timeout: 10000 });
  await expect(rowB).toContainText(`#${patA}`);
  await expect(page.getByText('Collision Trail Patient A')).toHaveCount(0);

  // 2. Row plus (+) button opens RecordPaymentModal pre-bound to B and pays 50.
  await rowB.getByRole('button', { name: /تسجيل دفعة|Record payment/i }).click();
  const payDialog = page.getByRole('dialog');
  await expect(payDialog.getByRole('combobox').first()).toHaveValue('Collision Trail Patient B');
  await payDialog.locator('#finance-payment-amount').fill('50');

  const payPostPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await payDialog.locator('form button[type="submit"]').click();
  const payRes = await payPostPromise;
  const payText = await payRes.text();
  expect(payRes.status(), payText).toBeLessThan(300);

  const payReqBody = payRes.request().postDataJSON() as Record<string, unknown>;
  expect(payReqBody.patient_id).toBe(patB);
  expect(payReqBody.expected_clinic_file_number).toBe(patA);

  const payJson = JSON.parse(payText) as { data: { id: number; receipt_number: number } };
  const paymentId = Number(payJson.data.id);
  const receiptNumber = Number(payJson.data.receipt_number);
  expect(paymentId).toBeGreaterThan(0);
  expect(receiptNumber).toBeGreaterThan(0);
  expect(receiptNumber).not.toBe(paymentId);
  expect(paymentId).not.toBe(patA);
  expect(paymentId).not.toBe(patB);
  expect(receiptNumber).not.toBe(patA);
  expect(receiptNumber).not.toBe(patB);

  const dbPaysB = JSON.parse(
    execSql(
      'SELECT id, receipt_number, amount FROM payments WHERE tenant_id = %s AND patient_id = %s',
      [tenantId, patB],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(dbPaysB).toEqual([[paymentId, receiptNumber, '50.00']]);
  const dbPaysA = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM payments WHERE tenant_id = %s AND patient_id = %s',
      [tenantId, patA],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(dbPaysA).toEqual([[0]]);

  // 3. Real browser CSV download from filtered PatientAccountsPage.
  await expect(rowB).toBeVisible({ timeout: 10000 });
  await expect.poll(async () => readPatientAccountAmounts(rowB)).toEqual([500, 50, 450]);

  const exportBtn = page.getByRole('button', { name: /تصدير النتائج المفلترة|Export/i });
  await expect(exportBtn).toBeEnabled({ timeout: 10000 });
  const downloadPromise = page.waitForEvent('download');
  const csvRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/financials/reports/patient-accounts/export.csv'),
  );
  await exportBtn.click();
  const [download, csvResp] = await Promise.all([downloadPromise, csvRespPromise]);
  expect(csvResp.status()).toBe(200);
  expect(csvResp.url()).toContain(`file_number=${patA}`);
  expect(csvResp.url()).not.toContain('patient_id=');

  const downloadPath = await download.path();
  expect(downloadPath).toBeTruthy();
  const csvText = readFileSync(downloadPath!, 'utf-8');
  const csvRows = parseExportCsvRows(csvText);
  expect(csvRows).toHaveLength(1);
  const pick = (row: Record<string, string>, enKey: string, arKey: string) => row[enKey] ?? row[arKey] ?? '';
  expect(pick(csvRows[0], 'Patient', 'المريض')).toBe('Collision Trail Patient B');
  expect(pick(csvRows[0], 'File number', 'رقم الملف')).toBe(String(patA));
  expect(parseMoney(pick(csvRows[0], 'Invoiced in period', 'المحتسب في الفترة'))).toBe(500);
  expect(parseMoney(pick(csvRows[0], 'Paid in period', 'المدفوع في الفترة'))).toBe(50);
  expect(parseMoney(pick(csvRows[0], 'Period balance', 'رصيد الفترة'))).toBe(450);
  expect(parseMoney(pick(csvRows[0], 'Current outstanding', 'المديونية الحالية'))).toBe(450);
  expect(csvRows.filter((r) => pick(r, 'Patient', 'المريض') === 'Collision Trail Patient A')).toHaveLength(0);

  // 4. Unfiltered reload parity + Statement -> Patient Billing -> Printable Invoice.
  await page.goto('/finance/patient-accounts');
  await page.reload();
  const rowAAll = page.locator('tr', { hasText: 'Collision Trail Patient A' }).first();
  const rowBAll = page.locator('tr', { hasText: 'Collision Trail Patient B' }).first();
  await expect(rowAAll).toBeVisible({ timeout: 10000 });
  await expect(rowBAll).toBeVisible({ timeout: 10000 });
  await expect(rowAAll).toContainText(`#${fileA}`);
  await expect(rowBAll).toContainText(`#${patA}`);
  expect(await readPatientAccountAmounts(rowAAll)).toEqual([500, 0, 500]);
  expect(await readPatientAccountAmounts(rowBAll)).toEqual([500, 50, 450]);

  await rowBAll.getByRole('button', { name: 'Collision Trail Patient B' }).click();
  const statementPanel = page.getByTestId('patient-statement-panel');
  await expect(statementPanel).toBeVisible({ timeout: 10000 });
  await expect(statementPanel).toContainText(`#${patA}`);
  await expect(statementPanel).not.toContainText('Collision Trail Patient A');

  const fullRecordLink = statementPanel.locator(`a[href="/patients/${patB}"]`);
  await expect(fullRecordLink).toBeVisible({ timeout: 10000 });
  await page.goto(`/patients/${patB}?tab=billing`);
  await page.getByRole('tab', { name: /سجل المدفوعات|Payments Record/i }).click();
  await expect(page.getByText(`#${receiptNumber}`).first()).toBeVisible({ timeout: 10000 });

  const invoiceRespPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${patB}/invoice`) && res.status() === 200,
  );
  await page.getByRole('button', { name: /طباعة كشف حساب|Print Statement/i }).click();
  const invoiceResp = await invoiceRespPromise;
  await expect(page).toHaveURL(new RegExp(`/print/invoice/${patB}$`));

  const invoiceJson = (await invoiceResp.json()) as {
    data: {
      patient_id: number;
      patient_name: string;
      clinic_file_number: number | null;
      invoice_number: string;
      totals: { net_total: number; paid_total: number; remaining_total: number };
    };
  };
  expect(invoiceJson.data.patient_id).toBe(patB);
  expect(invoiceJson.data.patient_name).toBe('Collision Trail Patient B');
  expect(invoiceJson.data.clinic_file_number).toBe(patA);
  expect(invoiceJson.data.clinic_file_number).not.toBe(patB);
  expect(invoiceJson.data.invoice_number).toBe(`INV-${patA}`);
  expect(Number(invoiceJson.data.totals.net_total)).toBe(500);
  expect(Number(invoiceJson.data.totals.paid_total)).toBe(50);
  expect(Number(invoiceJson.data.totals.remaining_total)).toBe(450);

  await expect(page.getByText('Collision Trail Patient B').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText(`(#${patA})`).first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText(`(#${patB})`)).toHaveCount(0);
  await expect(page.getByText(`INV-${patA}`).first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('50.00').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('450.00').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText('Collision Trail Patient A')).toHaveCount(0);
  await expect(page.getByText(`INV-${patB}`)).toHaveCount(0);

  const invoiceA = await page.evaluate(
    async ({ apiUrl, idA }) => {
      const r = await fetch(`${apiUrl}/patients/${idA}/invoice`, { credentials: 'include' });
      return { status: r.status, body: await r.json() };
    },
    { apiUrl: API_URL, idA: patA },
  );
  expect(invoiceA.status).toBe(200);
  expect(invoiceA.body.data.patient_name).toBe('Collision Trail Patient A');
  expect(invoiceA.body.data.clinic_file_number).toBe(fileA);
  expect(invoiceA.body.data.invoice_number).toBe(`INV-${fileA}`);
  expect(Number(invoiceA.body.data.totals.paid_total)).toBe(0);
  expect(Number(invoiceA.body.data.totals.remaining_total)).toBe(500);

  // Unassigned file returns explicit null (never patient_id fallback) while keeping legacy invoice_number semantics.
  const invoiceUnassigned = await page.evaluate(
    async ({ apiUrl, idU }) => {
      const r = await fetch(`${apiUrl}/patients/${idU}/invoice`, { credentials: 'include' });
      return { status: r.status, body: await r.json() };
    },
    { apiUrl: API_URL, idU: patUnassigned },
  );
  expect(invoiceUnassigned.status).toBe(200);
  expect(invoiceUnassigned.body.data.patient_id).toBe(patUnassigned);
  expect(invoiceUnassigned.body.data.patient_name).toBe('Collision Trail Unassigned U');
  expect(Object.prototype.hasOwnProperty.call(invoiceUnassigned.body.data, 'clinic_file_number')).toBe(true);
  expect(invoiceUnassigned.body.data.clinic_file_number).toBeNull();
  expect(invoiceUnassigned.body.data.invoice_number).toBe(`INV-${patUnassigned}`);

  const unassignedInvoiceRespPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${patUnassigned}/invoice`) && res.status() === 200,
  );
  await page.goto(`/print/invoice/${patUnassigned}`);
  const unassignedInvoiceResp = await unassignedInvoiceRespPromise;
  const unassignedInvoiceJson = (await unassignedInvoiceResp.json()) as {
    data: { clinic_file_number: number | null; invoice_number: string };
  };
  expect(unassignedInvoiceJson.data.clinic_file_number).toBeNull();
  expect(unassignedInvoiceJson.data.invoice_number).toBe(`INV-${patUnassigned}`);
  await expect(page.getByText('Collision Trail Unassigned U').first()).toBeVisible({ timeout: 10000 });
  await expect(page.getByText(`(#${patUnassigned})`)).toHaveCount(0);
  await expect(page.getByText(`(#`)).toHaveCount(0);
  await expect(page.getByText(`INV-${patUnassigned}`).first()).toBeVisible({ timeout: 10000 });

  // 5. Receipt search on /finance/payments shows distinct receipt number and payment ID.
  await page.goto('/finance/payments');
  const paySearch = page.locator('main input[type="search"], main input[type="text"]').first();
  const paySearchRespPromise = page.waitForResponse((res) => {
    if (!res.url().includes('/api/v1/payments')) return false;
    return new URL(res.url()).searchParams.get('search') === String(receiptNumber) && res.status() === 200;
  });
  await paySearch.fill(String(receiptNumber));
  await paySearchRespPromise;

  const payTableRows = page.locator('tbody tr');
  await expect(payTableRows).toHaveCount(1, { timeout: 10000 });
  const matchedPayRow = payTableRows.first();
  await expect(matchedPayRow).toContainText(`#${receiptNumber}`);
  await expect(matchedPayRow).toContainText(`ID: ${paymentId}`);
  await expect(matchedPayRow).toContainText('Collision Trail Patient B');
  await expect(matchedPayRow).toContainText(String(patA));
  await expect(page.getByText('Collision Trail Patient A')).toHaveCount(0);
  await expect(page.getByText('Collision Trail Distractor C')).toHaveCount(0);

  await matchedPayRow.getByRole('button', { name: 'Collision Trail Patient B' }).click();
  const detailDrawer = page.getByRole('dialog');
  await expect(detailDrawer).toBeVisible({ timeout: 10000 });
  await expect(detailDrawer).toContainText(`#${receiptNumber}`);
  await expect(detailDrawer).toContainText('Collision Trail Patient B');
  await expect(detailDrawer).toContainText(String(patA));

  // Verify API filter separation between receipt_number, payment_id, and file_number.
  const apiChecks = await page.evaluate(
    async ({ apiUrl, recNum, payId, fileNumB }) => {
      const fetchRows = async (qs: string) => {
        const r = await fetch(`${apiUrl}/payments?${qs}`, { credentials: 'include' });
        const b = await r.json();
        return { status: r.status, rows: Array.isArray(b?.data) ? b.data : [] };
      };
      return {
        byReceipt: await fetchRows(`receipt_number=${recNum}`),
        byPaymentIdAsReceipt: await fetchRows(`receipt_number=${payId}`),
        byPaymentId: await fetchRows(`payment_id=${payId}`),
        byFileNumber: await fetchRows(`file_number=${fileNumB}`),
      };
    },
    { apiUrl: API_URL, recNum: receiptNumber, payId: paymentId, fileNumB: patA },
  );

  expect(apiChecks.byReceipt.status).toBe(200);
  expect(apiChecks.byReceipt.rows).toHaveLength(1);
  expect(apiChecks.byReceipt.rows[0].id).toBe(paymentId);
  expect(apiChecks.byReceipt.rows[0].receipt_number).toBe(receiptNumber);
  expect(apiChecks.byReceipt.rows[0].patient_id).toBe(patB);
  expect(apiChecks.byReceipt.rows[0].patient_clinic_file_number).toBe(patA);

  expect(apiChecks.byPaymentIdAsReceipt.status).toBe(200);
  expect(apiChecks.byPaymentIdAsReceipt.rows).toHaveLength(0);

  expect(apiChecks.byPaymentId.status).toBe(200);
  expect(apiChecks.byPaymentId.rows).toHaveLength(1);
  expect(apiChecks.byPaymentId.rows[0].id).toBe(paymentId);
  expect(apiChecks.byPaymentId.rows[0].receipt_number).toBe(receiptNumber);

  expect(apiChecks.byFileNumber.status).toBe(200);
  expect(apiChecks.byFileNumber.rows).toHaveLength(1);
  expect(apiChecks.byFileNumber.rows[0].patient_id).toBe(patB);
});
