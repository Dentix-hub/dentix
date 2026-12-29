/**
 * Phase 1 R-009 clinical safety real-application browser E2E regressions.
 *
 * Runs against the ACTUAL built React app (frontend/dist) + live FastAPI +
 * disposable PostgreSQL 15 with restricted NOBYPASSRLS / BYPASSRLS reads.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const REPO_ROOT = process.env.REAL_APP_REPO_ROOT || process.cwd();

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

function readPatientRestricted(tenantId: number, patientId: number): {
  version: number;
  phone: string;
  medical_history: string;
} {
  const script = `
import json, sys, psycopg2
from backend.core.security import EncryptedString
url, tid, pid = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
with psycopg2.connect(url) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
        cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid),))
        cur.execute("SELECT version, phone, medical_history FROM patients WHERE tenant_id = %s AND id = %s", (tid, pid))
        row = cur.fetchone()
    conn.rollback()
enc = EncryptedString()
def dec(v):
    return (enc.process_result_value(v, None) or "") if v else ""
print(json.dumps({"version": row[0], "phone": dec(row[1]), "medical_history": dec(row[2])}))
`;
  return JSON.parse(
    execFileSync(PY_BIN, ['-c', script, APP_DB_URL, String(tenantId), String(patientId)], {
      encoding: 'utf-8',
      cwd: REPO_ROOT,
    }).trim(),
  );
}

async function registerClinicAndLogin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `r009_${unique}`;
  const password = 'Dentix-R009!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R009 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000099',
    }).toString(),
  });
  expect(reg.ok(), await reg.text()).toBeTruthy();

  const rows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = rows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'Africa/Cairo' WHERE id = %s",
    [tenantId],
  );

  await loginAs(page, username, password);
  return { tenantId, adminId, username, password };
}

async function loginAs(page: Page, username: string, password: string) {
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

function seedReceptionist(tenantId: number, copyPasswordFromUserId: number, tag: string) {
  const uname = `rec_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (tenant_id, username, email, hashed_password, full_name, role,
                          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
                          can_view_other_doctors_history, is_active, is_deleted,
                          commission_percent, fixed_salary, per_appointment_fee)
       SELECT %s, %s, %s, hashed_password, 'R009 Reception', 'receptionist', 0, FALSE, 'all_clinic', FALSE, TRUE, FALSE, 0, 4000, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, uname, `${uname}@example.invalid`, copyPasswordFromUserId],
    ),
  )[0][0] as number;
  return { id, username: uname };
}

function seedPatient(tenantId: number, assignedDoctorId: number, name: string, phone: string, fileNo: number): number {
  return JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at)
       VALUES (%s, %s, %s, %s, %s, '', FALSE, 1, NOW()) RETURNING id`,
      [tenantId, name, phone, fileNo, assignedDoctorId],
    ),
  )[0][0] as number;
}

async function apiPutPatient(page: Page, pid: number, body: Record<string, unknown>) {
  return page.evaluate(
    async ({ apiUrl, id, payload }) => {
      const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
      const csrf = m ? decodeURIComponent(m[1]) : '';
      const r = await fetch(`${apiUrl}/patients/${id}`, {
        method: 'PUT',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRF-Token': csrf } : {}) },
        body: JSON.stringify(payload),
      });
      return { status: r.status, body: await r.json().catch(() => null) };
    },
    { apiUrl: API_URL, id: pid, payload: body },
  );
}

test('R-009 (browser): 409 conflict UX, no auto-retry, explicit reload draft review, dirty follow-up save & encrypted reload persistence', async ({ page, request }) => {
  const { tenantId, adminId } = await registerClinicAndLogin(page, request, 'ux');
  const pid = seedPatient(tenantId, adminId, 'Clinical Conflict Patient', '01000010001', 1001);

  const putRequests: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (req.url().includes(`/api/v1/patients/${pid}`) && req.method() === 'PUT') {
      putRequests.push(req.postDataJSON() as Record<string, unknown>);
    }
  });

  await page.goto(`/patients/${pid}`);
  await expect(page.getByText('Clinical Conflict Patient').first()).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();

  const dialog = page.getByRole('dialog');
  const medInput = dialog.locator('#edit-patient-medical-history');
  await expect(medInput).toHaveValue('');
  await medInput.fill('Draft latex allergy');

  // Second concurrent update sets Penicillin allergy -> v2 via real API.
  const seed = await apiPutPatient(page, pid, { medical_history: 'Penicillin allergy', version: 1 });
  expect(seed.status).toBe(200);
  putRequests.length = 0;

  // Submit stale modal -> exactly ONE PUT (no auto-retry), 409, conflict banner & draft kept.
  const conflictResPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await dialog.locator('form button[type="submit"]').click();
  const conflictRes = await conflictResPromise;
  expect(conflictRes.status()).toBe(409);
  expect(putRequests).toHaveLength(1);
  expect(putRequests[0]).toEqual({ medical_history: 'Draft latex allergy', version: 1 });

  await expect(dialog).toBeVisible();
  await expect(page.getByTestId('patient-version-conflict-banner')).toBeVisible();
  await expect(page.getByTestId('patient-conflict-reload-btn')).toBeVisible();
  await expect(medInput).toHaveValue('Draft latex allergy');

  // Explicit reload loads latest server allergy & v2 without auto-merging or retrying PUT.
  await page.getByTestId('patient-conflict-reload-btn').click();
  await expect(page.getByTestId('patient-conflict-draft-review')).toBeVisible({ timeout: 10000 });
  await expect(medInput).toHaveValue('Penicillin allergy');
  await expect(page.getByTestId('patient-conflict-draft-review')).toContainText('Draft latex allergy');
  expect(putRequests).toHaveLength(1);

  // Follow-up phone-only save sends ONLY phone + version 2 (omits untouched medical_history).
  const phoneInput = dialog.locator('input[type="tel"]').first();
  await phoneInput.fill('01088881234');
  const saveOkPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await dialog.locator('form button[type="submit"]').click();
  const saveOk = await saveOkPromise;
  expect(saveOk.status()).toBe(200);
  expect(putRequests).toHaveLength(2);
  expect(putRequests[1]).toEqual({ phone: '01088881234', version: 2 });
  await expect(dialog).toBeHidden({ timeout: 10000 });

  // Full browser reload confirms persisted phone + preserved encrypted allergy.
  await page.reload();
  await expect(page.getByText('Clinical Conflict Patient').first()).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('01088881234').first()).toBeVisible({ timeout: 10000 });
  const dbRow = readPatientRestricted(tenantId, pid);
  expect(dbRow).toEqual({
    version: 3,
    phone: '01088881234',
    medical_history: 'Penicillin allergy',
  });
});

test('R-009 (browser): intentional clear of medical_history persists across reload when explicitly edited with fresh version', async ({ page, request }) => {
  const { tenantId, adminId } = await registerClinicAndLogin(page, request, 'clear');
  const pid = seedPatient(tenantId, adminId, 'Clear Allergy Patient', '01000010002', 1002);

  const seed = await apiPutPatient(page, pid, { medical_history: 'Old allergy note', version: 1 });
  expect(seed.status).toBe(200);

  await page.goto(`/patients/${pid}`);
  await expect(page.getByText('Clear Allergy Patient').first()).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();

  const dialog = page.getByRole('dialog');
  const medInput = dialog.locator('#edit-patient-medical-history');
  await expect(medInput).toHaveValue('Old allergy note');
  await medInput.fill('');

  const reqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/patients/${pid}`) && req.method() === 'PUT',
  );
  const resPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await dialog.locator('form button[type="submit"]').click();
  const req = await reqPromise;
  const res = await resPromise;
  expect(res.status()).toBe(200);
  expect(req.postDataJSON()).toEqual({ medical_history: '', version: 2 });

  await page.reload();
  await expect(page.getByText('Clear Allergy Patient').first()).toBeVisible({ timeout: 15000 });
  expect(readPatientRestricted(tenantId, pid)).toEqual({
    version: 3,
    phone: '01000010002',
    medical_history: '',
  });
});

test('R-009 (browser): receptionist workflow hides clinical fields, handles 409 reload, saves phone-only, and blocks mixed payload 403', async ({ browser, page, request }) => {
  const { tenantId, adminId, password } = await registerClinicAndLogin(page, request, 'rec');
  const rec = seedReceptionist(tenantId, adminId, 'r009');
  const pid = seedPatient(tenantId, adminId, 'Reception Workflow Patient', '01000010003', 1003);

  const recCtx = await browser.newContext();
  const recPage = await recCtx.newPage();
  try {
    await loginAs(recPage, rec.username, password);
    await recPage.goto(`/patients/${pid}`);
    await expect(recPage.getByText('Reception Workflow Patient').first()).toBeVisible({ timeout: 15000 });
    await recPage.getByRole('button', { name: /تعديل|Edit/i }).first().click();

    const dialog = recPage.getByRole('dialog');
    await expect(dialog.locator('#edit-patient-medical-history')).toHaveCount(0);
    const phoneInput = dialog.locator('input[type="tel"]').first();
    await expect(phoneInput).toHaveValue('01000010003');
    await phoneInput.fill('01077779999');

    // Doctor concurrently documents allergy -> v2
    const docSeed = await apiPutPatient(page, pid, { medical_history: 'Penicillin allergy', version: 1 });
    expect(docSeed.status).toBe(200);

    // Receptionist stale save -> 409, keeps phone draft & opens conflict banner
    const staleResPromise = recPage.waitForResponse(
      (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
    );
    await dialog.locator('form button[type="submit"]').click();
    expect((await staleResPromise).status()).toBe(409);
    await expect(recPage.getByTestId('patient-version-conflict-banner')).toBeVisible();
    await expect(phoneInput).toHaveValue('01077779999');

    // Explicit reload -> shows draft review (phone only, no medical_history)
    await recPage.getByTestId('patient-conflict-reload-btn').click();
    await expect(recPage.getByTestId('patient-conflict-draft-review')).toContainText('01077779999');
    await expect(recPage.getByTestId('patient-conflict-draft-review')).not.toContainText('Penicillin allergy');

    // Save phone on fresh v2 -> dirty-only { phone, version: 2 } -> 200
    await phoneInput.fill('01077779999');
    const okReqPromise = recPage.waitForRequest(
      (req) => req.url().includes(`/api/v1/patients/${pid}`) && req.method() === 'PUT',
    );
    const okResPromise = recPage.waitForResponse(
      (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
    );
    await dialog.locator('form button[type="submit"]').click();
    const okReq = await okReqPromise;
    expect((await okResPromise).status()).toBe(200);
    expect(okReq.postDataJSON()).toEqual({ phone: '01077779999', version: 2 });

    // Direct API mixed payload as receptionist -> 403, zero mutation
    const mixed = await apiPutPatient(recPage, pid, {
      phone: '01000000000',
      medical_history: '',
      version: 3,
    });
    expect(mixed.status).toBe(403);

    await recPage.reload();
    await expect(recPage.getByText('01077779999').first()).toBeVisible({ timeout: 10000 });
    expect(readPatientRestricted(tenantId, pid)).toEqual({
      version: 3,
      phone: '01077779999',
      medical_history: 'Penicillin allergy',
    });
  } finally {
    await recCtx.close();
  }
});

test('R-009 (browser): two independent browser sessions editing same version allow only one save and keep loser draft', async ({ browser, page, request }) => {
  const { tenantId, adminId, username, password } = await registerClinicAndLogin(page, request, 'dual');
  const pid = seedPatient(tenantId, adminId, 'Dual Session Patient', '01000010004', 1004);

  const ctx2 = await browser.newContext();
  const page2 = await ctx2.newPage();
  try {
    await loginAs(page2, username, password);
    await Promise.all([page.goto(`/patients/${pid}`), page2.goto(`/patients/${pid}`)]);
    await expect(page.getByText('Dual Session Patient').first()).toBeVisible({ timeout: 15000 });
    await expect(page2.getByText('Dual Session Patient').first()).toBeVisible({ timeout: 15000 });

    await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();
    await page2.getByRole('button', { name: /تعديل|Edit/i }).first().click();

    const d1 = page.getByRole('dialog');
    const d2 = page2.getByRole('dialog');
    await d1.locator('#edit-patient-medical-history').fill('Latex allergy');
    await d2.locator('input[type="tel"]').first().fill('01066665555');

    const p1Res = page.waitForResponse((res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT');
    await d1.locator('form button[type="submit"]').click();
    expect((await p1Res).status()).toBe(200);

    const p2Res = page2.waitForResponse((res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT');
    await d2.locator('form button[type="submit"]').click();
    expect((await p2Res).status()).toBe(409);

    await expect(d2).toBeVisible();
    await expect(page2.getByTestId('patient-version-conflict-banner')).toBeVisible();
    await expect(d2.locator('input[type="tel"]').first()).toHaveValue('01066665555');

    expect(readPatientRestricted(tenantId, pid)).toEqual({
      version: 2,
      phone: '01000010004',
      medical_history: 'Latex allergy',
    });
  } finally {
    await ctx2.close();
  }
});

test('R-009 (browser): delayed actual GET after 409 locks controls until completion and never overwrites reopened modal draft', async ({ page, request }) => {
  const { tenantId, adminId } = await registerClinicAndLogin(page, request, 'delay');
  const pid = seedPatient(tenantId, adminId, 'Delayed Reload Patient', '01000010005', 1005);

  const putRequests: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (req.url().includes(`/api/v1/patients/${pid}`) && req.method() === 'PUT') {
      putRequests.push(req.postDataJSON() as Record<string, unknown>);
    }
  });

  await page.goto(`/patients/${pid}`);
  await expect(page.getByText('Delayed Reload Patient').first()).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();

  const dialog = page.getByRole('dialog');
  const medInput = dialog.locator('#edit-patient-medical-history');
  const phoneInput = dialog.locator('input[type="tel"]').first();
  const submitBtn = dialog.locator('form button[type="submit"]');
  await medInput.fill('Draft latex allergy');

  // Seed encrypted v2 allergy through real API.
  const seed = await apiPutPatient(page, pid, { medical_history: 'Penicillin allergy', version: 1 });
  expect(seed.status).toBe(200);
  putRequests.length = 0;

  // Trigger real 409 conflict.
  const conflictResPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await submitBtn.click();
  expect((await conflictResPromise).status()).toBe(409);
  expect(putRequests).toHaveLength(1);
  await expect(page.getByTestId('patient-version-conflict-banner')).toBeVisible();

  // Hold the ACTUAL GET via route.continue() ONLY (zero mocked responses).
  let holdFirst!: () => void;
  let firstGate = new Promise<void>((resolve) => {
    holdFirst = resolve;
  });
  let seenFirst!: () => void;
  const firstStarted = new Promise<void>((resolve) => {
    seenFirst = resolve;
  });
  let holdMode: 'first' | 'reopen' | 'off' = 'first';
  let holdSecond!: () => void;
  const secondGate = new Promise<void>((resolve) => {
    holdSecond = resolve;
  });
  let seenSecond!: () => void;
  const secondStarted = new Promise<void>((resolve) => {
    seenSecond = resolve;
  });

  await page.route(`**/api/v1/patients/${pid}*`, async (route) => {
    const req = route.request();
    const isExactPatientGet = req.method() === 'GET' && new URL(req.url()).pathname.endsWith(`/patients/${pid}`);
    if (isExactPatientGet && holdMode === 'first') {
      holdMode = 'off';
      seenFirst();
      await firstGate;
    } else if (isExactPatientGet && holdMode === 'reopen') {
      holdMode = 'off';
      seenSecond();
      await secondGate;
    }
    await route.continue();
  });

  // Scenario A: Controls are locked while actual GET is in flight; release finishes cleanly with review panel.
  await page.getByTestId('patient-conflict-reload-btn').click();
  await firstStarted;
  await expect(medInput).toBeDisabled();
  await expect(phoneInput).toBeDisabled();
  await expect(submitBtn).toBeDisabled();
  expect(putRequests).toHaveLength(1);

  holdFirst();
  await expect(page.getByTestId('patient-conflict-draft-review')).toBeVisible({ timeout: 10000 });
  await expect(medInput).toHaveValue('Penicillin allergy');
  await expect(page.getByTestId('patient-conflict-draft-review')).toContainText('Draft latex allergy');
  await expect(medInput).toBeEnabled();
  await expect(phoneInput).toBeEnabled();
  expect(putRequests).toHaveLength(1);

  // Follow-up dirty phone save on v2 succeeds and preserves Penicillin allergy.
  await phoneInput.fill('01088885555');
  const saveOkPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await submitBtn.click();
  expect((await saveOkPromise).status()).toBe(200);
  expect(putRequests).toHaveLength(2);
  expect(putRequests[1]).toEqual({ phone: '01088885555', version: 2 });
  await expect(dialog).toBeHidden({ timeout: 10000 });
  expect(readPatientRestricted(tenantId, pid)).toEqual({
    version: 3,
    phone: '01088885555',
    medical_history: 'Penicillin allergy',
  });

  // Scenario B: Obsolete delayed GET after close + reopen must NOT overwrite the reopened modal's new draft.
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();
  await expect(dialog).toBeVisible();
  await expect(medInput).toHaveValue('Penicillin allergy');
  await medInput.fill('First session draft');

  // Bump DB to v4 via real API so the reopened modal hits a real 409.
  const bump = await apiPutPatient(page, pid, { medical_history: 'Penicillin + Sulfa allergy', version: 3 });
  expect(bump.status).toBe(200);
  const putsBeforeB = putRequests.length;

  const conflictBPromise = page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'PUT',
  );
  await submitBtn.click();
  expect((await conflictBPromise).status()).toBe(409);
  expect(putRequests).toHaveLength(putsBeforeB + 1);

  holdMode = 'reopen';
  await page.getByTestId('patient-conflict-reload-btn').click();
  await secondStarted;
  await expect(medInput).toBeDisabled();

  // Cancel and immediately reopen while the obsolete GET is still in flight.
  await dialog.getByRole('button', { name: /إلغاء|Cancel/i }).click();
  await expect(dialog).toBeHidden({ timeout: 5000 });
  await page.getByRole('button', { name: /تعديل|Edit/i }).first().click();
  await expect(dialog).toBeVisible();
  await expect(medInput).toBeEnabled();
  await medInput.fill('Reopened live draft');

  // Release the obsolete GET; live draft in the reopened modal must NOT be overwritten.
  holdSecond();
  await page.waitForResponse(
    (res) => res.url().includes(`/api/v1/patients/${pid}`) && res.request().method() === 'GET',
  );
  await expect(medInput).toHaveValue('Reopened live draft');
  await expect(page.getByTestId('patient-conflict-draft-review')).toHaveCount(0);
  expect(putRequests).toHaveLength(putsBeforeB + 1);

  expect(readPatientRestricted(tenantId, pid)).toEqual({
    version: 4,
    phone: '01088885555',
    medical_history: 'Penicillin + Sulfa allergy',
  });
});
