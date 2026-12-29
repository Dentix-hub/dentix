/**
 * PR-439 T-068 & T-071 Real-Application Browser Acceptance Suite.
 *
 * Test infrastructure ONLY — zero production edits, zero synthetic HTML,
 * zero API interception/mocking, zero direct DB writes replacing UI actions.
 *
 * Boots against the real built Dentix React app (frontend/dist), live FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1), and disposable PostgreSQL 15 via
 * `scripts/ops/run_real_app_e2e.py`.
 *
 * Covers:
 * - T-071 real equivalents of all 4 PR-22 workflows with full page reload:
 *   - PR22-01: Directory identity (#201 Patient Alpha)
 *   - PR22-02: v2 payment write (350 against 1000) with contract headers & 650 reload persistence
 *   - PR22-03: Exact clinic-day appointment (Crown Prep — Patient Alpha) & count 1
 *   - PR22-04: Compensation policy & authorized period lock close from real UI
 * - T-071 negative controls when PR439_T071_NEGATIVE_CONTROL=remove_seeded_target
 *   (or PR22_NEGATIVE_CONTROL=remove_seeded_target): runs the exact same assertions
 *   with the required target fixture omitted to prove each assertion detects absence.
 * - T-068 (positive runs only, kept separate from negative controls):
 *   - T068-01: Two tabs in same logged-in context (/finance/patient-accounts) —
 *     payment on Tab 1 must invalidate sibling background Tab 2 without manual sync.
 *   - T068-02: Two tabs in same logged-in context (/finance/patient-accounts +
 *     /patients/:id?tab=billing) — payment on Tab 1 must invalidate sibling Tab 2.
 *   - T068-03: Independent authenticated browser context (same tenant) supported
 *     focus/visibility refetch shows authoritative 650 balance + Tenant B isolation
 *     across UI and restricted NOBYPASSRLS PG15 queries.
 */

import { test, expect, chromium, type Browser, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();

const NEGATIVE_CONTROL =
  process.env.PR439_T071_NEGATIVE_CONTROL === 'remove_seeded_target' ||
  process.env.PR22_NEGATIVE_CONTROL === 'remove_seeded_target';

const TARGET_FILE_NUMBER = 201;
const TARGET_PATIENT_NAME = 'Patient Alpha';
const TARGET_APPOINTMENT_NOTES = 'Crown Prep — Patient Alpha';
const TARGET_DOCTOR_NAME = 'Dr. Kareem';
const TARGET_POLICY_MODEL = 'earned_less_lab_and_materials';
const TARGET_PERIOD_MONTH = '2026-03';
const INITIAL_TREATMENT_COST = 1000.0;
const PAYMENT_AMOUNT = 350.0;
const EXPECTED_REMAINING = 650.0;

function execSql(
  sql: string,
  params: unknown[] = [],
  { url = OWNER_DB_URL, tenantId }: { url?: string; tenantId?: number } = {},
): string {
  if (!url) {
    throw new Error('REAL_APP_OWNER_DB_URL / REAL_APP_APP_DB_URL must be set by run_real_app_e2e.py');
  }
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

function getClinicTodayUtc(): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'UTC',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.filter((p) => p.type !== 'literal').map((p) => [p.type, p.value]));
  return `${values.year}-${values.month}-${values.day}`;
}

