/**
 * R-015 Overnight Drag Real-App E2E Regression Suite.
 *
 * Verifies dragging an overnight appointment's SECOND segment (and first segment,
 * plus an ordinary single-day appointment) in the REAL built Dentix app
 * (frontend/dist) + live FastAPI + disposable PostgreSQL 15, with browser TZ
 * strictly different from clinic TZ (America/New_York vs Africa/Cairo) and full
 * page.reload() persistence checks against both restricted DB and API.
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
  { timezone = 'Africa/Cairo' } = {},
) {
  const unique = `${tag}_${Date.now()}_${Math.floor(Math.random() * 99999)}`;
  const username = `e2e_${unique}`;
  const password = 'Dentix-R015!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R015 Clinic ${unique}`,
      admin_username: username,
      admin_email: `${username}@example.invalid`,
      admin_password: password,
      contact_phone: '01000000097',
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

  return { tenantId, adminId };
}

function dayCell(page: Page, isoDate: string) {
  return page.locator(`td.fc-daygrid-day[data-date="${isoDate}"]`);
}

async function ensureDatesVisible(page: Page, dates: string[]) {
  for (let i = 0; i < 3; i += 1) {
    let allVisible = true;
    for (const d of dates) {
      if (!(await dayCell(page, d).isVisible().catch(() => false))) {
        allVisible = false;
        break;
      }
    }
    if (allVisible) return;
    await page.locator('.fc-next-button').click();
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 10000 });
  }
  for (const d of dates) {
    await expect(dayCell(page, d)).toBeVisible({ timeout: 10000 });
  }
}

async function assertPersistedAppointment(
  page: Page,
  tenantId: number,
  apptId: number,
  expectedIso: string,
  expectedDuration: number,
) {
  const dbRows = JSON.parse(
    execSql(
      `SELECT to_char(date_time, 'YYYY-MM-DD"T"HH24:MI:SS'), duration_minutes
       FROM appointments
       WHERE tenant_id = %s AND id = %s`,
      [tenantId, apptId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(dbRows).toEqual([[expectedIso, expectedDuration]]);

  const apiData = await page.evaluate(
    async ({ apiUrl, id }) => {
      const res = await fetch(`${apiUrl}/appointments/${id}`, { credentials: 'include' });
      const body = await res.json();
      const row = body?.data ?? body;
      return {
        status: res.status,
        date_time: row?.date_time ?? '',
        duration_minutes: row?.duration_minutes ?? null,
      };
    },
    { apiUrl: API_URL, id: apptId },
  );
  expect(apiData.status).toBe(200);
  expect(apiData.date_time.startsWith(expectedIso)).toBe(true);
  expect(apiData.duration_minutes).toBe(expectedDuration);
}

test('R-015 (real-app): dragging overnight second/first segments and ordinary appointment preserves clinic wall-clock time across reload', async ({ browser, request }) => {
  const day1 = getClinicDateStr('Africa/Cairo', 1);
  const day2 = getClinicDateStr('Africa/Cairo', 2);
  const day3 = getClinicDateStr('Africa/Cairo', 3);

  const context = await browser.newContext({ timezoneId: 'America/New_York' });
  const page = await context.newPage();
  try {
    const viewerTz = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
    expect(viewerTz).toBe('America/New_York');

    const { tenantId, adminId } = await registerAndLogin(page, request, 'r015_drag', { timezone: 'Africa/Cairo' });

    const overnightPatId = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, 'Overnight Drag Target', '01015003331', 1, FALSE, 1, NOW()) RETURNING id`,
        [tenantId],
      ),
    )[0][0] as number;
    const ordinaryPatId = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, 'Ordinary Drag Target', '01015003332', 2, FALSE, 1, NOW()) RETURNING id`,
        [tenantId],
      ),
    )[0][0] as number;

    const overnightId = JSON.parse(
      execSql(
        `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
         VALUES (%s, %s, %s, %s::timestamp, 60, 'Scheduled', 'OVERNIGHT_DRAG_60M', FALSE, 1) RETURNING id`,
        [tenantId, overnightPatId, adminId, `${day1} 23:30:00`],
      ),
    )[0][0] as number;
    const ordinaryId = JSON.parse(
      execSql(
        `INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, notes, is_deleted, version_id)
         VALUES (%s, %s, %s, %s::timestamp, 30, 'Scheduled', 'ORDINARY_DRAG_30M', FALSE, 1) RETURNING id`,
        [tenantId, ordinaryPatId, adminId, `${day1} 10:00:00`],
      ),
    )[0][0] as number;

    await page.goto('about:blank');
    await page.goto('/appointments');
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 15000 });
    await ensureDatesVisible(page, [day1, day2, day3]);

    // Verify initial overnight spillover across day1 and day2
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day2).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Ordinary Drag Target' })).toHaveCount(1);

    // 1. Drag overnight SECOND segment (day2) forward 1 day onto day3 -> must persist day2T23:30:00 (NOT day3T00:00:00)
    const put1ReqPromise = page.waitForRequest(
      (req) => req.url().includes(`/api/v1/appointments/${overnightId}`) && req.method() === 'PUT',
    );
    const put1ResPromise = page.waitForResponse(
      (res) => res.url().includes(`/api/v1/appointments/${overnightId}`) && res.request().method() === 'PUT',
    );
    await dayCell(page, day2)
      .locator('.fc-event', { hasText: 'Overnight Drag Target' })
      .dragTo(dayCell(page, day3));
    const put1Req = await put1ReqPromise;
    const put1Res = await put1ResPromise;
    expect(put1Res.status()).toBe(200);
    expect(
      put1Req.postDataJSON()?.date_time,
      `Expected second-segment +1d drag to emit ${day2}T23:30:00`,
    ).toBe(`${day2}T23:30:00`);

    await page.reload();
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 15000 });
    await ensureDatesVisible(page, [day1, day2, day3]);
    await assertPersistedAppointment(page, tenantId, overnightId, `${day2}T23:30:00`, 60);
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(0);
    await expect(dayCell(page, day2).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day3).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);

    // 2. Drag overnight SECOND segment (day3) backward 1 day onto day2 -> must persist day1T23:30:00
    const put2ReqPromise = page.waitForRequest(
      (req) => req.url().includes(`/api/v1/appointments/${overnightId}`) && req.method() === 'PUT',
    );
    const put2ResPromise = page.waitForResponse(
      (res) => res.url().includes(`/api/v1/appointments/${overnightId}`) && res.request().method() === 'PUT',
    );
    await dayCell(page, day3)
      .locator('.fc-event', { hasText: 'Overnight Drag Target' })
      .dragTo(dayCell(page, day2));
    const put2Req = await put2ReqPromise;
    const put2Res = await put2ResPromise;
    expect(put2Res.status()).toBe(200);
    expect(put2Req.postDataJSON()?.date_time).toBe(`${day1}T23:30:00`);

    await page.reload();
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 15000 });
    await ensureDatesVisible(page, [day1, day2, day3]);
    await assertPersistedAppointment(page, tenantId, overnightId, `${day1}T23:30:00`, 60);
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day2).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day3).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(0);

    // 3. Drag overnight FIRST segment (day1) forward 1 day onto day2 -> must persist day2T23:30:00
    const put3ReqPromise = page.waitForRequest(
      (req) => req.url().includes(`/api/v1/appointments/${overnightId}`) && req.method() === 'PUT',
    );
    const put3ResPromise = page.waitForResponse(
      (res) => res.url().includes(`/api/v1/appointments/${overnightId}`) && res.request().method() === 'PUT',
    );
    await dayCell(page, day1)
      .locator('.fc-event', { hasText: 'Overnight Drag Target' })
      .dragTo(dayCell(page, day2));
    const put3Req = await put3ReqPromise;
    const put3Res = await put3ResPromise;
    expect(put3Res.status()).toBe(200);
    expect(put3Req.postDataJSON()?.date_time).toBe(`${day2}T23:30:00`);

    await page.reload();
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 15000 });
    await ensureDatesVisible(page, [day1, day2, day3]);
    await assertPersistedAppointment(page, tenantId, overnightId, `${day2}T23:30:00`, 60);
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(0);
    await expect(dayCell(page, day2).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);
    await expect(dayCell(page, day3).locator('.fc-event', { hasText: 'Overnight Drag Target' })).toHaveCount(1);

    // 4. Drag ordinary single-day appointment (day1, 10:00:00) forward 1 day onto day2 -> must persist day2T10:00:00
    const put4ReqPromise = page.waitForRequest(
      (req) => req.url().includes(`/api/v1/appointments/${ordinaryId}`) && req.method() === 'PUT',
    );
    const put4ResPromise = page.waitForResponse(
      (res) => res.url().includes(`/api/v1/appointments/${ordinaryId}`) && res.request().method() === 'PUT',
    );
    await dayCell(page, day1)
      .locator('.fc-event', { hasText: 'Ordinary Drag Target' })
      .dragTo(dayCell(page, day2));
    const put4Req = await put4ReqPromise;
    const put4Res = await put4ResPromise;
    expect(put4Res.status()).toBe(200);
    expect(put4Req.postDataJSON()?.date_time).toBe(`${day2}T10:00:00`);

    await page.reload();
    await expect(page.locator('.fc-daygrid-day').first()).toBeVisible({ timeout: 15000 });
    await ensureDatesVisible(page, [day1, day2, day3]);
    await assertPersistedAppointment(page, tenantId, ordinaryId, `${day2}T10:00:00`, 30);
    await expect(dayCell(page, day1).locator('.fc-event', { hasText: 'Ordinary Drag Target' })).toHaveCount(0);
    await expect(dayCell(page, day2).locator('.fc-event', { hasText: 'Ordinary Drag Target' })).toHaveCount(1);
  } finally {
    await context.close();
  }
});
