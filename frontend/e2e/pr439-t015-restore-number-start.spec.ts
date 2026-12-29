/**
 * PR-439 T-015 Real-App Browser Regression: Restore Start-Number Controls.
 *
 * Exercises the real built React frontend (frontend/dist) + live FastAPI +
 * disposable PostgreSQL 15 with real cookie/CSRF auth, real encrypted .dentix
 * archive download/upload, ZERO page.route mocks, and ZERO fake success.
 *
 * Verifies:
 * 1. Invalid start number blocks preview HTTP call and shows inline alert.
 * 2. Arabic/Persian digits ('٧٠٠' / '۸۰۰') normalize to explicit_file_floor=700
 *    and explicit_receipt_floor=800 query params on POST /settings/backup/preview,
 *    preserving the raw .dentix archive body byte-for-byte, displaying requested
 *    values and the higher-if-reserved explanation, storing the operation in PG15
 *    with request_key = 'restore-start:v1:<op_id>:700:800', and leaving
 *    tenant_number_counters unmutated during preview.
 * 3. Blank start inputs omit both query params and persist request_key = NULL.
 * 4. Confirming restore requires password, sends NO start params on confirm URL
 *    or JSON body, and transitions the operation to status='confirmed' in PG15.
 * 5. Non-admin (receptionist) receives 403 from POST /settings/backup/preview.
 */