async function seedClinicWithAdmin(request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-T068T071!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `T068T071 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000201',
    }).toString(),
  });
  expect(reg.ok(), `register_clinic failed: ${await reg.text()}`).toBeTruthy();

  const rows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = rows[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );

  return { tenantId, adminId, username, password };
}

async function loginViaRealUI(page: Page, username: string, password: string) {
  await page.addInitScript(() => {
    window.localStorage.setItem('i18nextLng', 'en');
  });
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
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

function seedTreatment(
  tenantId: number,
  patientId: number,
  doctorId: number,
  procedure: string,
  cost: number,
  discount = 0,
): number {
  return JSON.parse(
    execSql(
      `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
       VALUES (%s, %s, %s, %s, %s, %s, NOW(), 'Done', FALSE)
       RETURNING id`,
      [tenantId, patientId, doctorId, procedure, cost, discount],
    ),
  )[0][0] as number;
}

function seedAppointment(
  tenantId: number,
  patientId: number,
  doctorId: number,
  dateTimeIso: string,
  notes: string,
): number {
  return JSON.parse(
    execSql(
      `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
       VALUES (%s, %s, %s, %s, 30, 'Scheduled', %s, FALSE, 1)
       RETURNING id`,
      [tenantId, patientId, doctorId, dateTimeIso, notes],
    ),
  )[0][0] as number;
}

function seedDoctor(tenantId: number, fullName: string, sourceUserId: number): number {
  const emailLocal = `doc_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  return JSON.parse(
    execSql(
      `INSERT INTO users (
          tenant_id, username, email, hashed_password, full_name, role,
          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
          can_view_other_doctors_history, is_active, is_deleted,
          commission_percent, fixed_salary, per_appointment_fee
       )
       SELECT %s, %s, %s, hashed_password, %s, 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, fullName, `${emailLocal}@example.invalid`, fullName, sourceUserId],
    ),
  )[0][0] as number;
}

async function seedDoctorPolicyViaApi(page: Page, doctorId: number) {
  const result = await page.evaluate(
    async ({ apiUrl, docId, model }) => {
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
          model,
          rate: '0.17',
          effective_from: '2026-01-01',
          policy_ref: 'pr22-kareem-v1',
        }),
      });
      const text = await res.text();
      return { ok: res.ok, status: res.status, text };
    },
    { apiUrl: API_URL, docId: doctorId, model: TARGET_POLICY_MODEL },
  );
  expect(result.ok, `Seeding prerequisite doctor policy failed (${result.status}): ${result.text}`).toBeTruthy();
}

async function recordPaymentViaRealModal(page: Page, patientRow: ReturnType<Page['locator']>, amountStr: string) {
  await patientRow.getByRole('button', { name: /Record Payment|تسجيل دفعة/i }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 10000 });
  await dialog.locator('#finance-payment-amount').fill(amountStr);

  const responsePromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/payments') && res.request().method() === 'POST',
  );
  await dialog.locator('button[type="submit"]').click();
  const response = await responsePromise;
  const req = response.request();
  const requestHeaders = req.headers();
  const requestBody = req.postDataJSON() as Record<string, unknown>;
  await expect(dialog).toBeHidden({ timeout: 10000 });

  return { response, requestHeaders, requestBody };
}

async function gotoPatientsAndWait(page: Page, isReload = false) {
  const resPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/patients/directory') && res.request().method() === 'GET',
  );
  if (isReload) {
    await page.reload();
  } else {
    await page.goto('/patients');
  }
  const res = await resPromise;
  expect(res.status()).toBe(200);
}

async function gotoPatientAccountsAndWait(page: Page, isReload = false) {
  const resPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/patients-report') && res.request().method() === 'GET',
  );
  if (isReload) {
    await page.reload();
  } else {
    await page.goto('/finance/patient-accounts');
  }
  const res = await resPromise;
  expect(res.status()).toBe(200);
}

async function gotoAppointmentsListAndWait(page: Page, isReload = false) {
  const resPromise = page.waitForResponse(
    (res) =>
      res.url().includes('/api/v1/appointments') &&
      !res.url().includes('next-visit') &&
      res.request().method() === 'GET',
  );
  if (isReload) {
    await page.reload();
  } else {
    await page.goto('/appointments?view=list');
  }
  const res = await resPromise;
  expect(res.status()).toBe(200);
}

// ---------------------------------------------------------------------------
// Shared PR-22 / T-071 Assertions (identical for negative & positive runs)
// ---------------------------------------------------------------------------

async function assertPR22_01_DirectoryIdentity(page: Page) {
  await gotoPatientsAndWait(page, false);
  const row = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(row).toBeVisible({ timeout: 6000 });
  await expect(row).toContainText(`#${TARGET_FILE_NUMBER}`);

  await gotoPatientsAndWait(page, true);
  const rowAfterReload = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(rowAfterReload).toBeVisible({ timeout: 6000 });
  await expect(rowAfterReload).toContainText(`#${TARGET_FILE_NUMBER}`);
}

async function assertPR22_02_PaymentV2AndReload(
  page: Page,
  { tenantId, patientId }: { tenantId: number; patientId: number | null },
) {
  await gotoPatientAccountsAndWait(page, false);
  const row = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(row).toBeVisible({ timeout: 6000 });
  await expect(row).toContainText(`#${TARGET_FILE_NUMBER}`);
  await expect(row.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible({ timeout: 6000 });

  const { response, requestHeaders, requestBody } = await recordPaymentViaRealModal(
    page,
    row,
    String(PAYMENT_AMOUNT),
  );
  expect([200, 201]).toContain(response.status());

  expect(requestHeaders['x-client-contract-version']).toBe('2');
  expect(typeof requestHeaders['idempotency-key']).toBe('string');
  expect(requestHeaders['idempotency-key'].trim().length).toBeGreaterThan(0);
  expect(requestHeaders['x-tenant-restore-epoch']).toBe('0');

  expect(requestBody.patient_id).toBe(patientId);
  expect(requestBody.expected_clinic_file_number).toBe(TARGET_FILE_NUMBER);
  expect(requestBody.amount).toBe(PAYMENT_AMOUNT);

  await expect(row.getByLabel(`${PAYMENT_AMOUNT} EGP`).first()).toBeVisible({ timeout: 10000 });
  await expect(row.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

  await gotoPatientAccountsAndWait(page, true);
  const rowAfterReload = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(rowAfterReload).toBeVisible({ timeout: 6000 });
  await expect(rowAfterReload).toContainText(`#${TARGET_FILE_NUMBER}`);
  await expect(rowAfterReload.getByLabel(`${PAYMENT_AMOUNT} EGP`).first()).toBeVisible({ timeout: 6000 });
  await expect(rowAfterReload.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 6000 });

  const paymentRows = JSON.parse(
    execSql(
      'SELECT amount, is_voided FROM payments WHERE tenant_id = %s AND patient_id = %s ORDER BY id',
      [tenantId, patientId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [string, boolean][];
  expect(paymentRows).toHaveLength(1);
  expect(Number(paymentRows[0][0])).toBe(PAYMENT_AMOUNT);
  expect(paymentRows[0][1]).toBe(false);

  const openIntents = JSON.parse(
    execSql(
      "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'",
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  )[0][0] as number;
  expect(openIntents).toBe(0);
}

async function assertPR22_03_ClinicDayAppointment(page: Page, { tenantId }: { tenantId: number }) {
  await gotoAppointmentsListAndWait(page, false);
  const todayCard = page
    .locator('.rounded-card', { has: page.getByRole('heading', { name: /Total Today|إجمالي اليوم/i }) })
    .first();
  await expect(todayCard.locator('p').first()).toHaveText('1', { timeout: 6000 });

  const row = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(row).toBeVisible({ timeout: 6000 });
  await expect(row).toContainText(TARGET_APPOINTMENT_NOTES);

  await gotoAppointmentsListAndWait(page, true);
  const todayCardReloaded = page
    .locator('.rounded-card', { has: page.getByRole('heading', { name: /Total Today|إجمالي اليوم/i }) })
    .first();
  await expect(todayCardReloaded.locator('p').first()).toHaveText('1', { timeout: 6000 });
  const rowReloaded = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
  await expect(rowReloaded).toBeVisible({ timeout: 6000 });
  await expect(rowReloaded).toContainText(TARGET_APPOINTMENT_NOTES);

  const dbCount = JSON.parse(
    execSql(
      'SELECT COUNT(*) FROM appointments WHERE tenant_id = %s AND notes = %s AND is_deleted = FALSE',
      [tenantId, TARGET_APPOINTMENT_NOTES],
      { url: APP_DB_URL, tenantId },
    ),
  )[0][0] as number;
  expect(dbCount).toBe(1);
}

async function assertPR22_04_CompensationPolicyAndPeriodLock(
  page: Page,
  { tenantId, doctorId }: { tenantId: number; doctorId: number | null },
) {
  const revPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/doctor-revenue') && res.request().method() === 'GET',
  );
  await page.goto('/finance/compensation');
  const revRes = await revPromise;
  expect(revRes.status()).toBe(200);

  const doctorRow = page.locator('tbody tr', { hasText: TARGET_DOCTOR_NAME }).first();
  await expect(doctorRow).toBeVisible({ timeout: 6000 });

  const detailsPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/doctor-details') && res.request().method() === 'GET',
  );
  await doctorRow.getByRole('link', { name: TARGET_DOCTOR_NAME, exact: true }).click();
  const detailsRes = await detailsPromise;
  expect(detailsRes.status()).toBe(200);

  // Real UI must expose v2 compensation policy model and authorized Period Lock close controls.
  await expect(
    page.getByRole('list', { name: 'Recorded compensation policies' })
      .getByText(/earned_less_lab_and_materials.*pr22-kareem-v1/i),
  ).toBeVisible({ timeout: 6000 });

  // Actual signed posting at 17%, not the mutable user setting of 30%.
  await expect(page.getByTestId('doctor-period-commission').getByLabel('59.5 EGP')).toBeVisible();
  const periodMonthInput = page.getByLabel(/Period Month/i);
  const closePeriodBtn = page.getByRole('button', { name: /Close Period/i });
  await expect(periodMonthInput).toBeVisible({ timeout: 6000 });
  await expect(closePeriodBtn).toBeVisible({ timeout: 6000 });

  await periodMonthInput.fill(TARGET_PERIOD_MONTH);
  const closePromise = page.waitForResponse(
    (res) =>
      res.url().includes(`/api/v1/accounting/period-locks/${TARGET_PERIOD_MONTH}/close`) &&
      res.request().method() === 'POST',
  );
  await closePeriodBtn.click();
  const closeRes = await closePromise;
  expect(closeRes.status()).toBe(200);

  await expect(page.getByText(`${TARGET_PERIOD_MONTH}: Closed`)).toBeVisible({ timeout: 6000 });

  await page.reload();
  await expect(page.getByText(`${TARGET_PERIOD_MONTH}: Closed`)).toBeVisible({ timeout: 6000 });

  await expect(page.getByTestId('doctor-period-commission').getByLabel('59.5 EGP')).toBeVisible();
  const lockRows = JSON.parse(
    execSql(
      'SELECT period_month, is_closed FROM commission_period_locks WHERE tenant_id = %s AND period_month = %s',
      [tenantId, TARGET_PERIOD_MONTH],
      { url: APP_DB_URL, tenantId },
    ),
  ) as [string, boolean][];
  expect(lockRows).toEqual([[TARGET_PERIOD_MONTH, true]]);
  expect(doctorId).toBeTruthy();
}

// ---------------------------------------------------------------------------
// T-071 Suite (Positive or Negative Control)
// ---------------------------------------------------------------------------

test.describe(
  NEGATIVE_CONTROL
    ? 'T-071 Negative Controls (Omitted Seeded Targets)'
    : 'T-071 PR-22 Real-App Workflows & Reload Persistence',
  () => {
    test('PR22-01: Patient directory identity (#201 Patient Alpha) survives reload', async ({ page, request }) => {
      const clinic = await seedClinicWithAdmin(request, 'pr22_01');
      if (!NEGATIVE_CONTROL) {
        seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000201', TARGET_FILE_NUMBER);
      }

      await loginViaRealUI(page, clinic.username, clinic.password);
      await assertPR22_01_DirectoryIdentity(page);
    });

    test('PR22-02: Payment write (350/1000) sends v2 headers and persistent 650 survives reload', async ({ page, request }) => {
      const clinic = await seedClinicWithAdmin(request, 'pr22_02');
      let patientId: number | null = null;
      if (!NEGATIVE_CONTROL) {
        patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000202', TARGET_FILE_NUMBER);
        seedTreatment(clinic.tenantId, patientId, clinic.adminId, 'Crown', INITIAL_TREATMENT_COST, 0);
      }

      await loginViaRealUI(page, clinic.username, clinic.password);
      await assertPR22_02_PaymentV2AndReload(page, { tenantId: clinic.tenantId, patientId });
    });

    test('PR22-03: Exact clinic-day appointment survives reload', async ({ page, request }) => {
      const clinic = await seedClinicWithAdmin(request, 'pr22_03');
      const patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000203', TARGET_FILE_NUMBER);
      if (!NEGATIVE_CONTROL) {
        const clinicToday = getClinicTodayUtc();
        seedAppointment(clinic.tenantId, patientId, clinic.adminId, `${clinicToday}T10:00:00`, TARGET_APPOINTMENT_NOTES);
      }

      await loginViaRealUI(page, clinic.username, clinic.password);
      await assertPR22_03_ClinicDayAppointment(page, { tenantId: clinic.tenantId });
    });

    test('PR22-04: Compensation policy & authorized period lock close from real UI survive reload', async ({ page, request }) => {
      const clinic = await seedClinicWithAdmin(request, 'pr22_04');
      let doctorId: number | null = null;

      await loginViaRealUI(page, clinic.username, clinic.password);

      if (!NEGATIVE_CONTROL) {
        doctorId = seedDoctor(clinic.tenantId, TARGET_DOCTOR_NAME, clinic.adminId);
        const patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000204', TARGET_FILE_NUMBER);
        seedTreatment(clinic.tenantId, patientId, doctorId, 'Crown Prep', INITIAL_TREATMENT_COST, 0);
        await seedDoctorPolicyViaApi(page, doctorId);
        await gotoPatientAccountsAndWait(page, false);
        const row = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        const { response } = await recordPaymentViaRealModal(page, row, '350');
        expect([200, 201]).toContain(response.status());
      }

      await assertPR22_04_CompensationPolicyAndPeriodLock(page, {
        tenantId: clinic.tenantId,
        doctorId,
      });
    });
  },
);

// ---------------------------------------------------------------------------
// T-068 Suite (Positive Runs Only — separate from negative controls)
// ---------------------------------------------------------------------------

if (!NEGATIVE_CONTROL) {
  test.describe('T-068 Real-App Multi-Tab Invalidation, Independent Device Refetch & Cross-Tenant Isolation', () => {
    test('T068-01: Two tabs in same context (/finance/patient-accounts) — payment on Tab 1 invalidates sibling Tab 2 without manual sync', async ({
      browser,
      request,
    }: {
      browser: Browser;
      request: APIRequestContext;
    }) => {
      const clinic = await seedClinicWithAdmin(request, 't068_01');
      const patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000211', TARGET_FILE_NUMBER);
      seedTreatment(clinic.tenantId, patientId, clinic.adminId, 'Crown', INITIAL_TREATMENT_COST, 0);

      const ctxA1 = await browser.newContext();
      try {
        const tab1 = await ctxA1.newPage();
        await loginViaRealUI(tab1, clinic.username, clinic.password);
        await gotoPatientAccountsAndWait(tab1, false);
        const tab1Row = tab1.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        await expect(tab1Row).toBeVisible({ timeout: 10000 });
        await expect(tab1Row.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible();

        const tab2 = await ctxA1.newPage();
        await tab2.addInitScript(() => {
          window.localStorage.setItem('i18nextLng', 'en');
        });
        await gotoPatientAccountsAndWait(tab2, false);
        const tab2Row = tab2.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        await expect(tab2Row).toBeVisible({ timeout: 10000 });
        await expect(tab2Row.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible();

        // Keep Tab 2 strictly in background: no focus/visibility event, no reload, no synthetic dispatch.
        await tab1.bringToFront();
        const { response, requestHeaders } = await recordPaymentViaRealModal(tab1, tab1Row, String(PAYMENT_AMOUNT));
        expect([200, 201]).toContain(response.status());
        expect(requestHeaders['x-client-contract-version']).toBe('2');
        expect(requestHeaders['x-tenant-restore-epoch']).toBe('0');
        await expect(tab1Row.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

        // Sibling Tab 2 must automatically invalidate and render authoritative 650 EGP.
        await expect(tab2Row.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 8000 });
      } finally {
        await ctxA1.close();
      }
    });

    test('T068-02: Two tabs in same context (accounts + patient billing) — payment on Tab 1 invalidates sibling Tab 2 without manual sync', async ({
      browser,
      request,
    }: {
      browser: Browser;
      request: APIRequestContext;
    }) => {
      const clinic = await seedClinicWithAdmin(request, 't068_02');
      const patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000212', TARGET_FILE_NUMBER);
      seedTreatment(clinic.tenantId, patientId, clinic.adminId, 'Crown', INITIAL_TREATMENT_COST, 0);

      const ctxA1 = await browser.newContext();
      try {
        const tab1 = await ctxA1.newPage();
        await loginViaRealUI(tab1, clinic.username, clinic.password);
        await gotoPatientAccountsAndWait(tab1, false);
        const tab1Row = tab1.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        await expect(tab1Row).toBeVisible({ timeout: 10000 });
        await expect(tab1Row.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible();

        const tab2 = await ctxA1.newPage();
        await tab2.addInitScript(() => {
          window.localStorage.setItem('i18nextLng', 'en');
        });
        await tab2.goto(`/patients/${patientId}?tab=billing`);
        const remainingCard = tab2
          .locator('div', { has: tab2.getByText(/^(Remaining|المتبقي)$/) })
          .last();
        await expect(remainingCard).toContainText('1,000', { timeout: 10000 });

        // Keep Tab 2 strictly in background: no focus/visibility event, no reload, no synthetic dispatch.
        await tab1.bringToFront();
        const { response, requestHeaders } = await recordPaymentViaRealModal(tab1, tab1Row, String(PAYMENT_AMOUNT));
        expect([200, 201]).toContain(response.status());
        expect(requestHeaders['x-client-contract-version']).toBe('2');
        expect(requestHeaders['x-tenant-restore-epoch']).toBe('0');
        await expect(tab1Row.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

        // Sibling Tab 2 patient billing tab must automatically update Remaining to 650.
        await expect(remainingCard).toContainText('650', { timeout: 8000 });
      } finally {
        await ctxA1.close();
      }
    });

    test('T068-03: Independent authenticated context refetches authoritative 650 on focus and Tenant B has zero cross-tenant exposure', async ({
      browser,
      request,
    }: {
      browser: Browser;
      request: APIRequestContext;
    }) => {
      test.setTimeout(120000);
      const clinicA = await seedClinicWithAdmin(request, 't068_03_a');
      const patientAlphaId = seedNormalizedPatient(
        clinicA.tenantId,
        TARGET_PATIENT_NAME,
        '01000000213',
        TARGET_FILE_NUMBER,
      );
      seedTreatment(clinicA.tenantId, patientAlphaId, clinicA.adminId, 'Crown', INITIAL_TREATMENT_COST, 0);

      const clinicB = await seedClinicWithAdmin(request, 't068_03_b');
      const patientBId = seedNormalizedPatient(clinicB.tenantId, 'Tenant B Patient', '01000000301', 301);
      seedTreatment(clinicB.tenantId, patientBId, clinicB.adminId, 'Bridge', 2500.0, 0);

      const ctxA1 = await browser.newContext();
      // Launch a genuinely independent Chromium browser instance for Device A2
      // (separate process, cookies, localStorage, BroadcastChannel) using the
      // full Chromium binary so real tab focus switching emits native trusted
      // blur/focus events without synthetic window.dispatchEvent('focus').
      const deviceA2Browser = await chromium.launch({ headless: true, channel: 'chromium' });
      const ctxA2 = await deviceA2Browser.newContext({
        baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:4173',
      });
      const ctxB = await browser.newContext();

      try {
        const pageA1 = await ctxA1.newPage();
        const pageA2 = await ctxA2.newPage();
        const cdpA2 = await ctxA2.newCDPSession(pageA2);
        await cdpA2.send('Emulation.setFocusEmulationEnabled', { enabled: false });
        const pageB = await ctxB.newPage();

        await loginViaRealUI(pageA1, clinicA.username, clinicA.password);
        await loginViaRealUI(pageA2, clinicA.username, clinicA.password);
        await loginViaRealUI(pageB, clinicB.username, clinicB.password);

        await gotoPatientAccountsAndWait(pageA1, false);
        await gotoPatientAccountsAndWait(pageA2, false);
        await gotoPatientAccountsAndWait(pageB, false);

        const rowA1 = pageA1.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        const rowA2 = pageA2.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        const rowB = pageB.locator('tbody tr', { hasText: 'Tenant B Patient' }).first();

        await expect(rowA1.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible({ timeout: 10000 });
        await expect(rowA2.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible({ timeout: 10000 });
        await expect(rowB.getByLabel('2500 EGP').last()).toBeVisible({ timeout: 10000 });
        await expect(pageB.getByText(TARGET_PATIENT_NAME)).toHaveCount(0);
        await expect(pageB.getByText(`#${TARGET_FILE_NUMBER}`)).toHaveCount(0);

        // Passively observe native blur/focus events on Device A2 (never dispatches any event).
        await pageA2.evaluate(() => {
          (window as unknown as { __t068FocusLog: Array<{ type: string; isTrusted: boolean }> }).__t068FocusLog = [];
          const log = (e: Event) => {
            (window as unknown as { __t068FocusLog: Array<{ type: string; isTrusted: boolean }> }).__t068FocusLog.push({
              type: e.type,
              isTrusted: e.isTrusted,
            });
          };
          window.addEventListener('blur', log);
          window.addEventListener('focus', log);
        });

        // Switch Device A2 away to a sibling blank tab so pageA2 natively blurs.
        const idleTabA2 = await ctxA2.newPage();
        const cdpIdleA2 = await ctxA2.newCDPSession(idleTabA2);
        await cdpIdleA2.send('Emulation.setFocusEmulationEnabled', { enabled: false });
        await idleTabA2.goto('about:blank');
        await idleTabA2.bringToFront();
        await expect.poll(
          () => pageA2.evaluate(() => ({
            hasFocus: document.hasFocus(),
            blurred: (window as unknown as { __t068FocusLog: Array<{ type: string; isTrusted: boolean }> }).__t068FocusLog
              .some((ev) => ev.type === 'blur' && ev.isTrusted),
          })),
          { timeout: 5000 },
        ).toEqual({ hasFocus: false, blurred: true });

        // Device A1 performs the real v2 payment of 350.
        const { response, requestHeaders } = await recordPaymentViaRealModal(pageA1, rowA1, String(PAYMENT_AMOUNT));
        expect([200, 201]).toContain(response.status());
        expect(requestHeaders['x-client-contract-version']).toBe('2');
        expect(requestHeaders['idempotency-key'].trim().length).toBeGreaterThan(0);
        expect(requestHeaders['x-tenant-restore-epoch']).toBe('0');
        await expect(rowA1.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

        // Confirm independent unfocused Device A2 has not been updated via shared BroadcastChannel/storage.
        await expect(rowA2.getByLabel(`${INITIAL_TREATMENT_COST} EGP`).last()).toBeVisible({ timeout: 5000 });

        // Switch Device A2 back to the Dentix tab using real browser focus switching.
        const refetchPromise = pageA2.waitForResponse(
          (res) => res.url().includes('/api/v1/accounting/patients-report') && res.request().method() === 'GET',
          { timeout: 10000 },
        );
        await pageA2.bringToFront();
        const refetchRes = await refetchPromise;
        expect(refetchRes.status()).toBe(200);

        const focusState = await pageA2.evaluate(() => ({
          hasFocus: document.hasFocus(),
          focused: (window as unknown as { __t068FocusLog: Array<{ type: string; isTrusted: boolean }> }).__t068FocusLog
            .some((ev) => ev.type === 'focus' && ev.isTrusted),
        }));
        expect(focusState).toEqual({ hasFocus: true, focused: true });

        await expect(rowA2.getByLabel(`${PAYMENT_AMOUNT} EGP`).first()).toBeVisible({ timeout: 10000 });
        await expect(rowA2.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

        // Reload Device A2 and verify persistence.
        await gotoPatientAccountsAndWait(pageA2, true);
        const rowA2Reloaded = pageA2.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
        await expect(rowA2Reloaded.getByLabel(`${PAYMENT_AMOUNT} EGP`).first()).toBeVisible({ timeout: 10000 });
        await expect(rowA2Reloaded.getByLabel(`${EXPECTED_REMAINING} EGP`).first()).toBeVisible({ timeout: 10000 });

        // Tenant B cross-tenant isolation across UI, API, and restricted NOBYPASSRLS PG15.
        await gotoPatientAccountsAndWait(pageB, true);
        await expect(pageB.locator('tbody tr', { hasText: 'Tenant B Patient' }).first().getByLabel('2500 EGP').last()).toBeVisible();
        await expect(pageB.getByText(TARGET_PATIENT_NAME)).toHaveCount(0);
        await expect(pageB.getByLabel(`${PAYMENT_AMOUNT} EGP`)).toHaveCount(0);
        await expect(pageB.getByLabel(`${EXPECTED_REMAINING} EGP`)).toHaveCount(0);

        await gotoPatientsAndWait(pageB, false);
        await expect(pageB.locator('tbody tr', { hasText: 'Tenant B Patient' }).first()).toBeVisible();
        await expect(pageB.getByText(TARGET_PATIENT_NAME)).toHaveCount(0);
        await expect(pageB.getByText(`#${TARGET_FILE_NUMBER}`)).toHaveCount(0);

        const crossTenantPatientRespPromise = pageB.waitForResponse(
          (res) => res.url().includes(`/api/v1/patients/${patientAlphaId}`) && res.request().method() === 'GET',
        );
        await pageB.goto(`/patients/${patientAlphaId}`);
        const crossTenantPatientResp = await crossTenantPatientRespPromise;
        expect([403, 404]).toContain(crossTenantPatientResp.status());
        await expect(pageB.getByText(TARGET_PATIENT_NAME)).toHaveCount(0);

        const leakedPatients = JSON.parse(
          execSql(
            'SELECT COUNT(*) FROM patients WHERE id = %s',
            [patientAlphaId],
            { url: APP_DB_URL, tenantId: clinicB.tenantId },
          ),
        )[0][0] as number;
        expect(leakedPatients).toBe(0);

        const leakedPayments = JSON.parse(
          execSql(
            'SELECT COUNT(*) FROM payments WHERE patient_id = %s',
            [patientAlphaId],
            { url: APP_DB_URL, tenantId: clinicB.tenantId },
          ),
        )[0][0] as number;
        expect(leakedPayments).toBe(0);
      } finally {
        await Promise.all([ctxA1.close(), ctxA2.close(), ctxB.close()]);
        await deviceA2Browser.close();
      }
    });
  });
}

if (!NEGATIVE_CONTROL) {
  test('Closed clinic month refuses a new receipt without discarding the entered amount', async ({ page, request }) => {
    const clinic = await seedClinicWithAdmin(request, 'closed_receipt');
    const patientId = seedNormalizedPatient(clinic.tenantId, TARGET_PATIENT_NAME, '01000000994', TARGET_FILE_NUMBER);
    seedTreatment(clinic.tenantId, patientId, clinic.adminId, 'Crown', INITIAL_TREATMENT_COST);
    await loginViaRealUI(page, clinic.username, clinic.password);
    const month = getClinicTodayUtc().slice(0, 7);
    const closeStatus = await page.evaluate(async ({ api, month }) => {
      const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      if (!csrf) throw new Error('Missing CSRF session');
      const response = await fetch(`${api}/accounting/period-locks/${month}/close`, {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf[1]) },
        body: JSON.stringify({}),
      });
      return response.status;
    }, { api: API_URL, month });
    expect(closeStatus).toBe(200);
    await gotoPatientAccountsAndWait(page, false);
    const row = page.locator('tbody tr', { hasText: TARGET_PATIENT_NAME }).first();
    await row.getByRole('button', { name: /Record Payment|تسجيل دفعة/i }).click();
    const dialog = page.getByRole('dialog');
    const amount = dialog.locator('#finance-payment-amount');
    await amount.fill('125');
    const pending = page.waitForResponse(res =>
      res.url().endsWith('/api/v1/payments') && res.request().method() === 'POST');
    await dialog.locator('button[type="submit"]').click();
    const refused = await pending;
    expect(refused.status()).toBe(409);
    expect((await refused.json()).detail).toMatchObject({ code: 'payment_period_closed', period_month: month });
    await expect(dialog.getByText(/Choose a date in an open period/i)).toBeVisible();
    await expect(amount).toHaveValue('125');
    await page.reload();
    await expect(row.getByLabel('1000 EGP').last()).toBeVisible();
    expect(JSON.parse(execSql(
      'SELECT count(*) FROM payments WHERE tenant_id=%s AND patient_id=%s',
      [clinic.tenantId, patientId], { url: APP_DB_URL, tenantId: clinic.tenantId },
    ))).toEqual([[0]]);
  });
}
