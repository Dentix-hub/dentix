/**
 * R-013 Real-App E2E Regression Suite.
 *
 * Verifies live cash reporting parity across:
 *  - Dashboard (/) — today_received, 7-day revenue_chart, total_received
 *  - Finance Overview (/finance/overview) — current month, closed historical period
 *    (2026-05), and open historical period (2026-06)
 *  - Strict scoped semantic KPI assertions in BOTH Arabic (ar) and English (en),
 *    before and after full page.reload(), with zero broad regexes and zero sleeps
 *  - Live /metrics/profitability (including future-dated +3d payment exclusion),
 *    /metrics/profitability/trend, /accounting/comprehensive-stats, and
 *    /patients/{id}/invoice
 *  - Original payment receipt, voided_at ordering around period close, and
 *    audit_logs preservation via restricted NOBYPASSRLS reads
 *
 * Runs against REAL built Dentix frontend (frontend/dist) + live FastAPI
 * (ENFORCE_V2_FINANCIAL_CONTRACT=1) + disposable PostgreSQL 15 with real login auth.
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
  const password = 'Dentix-R013!2026_Secure';

  const reg = await request.post(`${API_URL}/auth/register_clinic`, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    data: new URLSearchParams({
      clinic_name: `R013 Clinic ${unique}`,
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

async function expectDashboardDailyIncome(page: Page, lang: 'ar' | 'en', expectedAmount: number) {
  const titleText = lang === 'ar' ? 'الدخل اليومي' : 'Daily Income';
  const expectedFormatted = await page.evaluate(
    ({ amount, locale }) =>
      new Intl.NumberFormat(locale, {
        style: 'currency',
        currency: 'EGP',
        maximumFractionDigits: 0,
      }).format(amount),
    { amount: expectedAmount, locale: lang === 'ar' ? 'ar-EG' : 'en-EG' },
  );

  const card = page.locator('button', { hasText: titleText });
  await expect(card).toHaveCount(1, { timeout: 15000 });
  await expect(card).toBeVisible();
  await expect(card.locator('strong')).toHaveText(expectedFormatted, { timeout: 15000 });
}

async function expectFinanceCashCollected(page: Page, lang: 'ar' | 'en', expectedAmount: number) {
  const regionLabel = lang === 'ar' ? 'المؤشرات المالية الرئيسية' : 'Key Financial Metrics';
  const cardTitle = lang === 'ar' ? 'التحصيلات النقدية' : 'Cash Collected';
  const expectedFormatted = await page.evaluate(
    ({ amount, locale }) => {
      const num = new Intl.NumberFormat(locale, {
        minimumFractionDigits: 0,
        maximumFractionDigits: 0,
      }).format(amount);
      return `${num} EGP`;
    },
    { amount: expectedAmount, locale: lang === 'ar' ? 'ar-EG' : 'en-US' },
  );

  const section = page.getByRole('region', { name: regionLabel });
  await expect(section).toHaveCount(1, { timeout: 15000 });
  const cardLink = section.locator('a').filter({
    has: page.getByRole('heading', { level: 3, name: cardTitle, exact: true }),
  });
  await expect(cardLink).toHaveCount(1, { timeout: 15000 });
  const moneySpan = cardLink.locator(`span[aria-label="${expectedAmount} EGP"]`);
  await expect(moneySpan).toHaveCount(1, { timeout: 15000 });
  await expect(moneySpan).toHaveText(expectedFormatted, { timeout: 15000 });
}

async function verifyLocaleCashSurfaces(page: Page, lang: 'ar' | 'en', todayIso: string) {
  await expect(page.locator('html')).toHaveAttribute('lang', lang, { timeout: 15000 });

  // 1) Dashboard (/) — live response + strict Daily Income KPI card + full reload
  const dashRespPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
  );
  await page.goto('/');
  const dashBody = await (await dashRespPromise).json();
  expect(dashBody.data.today_received).toBe(300);
  expect(dashBody.data.total_received).toBe(800);
  const todayChartPoint = dashBody.data.revenue_chart.find((d: { name: string }) => d.name === todayIso);
  expect(todayChartPoint?.revenue).toBe(300);
  await expectDashboardDailyIncome(page, lang, 300);

  const dashReloadPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
  );
  await page.reload();
  const dashReloadBody = await (await dashReloadPromise).json();
  expect(dashReloadBody.data.today_received).toBe(300);
  expect(dashReloadBody.data.total_received).toBe(800);
  await expectDashboardDailyIncome(page, lang, 300);

  // 2) Finance Overview — current month (300) before & after reload
  const curMonthStart = `${todayIso.slice(0, 7)}-01`;
  const curOverviewUrl = `/finance/overview?from=${curMonthStart}&to=${todayIso}`;
  const curCompPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.status() === 200,
  );
  const curTrendPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/metrics/profitability/trend') && res.status() === 200,
  );
  await page.goto(curOverviewUrl);
  const curComp = await (await curCompPromise).json();
  const curTrend = await (await curTrendPromise).json();
  expect(curComp.data.cash_view.external_collections_net).toBe(300);
  const curTodayTrend = curTrend.data.timeline.find((d: { date: string }) => d.date === todayIso);
  expect(curTodayTrend?.revenue).toBe(300);
  await expectFinanceCashCollected(page, lang, 300);

  await page.reload();
  await expectFinanceCashCollected(page, lang, 300);

  // 3) Finance Overview — closed historical May 2026 (1,150 as-of) before & after reload
  const mayCompPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.url().includes('2026-05-01') && res.status() === 200,
  );
  const mayTrendPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/metrics/profitability/trend') && res.url().includes('2026-05-01') && res.status() === 200,
  );
  await page.goto('/finance/overview?from=2026-05-01&to=2026-05-31');
  const mayComp = await (await mayCompPromise).json();
  const mayTrend = await (await mayTrendPromise).json();
  expect(mayComp.data.cash_view.external_collections_net).toBe(1150);
  const mayTrendSum = mayTrend.data.timeline.reduce((acc: number, row: { revenue: number }) => acc + Number(row.revenue), 0);
  expect(mayTrendSum).toBe(1150);
  await expectFinanceCashCollected(page, lang, 1150);

  await page.reload();
  await expectFinanceCashCollected(page, lang, 1150);

  // 4) Finance Overview — open historical June 2026 (350) before & after reload
  const junCompPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.url().includes('2026-06-01') && res.status() === 200,
  );
  const junTrendPromise = page.waitForResponse(
    (res) => res.url().includes('/api/v1/metrics/profitability/trend') && res.url().includes('2026-06-01') && res.status() === 200,
  );
  await page.goto('/finance/overview?from=2026-06-01&to=2026-06-30');
  const junComp = await (await junCompPromise).json();
  const junTrend = await (await junTrendPromise).json();
  expect(junComp.data.cash_view.external_collections_net).toBe(350);
  const junTrendSum = junTrend.data.timeline.reduce((acc: number, row: { revenue: number }) => acc + Number(row.revenue), 0);
  expect(junTrendSum).toBe(350);
  await expectFinanceCashCollected(page, lang, 350);

  await page.reload();
  await expectFinanceCashCollected(page, lang, 350);
}

test('R-013 (real-app): Dashboard & Finance Overview cash parity in Arabic and English across voids, refunds, archived transfer, future-dated entry, and closed vs open periods with reload', async ({ page, request }) => {
  test.setTimeout(120_000);
  const { tenantId, adminId } = await registerAndLogin(page, request, 'r013_cash');

  const patA = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R013 Active A', '01000013001', 101, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const patBArch = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R013 Archived B', '01000013002', 102, TRUE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;
  const patHist = JSON.parse(
    execSql(
      `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
       VALUES (%s, 'R013 Hist Pat', '01000013003', 103, FALSE, 1, NOW()) RETURNING id`,
      [tenantId],
    ),
  )[0][0] as number;

  execSql(
    `INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, status, date, is_deleted)
     VALUES (%s, %s, %s, 'Crown A', 1500, 0, 'Done', NOW(), FALSE),
            (%s, %s, %s, 'May Bridge', 1500, 0, 'Done', '2026-05-10T10:00:00', FALSE),
            (%s, %s, %s, 'Jun Filling', 1000, 0, 'Done', '2026-06-10T10:00:00', FALSE)`,
    [tenantId, patA, adminId, tenantId, patHist, adminId, tenantId, patHist, adminId],
  );

  // Archived-participant paired internal transfer (200.00): transfer_out on archived B, transfer_in on active A
  execSql(
    `INSERT INTO patient_account_adjustments (
       tenant_id, patient_id, counterparty_patient_id, transfer_group_id,
       adjustment_type, amount, date, created_by_user_id, is_voided, created_at
     )
     VALUES (%s, %s, %s, 'r013-e2e-arch-grp', 'transfer_out', 200.00, NOW(), %s, FALSE, NOW()),
            (%s, %s, %s, 'r013-e2e-arch-grp', 'transfer_in',  200.00, NOW(), %s, FALSE, NOW())`,
    [tenantId, patBArch, patA, adminId, tenantId, patA, patBArch, adminId],
  );

  const todayIso = new Date().toISOString().slice(0, 10);
  const setup = await page.evaluate(
    async ({ apiUrl, patA, patHist }) => {
      const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '';
      let seq = 1;
      const headers = () => ({
        'Content-Type': 'application/json',
        'X-Client-Contract-Version': '2',
        'Idempotency-Key': `r013-e2e-${Date.now()}-${seq++}`,
        'X-Tenant-Restore-Epoch': '0',
        ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
      });
      const post = async (path: string, body: unknown) => {
        const res = await fetch(`${apiUrl}${path}`, {
          method: 'POST',
          credentials: 'include',
          headers: headers(),
          body: JSON.stringify(body),
        });
        return { ok: res.ok, status: res.status, body: await res.json() };
      };

      const pTodayActive = await post('/payments', { patient_id: patA, expected_clinic_file_number: 101, amount: 400 });
      const pTodayVoid = await post('/payments', { patient_id: patA, expected_clinic_file_number: 101, amount: 600 });
      const voidToday = await post(`/payments/${pTodayVoid.body.data.id}/void`, { reason: 'r013 dup today' });
      const refToday = await post('/patient-adjustments/refund', { patient_id: patA, expected_clinic_file_number: 101, amount: 100 });

      const pMayBefore = await post('/payments', { patient_id: patHist, expected_clinic_file_number: 103, amount: 200, date: '2026-05-11T10:00:00' });
      const voidMayBefore = await post(`/payments/${pMayBefore.body.data.id}/void`, { reason: 'void before close' });
      const pMayActive = await post('/payments', { patient_id: patHist, expected_clinic_file_number: 103, amount: 150, date: '2026-05-12T10:00:00' });
      const pMayAfter = await post('/payments', { patient_id: patHist, expected_clinic_file_number: 103, amount: 1000, date: '2026-05-15T10:00:00' });
      const closeMay = await post('/accounting/period-locks/2026-05/close', { notes: 'Close May' });
      // Read closed May as-of state between close and post-close void (no sleep).
      const mayPreVoidComp = await fetch(
        `${apiUrl}/accounting/comprehensive-stats?start_date=2026-05-01&end_date=2026-05-31`,
        { credentials: 'include' },
      ).then((r) => r.json());
      const voidMayAfter = await post(`/payments/${pMayAfter.body.data.id}/void`, { reason: 'void after close' });

      const pJunVoid = await post('/payments', { patient_id: patHist, expected_clinic_file_number: 103, amount: 500, date: '2026-06-15T10:00:00' });
      const pJunActive = await post('/payments', { patient_id: patHist, expected_clinic_file_number: 103, amount: 350, date: '2026-06-16T10:00:00' });
      const voidJun = await post(`/payments/${pJunVoid.body.data.id}/void`, { reason: 'open jun void' });

      return {
        allOk: [
          pTodayActive, pTodayVoid, voidToday, refToday,
          pMayBefore, voidMayBefore, pMayActive, pMayAfter, closeMay, voidMayAfter,
          pJunVoid, pJunActive, voidJun,
        ].every((r) => r.ok),
        mayPreVoidNet: mayPreVoidComp?.data?.cash_view?.external_collections_net as number,
        voidedTodayId: pTodayVoid.body.data.id as number,
        voidedTodayReceipt: pTodayVoid.body.data.receipt_number as number,
        mayBeforeId: pMayBefore.body.data.id as number,
        mayAfterId: pMayAfter.body.data.id as number,
      };
    },
    { apiUrl: API_URL, patA, patHist },
  );
  expect(setup.allOk).toBeTruthy();
  expect(setup.mayPreVoidNet).toBe(1150);

  // Confirm strict DB ordering around period close without relying on sleeps.
  const lockOrdering = JSON.parse(
    execSql(
      `SELECT
         (SELECT voided_at FROM payments WHERE tenant_id = %s AND id = %s)
         < (SELECT closed_at FROM commission_period_locks WHERE tenant_id = %s AND period_month = '2026-05'),
         (SELECT closed_at FROM commission_period_locks WHERE tenant_id = %s AND period_month = '2026-05')
         < (SELECT voided_at FROM payments WHERE tenant_id = %s AND id = %s)`,
      [tenantId, setup.mayBeforeId, tenantId, tenantId, tenantId, setup.mayAfterId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(lockOrdering).toEqual([[true, true]]);

  // Pass 1: Arabic (default after login)
  await verifyLocaleCashSurfaces(page, 'ar', todayIso);

  // Switch to English using the real sidebar language toggle button
  await page.getByRole('button', { name: 'اللغة' }).click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'en', { timeout: 15000 });

  // Pass 2: English (persisted across reloads via localStorage)
  await verifyLocaleCashSurfaces(page, 'en', todayIso);

  // Live /metrics/profitability & /patients/{id}/invoice before and after posting a future-dated (+3d, 125) payment
  const futureCheck = await page.evaluate(
    async ({ apiUrl, patA }) => {
      const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '';
      const profBefore = await fetch(`${apiUrl}/metrics/profitability?period=30d`, { credentials: 'include' }).then((r) => r.json());
      const invBefore = await fetch(`${apiUrl}/patients/${patA}/invoice`, { credentials: 'include' }).then((r) => r.json());

      const futureIso = new Date(Date.now() + 3 * 86400_000).toISOString().replace('Z', '');
      const futRes = await fetch(`${apiUrl}/payments`, {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          'Idempotency-Key': `r013-e2e-fut-${Date.now()}`,
          'X-Tenant-Restore-Epoch': '0',
          ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
        },
        body: JSON.stringify({
          patient_id: patA,
          expected_clinic_file_number: 101,
          amount: 125,
          date: futureIso,
        }),
      });
      const futBody = await futRes.json();
      const profAfter = await fetch(`${apiUrl}/metrics/profitability?period=30d`, { credentials: 'include' }).then((r) => r.json());

      return {
        profBefore: profBefore.data.revenue as number,
        invPaidTotal: invBefore.data.totals.paid_total as number,
        futOk: futRes.ok,
        futPayId: futBody?.data?.id as number,
        profAfter: profAfter.data.revenue as number,
      };
    },
    { apiUrl: API_URL, patA },
  );
  expect(futureCheck.profBefore).toBe(300);
  // Patient A invoice retains internal transfer_in (200) -> 400 - 100 + 200 = 500
  expect(futureCheck.invPaidTotal).toBe(500);
  expect(futureCheck.futOk).toBeTruthy();
  expect(futureCheck.profAfter).toBe(300);

  // Restricted NOBYPASSRLS DB checks: future payment persisted, original receipt and audit log preserved intact
  const futRow = JSON.parse(
    execSql(
      'SELECT amount FROM payments WHERE tenant_id = %s AND id = %s',
      [tenantId, futureCheck.futPayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(futRow).toEqual([['125.00']]);

  const payRow = JSON.parse(
    execSql(
      'SELECT receipt_number, is_voided, void_reason FROM payments WHERE tenant_id = %s AND id = %s',
      [tenantId, setup.voidedTodayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(payRow).toEqual([[setup.voidedTodayReceipt, true, 'r013 dup today']]);
  const auditRow = JSON.parse(
    execSql(
      "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'payment' AND entity_id = %s AND action = 'void'",
      [tenantId, setup.voidedTodayId],
      { url: APP_DB_URL, tenantId },
    ),
  );
  expect(auditRow[0][0]).toBe(1);
});

for (const archivedRole of ['source_transfer_out', 'destination_transfer_in'] as const) {
  test(`R-013 / T-049 (real-app): archiving ${archivedRole} preserves 1500 external cash across Dashboard, chart, Finance Overview, profitability & trend while keeping active-only patient list`, async ({ page, request }) => {
    test.setTimeout(120_000);
    const { tenantId } = await registerAndLogin(page, request, `t049_${archivedRole}`);

    const sourceId = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, 'T049 Source Pat', '01000049031', 31, FALSE, 1, NOW()) RETURNING id`,
        [tenantId],
      ),
    )[0][0] as number;
    const destinationId = JSON.parse(
      execSql(
        `INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
         VALUES (%s, 'T049 Dest Pat', '01000049032', 32, FALSE, 1, NOW()) RETURNING id`,
        [tenantId],
      ),
    )[0][0] as number;

    const archivedId = archivedRole === 'source_transfer_out' ? sourceId : destinationId;
    const activeId = archivedRole === 'source_transfer_out' ? destinationId : sourceId;
    const todayIso = new Date().toISOString().slice(0, 10);

    const setup = await page.evaluate(
      async ({ apiUrl, sourceId, destinationId, archivedId }) => {
        const csrf = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '';
        let seq = 1;
        const headers = () => ({
          'Content-Type': 'application/json',
          'X-Client-Contract-Version': '2',
          'Idempotency-Key': `t049-e2e-${Date.now()}-${seq++}`,
          'X-Tenant-Restore-Epoch': '0',
          ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
        });
        const post = async (path: string, body: unknown) => {
          const res = await fetch(`${apiUrl}${path}`, {
            method: 'POST',
            credentials: 'include',
            headers: headers(),
            body: JSON.stringify(body),
          });
          return { ok: res.ok, status: res.status, body: await res.json() };
        };

        const payment = await post('/payments', {
          patient_id: sourceId,
          expected_clinic_file_number: 31,
          amount: 2500,
        });
        const transfer = await post('/patient-adjustments/transfer', {
          source_patient_id: sourceId,
          source_expected_clinic_file_number: 31,
          destination_patient_id: destinationId,
          destination_expected_clinic_file_number: 32,
          amount: 500,
        });
        const refund = await post('/patient-adjustments/refund', {
          patient_id: sourceId,
          expected_clinic_file_number: 31,
          amount: 1000,
        });
        const archiveRes = await fetch(`${apiUrl}/patients/${archivedId}`, {
          method: 'DELETE',
          credentials: 'include',
          headers: headers(),
        });

        return {
          paymentOk: payment.ok,
          transferOk: transfer.ok,
          refundOk: refund.ok,
          archiveOk: archiveRes.ok,
          archiveStatus: archiveRes.status,
          paymentId: payment.body?.data?.id as number,
          receiptNumber: payment.body?.data?.receipt_number as number,
        };
      },
      { apiUrl: API_URL, sourceId, destinationId, archivedId },
    );

    expect(setup.paymentOk).toBeTruthy();
    expect(setup.transferOk).toBeTruthy();
    expect(setup.refundOk).toBeTruthy();
    expect(setup.archiveOk, `archive status=${setup.archiveStatus}`).toBeTruthy();

    // 1) Dashboard (/) — live stats + chart + KPI before and after reload
    const dashRespPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
    );
    await page.goto('/');
    const dashBody = await (await dashRespPromise).json();
    expect(dashBody.data.today_received).toBe(1500);
    expect(dashBody.data.total_received).toBe(1500);
    expect(dashBody.data.total_patients).toBe(1);
    const todayChart = dashBody.data.revenue_chart.find((d: { name: string }) => d.name === todayIso);
    expect(todayChart?.revenue).toBe(1500);
    await expectDashboardDailyIncome(page, 'ar', 1500);

    const dashReloadPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/stats/dashboard') && res.request().method() === 'GET' && res.status() === 200,
    );
    await page.reload();
    const dashReloadBody = await (await dashReloadPromise).json();
    expect(dashReloadBody.data.today_received).toBe(1500);
    expect(dashReloadBody.data.total_received).toBe(1500);
    expect(dashReloadBody.data.total_patients).toBe(1);
    await expectDashboardDailyIncome(page, 'ar', 1500);

    // 2) Finance Overview (/finance/overview) — comprehensive stats + trend + KPI before and after reload
    const compPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/accounting/comprehensive-stats') && res.status() === 200,
    );
    const trendPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/metrics/profitability/trend') && res.status() === 200,
    );
    await page.goto(`/finance/overview?from=${todayIso}&to=${todayIso}`);
    const compBody = await (await compPromise).json();
    const trendBody = await (await trendPromise).json();
    expect(compBody.data.cash_view.external_collections_net).toBe(1500);
    expect(compBody.data.income.total_collected).toBe(1500);
    const todayTrend = trendBody.data.timeline.find((d: { date: string }) => d.date === todayIso);
    expect(todayTrend?.revenue).toBe(1500);
    await expectFinanceCashCollected(page, 'ar', 1500);

    await page.reload();
    await expectFinanceCashCollected(page, 'ar', 1500);

    // 3) Profitability, Finance stats & active-only patient list
    const apiChecks = await page.evaluate(async (apiUrl) => {
      const [prof, fin, patients] = await Promise.all([
        fetch(`${apiUrl}/metrics/profitability?period=30d`, { credentials: 'include' }).then((r) => r.json()),
        fetch(`${apiUrl}/stats/finance`, { credentials: 'include' }).then((r) => r.json()),
        fetch(`${apiUrl}/patients`, { credentials: 'include' }).then((r) => r.json()),
      ]);
      const patientItems = Array.isArray(patients?.data)
        ? patients.data
        : Array.isArray(patients?.data?.items)
          ? patients.data.items
          : [];
      return {
        profRevenue: prof.data.revenue as number,
        finTotalReceived: fin.data.total_received as number,
        finTodayReceived: fin.data.today_received as number,
        patientIds: patientItems.map((p: { id: number }) => p.id),
      };
    }, API_URL);

    expect(apiChecks.profRevenue).toBe(1500);
    expect(apiChecks.finTotalReceived).toBe(1500);
    expect(apiChecks.finTodayReceived).toBe(1500);
    expect(apiChecks.patientIds).toEqual([activeId]);
    expect(apiChecks.patientIds).not.toContain(archivedId);

    // 4) Restricted NOBYPASSRLS DB checks: archived flag, original receipt, and audit log preserved
    const patState = JSON.parse(
      execSql(
        'SELECT is_deleted FROM patients WHERE tenant_id = %s AND id = %s',
        [tenantId, archivedId],
        { url: APP_DB_URL, tenantId },
      ),
    );
    expect(patState).toEqual([[true]]);

    const payState = JSON.parse(
      execSql(
        'SELECT receipt_number, amount, is_voided FROM payments WHERE tenant_id = %s AND id = %s',
        [tenantId, setup.paymentId],
        { url: APP_DB_URL, tenantId },
      ),
    );
    expect(payState).toEqual([[setup.receiptNumber, '2500.00', false]]);

    const auditState = JSON.parse(
      execSql(
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient' AND entity_id = %s AND action = 'archive'",
        [tenantId, archivedId],
        { url: APP_DB_URL, tenantId },
      ),
    );
    expect(auditState[0][0]).toBe(1);
  });
}