import { test, expect, type Page, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';

const API_URL = process.env.REAL_APP_API_URL || 'http://127.0.0.1:8000/api/v1';
const OWNER_DB_URL = process.env.REAL_APP_OWNER_DB_URL || '';
const APP_DB_URL = process.env.REAL_APP_APP_DB_URL || OWNER_DB_URL;
const PY_BIN = process.env.REAL_APP_PYTHON_BIN || 'python3';
const ARCHIVE_MAGIC = Buffer.from('DENTIX-CLINIC\0', 'ascii');

function execSql(
  sql: string,
  params: unknown[] = [],
  { url = OWNER_DB_URL, tenantId }: { url?: string; tenantId?: number } = {},
): string {
  if (!url) {
    throw new Error('REAL_APP_OWNER_DB_URL / REAL_APP_APP_DB_URL must be set for real-app E2E');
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

async function registerClinicAndLoginAdmin(page: Page, request: APIRequestContext, tag: string) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-T015!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `T015 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000015',
    }).toString(),
  });
  expect(reg.ok(), `register_clinic failed: ${await reg.text()}`).toBeTruthy();

  const rows = JSON.parse(execSql('SELECT tenant_id, id FROM users WHERE username = %s', [username]));
  const [tenantId, adminId] = rows[0] as [number, number];
  execSql(
    "UPDATE tenants SET plan = 'business', subscription_status = 'active', restore_epoch = 0, timezone = 'UTC' WHERE id = %s",
    [tenantId],
  );
  execSql(
    `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
     VALUES (%s, 'T015 Archive Patient', '01000000115', 10, FALSE, 1, NOW())`,
    [tenantId],
  );

  await loginViaUi(page, username, password);
  return { tenantId, adminId, username, password };
}

async function loginViaUi(page: Page, username: string, password: string) {
  await page.goto('/login');
  await page.locator('input[type="text"]').fill(username);
  await page.locator('input[type="password"]').fill(password);
  await page.locator('button[type="submit"]').click();
  await expect(page.locator('nav').first()).toBeVisible({ timeout: 20000 });
}

function seedReceptionist(tenantId: number, sourceUserId: number, tag: string) {
  const username = `e2e_recep_${tag}_${Date.now()}_${Math.floor(Math.random() * 9999)}`;
  const id = JSON.parse(
    execSql(
      `INSERT INTO users (
          tenant_id, username, email, hashed_password, full_name, role,
          failed_login_attempts, is_2fa_enabled, patient_visibility_mode,
          can_view_other_doctors_history, is_active, is_deleted,
          commission_percent, fixed_salary, per_appointment_fee
       )
       SELECT %s, %s, %s, hashed_password, 'T015 Receptionist', 'receptionist',
              0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0
       FROM users WHERE id = %s
       RETURNING id`,
      [tenantId, username, `${username}@example.invalid`, sourceUserId],
    ),
  )[0][0] as number;
  return { id, username };
}

test('T-015 real-app: restore start-number inputs, Arabic/Persian digits, blank defaults, confirm safety, and RBAC', async ({
  page,
  request,
  browser,
}) => {
  const { tenantId, adminId, password } = await registerClinicAndLoginAdmin(page, request, 't015_start');

  // Navigate to Settings -> Backup and verify real archive readiness.
  const statusPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/settings/backup/status') && res.request().method() === 'GET',
  );
  await page.goto('/settings?tab=backup');
  const statusRes = await statusPromise;
  expect(statusRes.status()).toBe(200);
  const statusBody = await statusRes.json();
  expect(
    statusBody?.data?.archive_configured,
    'Archive backup must be configured with TENANT_BACKUP_KEY_ID, TENANT_BACKUP_ENCRYPTION_KEY, and DENTIX_INSTALLATION_ID on the backend',
  ).toBe(true);

  const fileStartInput = page.getByTestId('restore-patient-file-start-input');
  const receiptStartInput = page.getByTestId('restore-payment-receipt-start-input');
  const restoreUploadInput = page.locator('input[type="file"][accept=".json,.dentix"]');
  const encryptedDownloadBtn = page.getByRole('button', { name: /\.dentix/i });

  await expect(fileStartInput).toBeVisible();
  await expect(receiptStartInput).toBeVisible();
  await expect(encryptedDownloadBtn).toBeEnabled();

  // Download a REAL encrypted .dentix archive from the live backend.
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    encryptedDownloadBtn.click(),
  ]);
  const downloadPath = await download.path();
  expect(downloadPath).toBeTruthy();
  const archiveBytes = fs.readFileSync(downloadPath!);
  expect(archiveBytes.length).toBeGreaterThan(ARCHIVE_MAGIC.length);
  expect(archiveBytes.subarray(0, ARCHIVE_MAGIC.length).equals(ARCHIVE_MAGIC)).toBe(true);
  const archiveName = download.suggestedFilename() || 'clinic-backup.dentix';

  // 1. Invalid input blocks preview HTTP request and displays inline alert.
  let blockedPreviewCalls = 0;
  const onPreviewAttempt = (req: { url: () => string; method: () => string }) => {
    if (req.url().includes('/api/v1/settings/backup/preview') && req.method() === 'POST') {
      blockedPreviewCalls += 1;
    }
  };
  page.on('request', onPreviewAttempt);
  await fileStartInput.fill('0');
  await expect(page.locator('p[role="alert"]').first()).toBeVisible();
  await restoreUploadInput.setInputFiles({
    name: archiveName,
    mimeType: 'application/octet-stream',
    buffer: archiveBytes,
  });
  await page.waitForTimeout(400);
  page.off('request', onPreviewAttempt);
  expect(blockedPreviewCalls).toBe(0);
  await expect(page.getByRole('dialog')).toHaveCount(0);

  // 2. Arabic/Persian digits -> real HTTP preview with query params and raw archive body.
  await fileStartInput.fill('٧٠٠');
  await receiptStartInput.fill('۸۰۰');
  const previewReqPromise = page.waitForRequest(
    (req) => req.url().includes('/api/v1/settings/backup/preview') && req.method() === 'POST',
  );
  const previewResPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/settings/backup/preview') && res.request().method() === 'POST',
  );
  await restoreUploadInput.setInputFiles({
    name: archiveName,
    mimeType: 'application/octet-stream',
    buffer: archiveBytes,
  });
  const [previewReq, previewRes] = await Promise.all([previewReqPromise, previewResPromise]);
  const previewUrl = new URL(previewReq.url());
  expect(previewUrl.searchParams.get('explicit_file_floor')).toBe('700');
  expect(previewUrl.searchParams.get('explicit_receipt_floor')).toBe('800');
  expect(previewReq.headers()['content-type'] || '').toContain('application/octet-stream');
  const expectedArchiveDigest = crypto.createHash('sha256').update(archiveBytes).digest('hex');

  expect(previewRes.status()).toBe(200);
  const previewBody = await previewRes.json();
  const previewOpId = previewBody?.data?.operation_id as string;
  expect(previewOpId).toBeTruthy();
  expect(previewBody?.data?.archive_digest).toBe(expectedArchiveDigest);

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('restore-requested-file-start')).toContainText('700');
  await expect(dialog.getByTestId('restore-requested-receipt-start')).toContainText('800');
  await expect(dialog).toContainText(/already reserved|historically issued|محجوزاً|مسبقاً/i);
  await expect(dialog.locator('button[type="submit"]')).toBeDisabled();

  // Verify PG15 previewed operation request_key, raw archive byte preservation
  // (Chromium XHR File uploads yield null for Playwright postDataBuffer()), and
  // zero counter mutation via RLS-scoped APP_DB_URL.
  const previewOpRows = JSON.parse(
    execSql(
      'SELECT status, request_key, archive_digest, encrypted_payload FROM tenant_data_operations WHERE tenant_id = %s AND id = %s',
      [tenantId, previewOpId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[string, string | null, string, string]>;
  expect(previewOpRows).toHaveLength(1);
  expect(previewOpRows[0][0]).toBe('previewed');
  expect(previewOpRows[0][1]).toBe(`restore-start:v1:${previewOpId}:700:800`);
  expect(previewOpRows[0][2]).toBe(expectedArchiveDigest);
  expect(Buffer.compare(Buffer.from(previewOpRows[0][3], 'base64'), archiveBytes)).toBe(0);

  const counterRows = JSON.parse(
    execSql(
      'SELECT kind, last_issued FROM tenant_number_counters WHERE tenant_id = %s',
      [tenantId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[string, number]>;
  for (const [, lastIssued] of counterRows) {
    expect(lastIssued).not.toBe(700);
    expect(lastIssued).not.toBe(800);
    expect(lastIssued).toBeLessThan(700);
  }

  // 3. Close modal, clear both start inputs, verify blank inputs omit query params and persist NULL request_key.
  await dialog.getByRole('button', { name: /إلغاء|Cancel/i }).click();
  await expect(dialog).toHaveCount(0);
  await fileStartInput.fill('');
  await receiptStartInput.fill('');

  const blankReqPromise = page.waitForRequest(
    (req) => req.url().includes('/api/v1/settings/backup/preview') && req.method() === 'POST',
  );
  const blankResPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/settings/backup/preview') && res.request().method() === 'POST',
  );
  await restoreUploadInput.setInputFiles({
    name: archiveName,
    mimeType: 'application/octet-stream',
    buffer: archiveBytes,
  });
  const [blankReq, blankRes] = await Promise.all([blankReqPromise, blankResPromise]);
  const blankUrl = new URL(blankReq.url());
  expect(blankUrl.searchParams.has('explicit_file_floor')).toBe(false);
  expect(blankUrl.searchParams.has('explicit_receipt_floor')).toBe(false);
  expect(blankRes.status()).toBe(200);
  const blankBody = await blankRes.json();
  const blankOpId = blankBody?.data?.operation_id as string;
  expect(blankOpId).toBeTruthy();

  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('restore-requested-file-start')).toHaveCount(0);
  await expect(dialog.getByTestId('restore-requested-receipt-start')).toHaveCount(0);

  const blankOpRows = JSON.parse(
    execSql(
      'SELECT status, request_key FROM tenant_data_operations WHERE tenant_id = %s AND id = %s',
      [tenantId, blankOpId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[string, string | null]>;
  expect(blankOpRows).toEqual([['previewed', null]]);

  await dialog.getByRole('button', { name: /إلغاء|Cancel/i }).click();
  await expect(dialog).toHaveCount(0);

  // 4. Password confirmation safety: confirm request carries NO start params in URL or JSON body.
  await fileStartInput.fill('٧٠٠');
  await receiptStartInput.fill('۸۰۰');
  const confirmPreviewPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/settings/backup/preview') && res.request().method() === 'POST',
  );
  await restoreUploadInput.setInputFiles({
    name: archiveName,
    mimeType: 'application/octet-stream',
    buffer: archiveBytes,
  });
  const confirmPreviewRes = await confirmPreviewPromise;
  expect(confirmPreviewRes.status()).toBe(200);
  const confirmPreviewBody = await confirmPreviewRes.json();
  const confirmOpId = confirmPreviewBody?.data?.operation_id as string;
  expect(confirmOpId).toBeTruthy();

  await expect(dialog).toBeVisible();
  const submitBtn = dialog.locator('button[type="submit"]');
  await expect(submitBtn).toBeDisabled();
  await dialog.locator('input[type="password"]').fill(password);
  await expect(submitBtn).toBeEnabled();

  const confirmReqPromise = page.waitForRequest(
    (req) => req.url().includes('/api/v1/settings/backup/confirm') && req.method() === 'POST',
  );
  const confirmResPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/settings/backup/confirm') && res.request().method() === 'POST',
  );
  await submitBtn.click();
  const [confirmReq, confirmRes] = await Promise.all([confirmReqPromise, confirmResPromise]);

  const confirmUrl = new URL(confirmReq.url());
  expect(confirmUrl.searchParams.has('explicit_file_floor')).toBe(false);
  expect(confirmUrl.searchParams.has('explicit_receipt_floor')).toBe(false);
  const confirmPayload = confirmReq.postDataJSON() as Record<string, unknown>;
  expect(Object.keys(confirmPayload).sort()).toEqual([
    'archive_digest',
    'confirmation',
    'operation_id',
    'password',
  ]);
  expect(confirmRes.status()).toBe(200);
  const confirmBody = await confirmRes.json();
  expect(confirmBody?.data?.status).toBe('confirmed');

  const confirmedOpRows = JSON.parse(
    execSql(
      'SELECT status, request_key FROM tenant_data_operations WHERE tenant_id = %s AND id = %s',
      [tenantId, confirmOpId],
      { url: APP_DB_URL, tenantId },
    ),
  ) as Array<[string, string | null]>;
  expect(confirmedOpRows).toEqual([['confirmed', `restore-start:v1:${confirmOpId}:700:800`]]);

  // 5. RBAC check: receptionist in the same tenant is denied with 403.
  const receptionist = seedReceptionist(tenantId, adminId, 't015_rbac');
  const origin = new URL(page.url()).origin;
  const recepContext = await browser.newContext({ baseURL: origin });
  try {
    const recepPage = await recepContext.newPage();
    await loginViaUi(recepPage, receptionist.username, password);
    const cookies = await recepContext.cookies();
    const csrfToken = cookies.find((c) => c.name === 'csrf_token')?.value || '';
    const deniedRes = await recepContext.request.post(
      `${API_URL}/settings/backup/preview?explicit_file_floor=700`,
      {
        headers: {
          'Content-Type': 'application/octet-stream',
          'X-Client-Contract-Version': '2',
          ...(csrfToken ? { 'X-CSRF-Token': csrfToken } : {}),
        },
        data: archiveBytes,
      },
    );
    expect(deniedRes.status()).toBe(403);
  } finally {
    await recepContext.close();
  }
});
