/**
 * BUG-01 Real-App E2E Regression Spec.
 *
 * Verifies that a receptionist with financial access (`finance: write`) and no
 * `clinical:read` (`clinical: none`) viewing patient billing for a patient with
 * 1,000 invoiced and 250 paid:
 * - Sees 1,000 total invoiced, 250 paid, and 750 remaining (1000 - 250 = 750).
 * - Does NOT see a false credit balance (e.g. 250 credit).
 * - Does NOT see clinical tabs or clinical treatment details.
 * - Does NOT issue a `/patients/{id}/treatments` request from the billing UI.
 *
 * Compares against the clinic owner on the same patient, who sees the same
 * 1,000 / 250 / 750 balance alongside clinical details and treatment fetch.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';

const CLINICAL_PROCEDURE = 'Endodontic Molar Root Canal';
const CLINICAL_DIAGNOSIS = 'Irreversible Pulpitis';
const CLINICAL_NOTES = 'MB2 canal negotiated under microscope';

const RECEPTION_NO_CLINICAL_PERMISSIONS = JSON.stringify({
  version: 2,
  modules: {
    patients: 'write',
    appointments: 'write',
    clinical: 'none',
    finance: 'write',
    reports: 'none',
    inventory: 'read',
    labs: 'read',
    ai: 'write',
  },
});

function execSql(sql: string, params: unknown[] = []): string {
  const script = `
import json, sys, psycopg2
url, sql, raw_params = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute(sql, raw_params)
        print(json.dumps(cur.fetchall(), default=str) if cur.description else "[]")
    conn.commit()
`;
  return execFileSync(PY_BIN, ['-c', script, OWNER_DB_URL, sql, JSON.stringify(params)], {
    encoding: 'utf-8',
  }).trim();
}

async function seedBug01Scenario(request: APIRequestContext) {
  const unique = `bug01_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const ownerUsername = `e2e_owner_${unique}`;
  const password = 'Dentix-Bug01!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `BUG01 Clinic ${unique}`,
      admin_username: ownerUsername,
      admin_email: `${ownerUsername}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000101',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const [tenantId, ownerId] = JSON.parse(
    execSql('SELECT tenant_id, id FROM users WHERE username = %s', [ownerUsername]),
  )[0] as [number, number];

  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );

  const receptionUsername = `e2e_rec_${unique}`;
  execSql(
    `INSERT INTO users (
        tenant_id, username, email, hashed_password, full_name, role, permissions,
        failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
        can_view_other_doctors_history, is_active, is_deleted,
        commission_percent, fixed_salary, per_appointment_fee
     )
     SELECT %s, %s, %s, hashed_password, 'BUG01 Reception', 'receptionist', %s,
            0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0
     FROM users WHERE id = %s`,
    [tenantId, receptionUsername, `${receptionUsername}@example.invalid`, RECEPTION_NO_CLINICAL_PERMISSIONS, ownerId],
  );

  const patientId = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
       VALUES (%s, 'Synthetic Billing Patient', '01000010101', 1, %s, FALSE, 1, NOW()) RETURNING id`,
      [tenantId, ownerId],
    ),
  )[0][0] as number;

  // Hand-worked ledger: 1000.00 invoiced - 250.00 paid = 750.00 outstanding, 0.00 credit.
  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, diagnosis, notes, tooth_number, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, %s, %s, %s, 46, 1000.00, 0.00, 'Done', NOW(), FALSE)`,
    [tenantId, patientId, ownerId, CLINICAL_PROCEDURE, CLINICAL_DIAGNOSIS, CLINICAL_NOTES],
  );
  execSql(
    `INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
     VALUES (%s, %s, %s, 250.00, NOW(), 1, FALSE)`,
    [tenantId, patientId, ownerId],
  );

  return { tenantId, patientId, ownerUsername, receptionUsername, password };
}

async function loginEn(page: Page, username: string, password: string) {
  await page.addInitScript(() => localStorage.setItem('i18nextLng', 'en'));
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

function getBillingSummaryCards(page: Page) {
  const paidCard = page.locator('p', { hasText: /^Paid$/ }).first().locator('..');
  const remainingCard = page.locator('p', { hasText: /^Remaining$/ }).first().locator('..');
  const totalCard = remainingCard.locator('..').locator('> div').first();
  return { totalCard, paidCard, remainingCard };
}

test('BUG-01 (real-app): reception without clinical:read sees 750 outstanding, no false credit, no clinical leak, and no treatment fetch (vs owner)', async ({
  browser,
  request,
}) => {
  const { patientId, ownerUsername, receptionUsername, password } = await seedBug01Scenario(request);
  const treatmentsPath = `/api/v1/patients/${patientId}/treatments`;
  const paymentsPath = `/api/v1/patients/${patientId}/payments`;
  const adjustmentsPath = `/api/v1/patient-adjustments/patient/${patientId}`;

  // 1. Owner comparison: sees 1,000 / 250 / 750, no false credit, clinical details, and fetches treatments.
  const ownerCtx = await browser.newContext();
  try {
    const ownerPage = await ownerCtx.newPage();
    await loginEn(ownerPage, ownerUsername, password);

    const ownerTreatmentsPromise = ownerPage.waitForResponse(
      (res) => res.url().includes(treatmentsPath) && res.request().method() === 'GET',
    );
    const ownerPaymentsPromise = ownerPage.waitForResponse(
      (res) => res.url().includes(paymentsPath) && res.request().method() === 'GET',
    );
    const ownerAdjustmentsPromise = ownerPage.waitForResponse(
      (res) => res.url().includes(adjustmentsPath) && res.request().method() === 'GET',
    );

    await ownerPage.goto(`/patients/${patientId}?tab=billing`);
    expect((await ownerTreatmentsPromise).status()).toBe(200);
    expect((await ownerPaymentsPromise).status()).toBe(200);
    expect((await ownerAdjustmentsPromise).status()).toBe(200);

    const { totalCard, paidCard, remainingCard } = getBillingSummaryCards(ownerPage);
    await expect(totalCard).toContainText('1,000');
    await expect(paidCard).toContainText('250');
    await expect(remainingCard).toContainText('750');
    await expect(ownerPage.getByTestId('credit-balance-badge')).toHaveCount(0);

    await expect(ownerPage.getByRole('tab', { name: 'Dental Chart' })).toBeVisible();
    await expect(ownerPage.getByRole('tab', { name: 'Treatment History' })).toBeVisible();
    await expect(ownerPage.getByText(CLINICAL_PROCEDURE)).toBeVisible();
  } finally {
    await ownerCtx.close();
  }

  // 2. Receptionist with finance access but no clinical:read on the same patient.
  const recCtx = await browser.newContext();
  try {
    const recPage = await recCtx.newPage();
    await loginEn(recPage, receptionUsername, password);

    // Confirm real session permissions: finance enabled, clinical:read revoked.
    const sessionRes = await recPage.request.get(`${API_URL}/auth/session`);
    expect(sessionRes.status()).toBe(200);
    const session = (await sessionRes.json()).data;
    expect(session.role).toBe('receptionist');
    expect(session.module_access.clinical).toBe('none');
    expect(session.module_access.finance).toBe('write');
    expect(session.effective_permissions).toContain('finance:receivable:read');
    expect(session.effective_permissions).not.toContain('clinical:read');

    const forbiddenClinicalRequests: string[] = [];
    recPage.on('request', (req) => {
      const url = req.url();
      if (
        url.includes(treatmentsPath) ||
        url.includes(`/api/v1/patients/${patientId}/clinical-workspace`) ||
        url.includes(`/api/v1/patients/${patientId}/tooth_status`)
      ) {
        forbiddenClinicalRequests.push(`${req.method()} ${url}`);
      }
    });

    const recPaymentsPromise = recPage.waitForResponse(
      (res) => res.url().includes(paymentsPath) && res.request().method() === 'GET',
    );
    const recAdjustmentsPromise = recPage.waitForResponse(
      (res) => res.url().includes(adjustmentsPath) && res.request().method() === 'GET',
    );

    await recPage.goto(`/patients/${patientId}?tab=billing`);
    expect((await recPaymentsPromise).status()).toBe(200);
    const adjustmentsRes = await recAdjustmentsPromise;
    expect(adjustmentsRes.status()).toBe(200);
    const adjustmentsSummary = (await adjustmentsRes.json()).data.summary;
    expect(Number(adjustmentsSummary.net_invoiced)).toBe(1000);
    expect(Number(adjustmentsSummary.net_paid)).toBe(250);

    const { totalCard, paidCard, remainingCard } = getBillingSummaryCards(recPage);
    await expect(paidCard).toContainText('250');
    await expect(totalCard).toContainText('1,000');
    await expect(remainingCard).toContainText('750');
    await expect(recPage.getByTestId('credit-balance-badge')).toHaveCount(0);
    await expect(remainingCard).not.toContainText('Credit Balance');

    // No clinical tabs or clinical treatment details exposed.
    await expect(recPage.getByRole('tab', { name: 'Dental Chart' })).toHaveCount(0);
    await expect(recPage.getByRole('tab', { name: 'Treatment History' })).toHaveCount(0);
    const bodyText = await recPage.locator('body').innerText();
    expect(bodyText).not.toContain(CLINICAL_PROCEDURE);
    expect(bodyText).not.toContain(CLINICAL_DIAGNOSIS);
    expect(bodyText).not.toContain(CLINICAL_NOTES);

    // Billing UI must not fetch clinical treatments without clinical:read.
    expect(forbiddenClinicalRequests).toEqual([]);

    // Server-side RBAC still rejects direct treatment reads for this receptionist.
    const directTreatmentsRes = await recPage.request.get(`${API_URL}/patients/${patientId}/treatments`);
    expect(directTreatmentsRes.status()).toBe(403);
  } finally {
    await recCtx.close();
  }
});
